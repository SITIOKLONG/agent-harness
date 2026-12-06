"""Regression tests for review dispatch on an installation-local database."""
import asyncio

import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from swarm import self_review as review
from swarm import self_review_checks, task_queue
from swarm.models import (
    AgentRow, Base, DeskItem, DeskRun, EventRow, QueueTask, Run, SelfReviewRun, SelfReviewSchedule,
)
from swarm.schemas import Manifest


@pytest.fixture
async def sessions(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'review.db'}")
    session = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    for mod in (review, self_review_checks, task_queue):
        monkeypatch.setattr(mod, "Session", session)
    yield session
    await engine.dispose()


async def publish(sessions, run_id, revision, changes, *, failed=False):
    async with sessions.begin() as session:
        if not await session.get(Run, run_id):
            session.add(Run(id=run_id, project=review.PROJECT))
            session.add(EventRow(run_id=run_id, role="verifier", node="verify:full",
                                 kind="metric", data={"passed": not failed, "commit": revision}))
    await review.record_publication(run_id, dict(
        commit=revision, changed=changes, full={"passed": not failed}, red={"decision": "approve"},
    ))


async def set_clock(sessions, **values):
    async with sessions.begin() as session:
        await session.execute(update(SelfReviewSchedule).values(**values))


async def test_due_tick_and_publish_share_a_claim(sessions):
    paused = await review.set_paused(True)
    assert paused["next_due"] is None
    revision = "a" * 40
    await publish(sessions, "noop", "b" * 40, [])
    assert not (await review.status())["publish_pending"]
    await set_clock(sessions, next_due=0)
    await publish(sessions, "publish", revision, ["src/swarm/graph.py"], failed=True)
    assert not await review.dispatch()
    resumed = await review.set_paused(False)
    assert resumed["publish_pending"] and resumed["next_due"]
    assert sorted(await asyncio.gather(review.dispatch(), review.dispatch())) == [False, True]

    await publish(sessions, "publish", revision, ["src/swarm/graph.py"])
    await publish(sessions, "replayed", revision, ["src/swarm/graph.py"])
    assert not await review.dispatch()
    manifest = Manifest(name=review.PROJECT)
    await task_queue.advance(manifest)
    tasks = await task_queue.snapshot(manifest)
    assert len(tasks) == 1 and tasks[0]["triage_required"] and tasks[0]["run_id"] is None
    assert revision in tasks[0]["goal"]
    async with sessions() as session:
        row = (await session.scalars(select(SelfReviewRun))).one()
        assert (row.trigger, row.source_run_id, row.approved_revision) == ("publish", "publish", revision)


async def test_expired_generation_cannot_emit_findings(sessions):
    revision = "a" * 40
    await publish(sessions, "first", revision, ["src/swarm/graph.py"])
    expired = await review._claim()
    await set_clock(sessions, lease_until=0)
    bogus = review.Finding("stale-worker", "high", "stale evidence", "do not enqueue")
    await review._finish(expired, "completed", [bogus])  # Expired even before reclaim.
    live = await review._claim()
    assert live.key == expired.key and live.generation == expired.generation + 1
    await publish(sessions, "newer", "b" * 40, ["src/swarm/models.py"])
    await review._finish(expired, "completed", [bogus])  # Same key, wrong generation.
    await review._finish(live, "completed", [])
    newer = await review._claim()
    assert newer.source_run_id == "newer"
    await review._finish(expired, "completed", [bogus])  # Different key.
    async with sessions() as session:
        assert not (await session.scalars(select(QueueTask))).all()


async def test_idle_findings_are_deduplicated_and_session_scoped(sessions):
    await review.set_paused(False)
    async with sessions.begin() as session:
        session.add_all([
            Run(id="ours", project=review.PROJECT),
            Run(id="elsewhere", project="other"),
            AgentRow(id="foreign", name="builder#0", run_id="elsewhere"),
            EventRow(run_id="ours", kind="handoff", data={"from_agent_id": "foreign"}),
            EventRow(run_id="ours", kind="handoff", data={"to_slot": "external-worker"}),
            EventRow(run_id="elsewhere", kind="handoff", data={"to_agent_id": "missing"}),
        ])
    for _ in range(2):
        await set_clock(sessions, next_due=review.time() - 1)
        assert await review.dispatch()
    tasks = await task_queue.snapshot(Manifest(name=review.PROJECT))
    assert len(tasks) == 1 and "foreign" in tasks[0]["goal"]


async def test_idle_flags_conflicting_desk_evidence(sessions):
    await review.set_paused(False)
    await set_clock(sessions, next_due=0)
    async with sessions.begin() as session:
        session.add(Run(id="desk", project=review.PROJECT))
        session.add(DeskRun(run_id="desk", base="base", head="integrated"))
        session.add_all([
            DeskItem(run_id="desk", item_id="done", generation=2, status="integrated",
                     spec={"scope": ["allowed"]}, verified_commit="checked", commit="integrated"),
            DeskItem(run_id="desk", item_id="stuck", generation=1, status="building", expires_at=1,
                     spec={"depends_on": ["stuck"]}),
            EventRow(run_id="desk", role="verifier", node="verify:smoke#0.0", kind="metric",
                     data={"item": "done", "generation": 1, "passed": False, "files": ["retired"]}),
            EventRow(run_id="desk", role="verifier", node="verify:smoke#0.0", kind="metric",
                     data={"item": "done", "generation": 2, "commit": "unchecked",
                           "passed": True, "files": ["outside"]}),
        ])
    assert await review.dispatch()
    tasks = await task_queue.snapshot(Manifest(name=review.PROJECT))
    assert len(tasks) == 4
    evidence = " ".join(task["goal"] for task in tasks)
    assert all(word in evidence for word in ("conflicting metric", "outside", "expiry", "cyclic"))
    assert "retired" not in evidence
