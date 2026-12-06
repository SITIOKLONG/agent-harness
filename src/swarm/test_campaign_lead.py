"""Isolated strategy-to-queue smoke test using the same campaign key in both installs."""
from contextlib import asynccontextmanager

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from swarm import rsi, rsi_strategy as strategy, store, task_queue
from swarm.models import Base, RsiCampaign
from swarm.schemas import Manifest


@asynccontextmanager
async def instance(path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{path}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    try:
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_corroborated_blocker_and_explicit_acceptance(tmp_path, monkeypatch):
    key = "same-campaign"
    manifest = Manifest(name=strategy.PROJECT, verify={}, enabled=True, worktree="git")
    drafts = [
        strategy.WorkDraft(key="first", title="First", acceptance="Check first output", priority=60),
        strategy.WorkDraft(key="dependent", title="Dependent", acceptance="Check dependency",
                           priority=100, depends_on=["first"]),
        strategy.WorkDraft(key="later", title="Later", acceptance="Check later output", priority=10),
    ]
    check = strategy.ReviewDraft(action="accept", reason="Reproduced acceptance evidence")

    def use(session):
        for module in (rsi, strategy, store, task_queue):
            monkeypatch.setattr(module, "Session", session)

    async def setup(session):
        use(session)
        async with session.begin() as db:
            db.add(RsiCampaign(id=key, goal="Finite work"))
            await db.flush()
            await strategy.seed(db, key, "Finite work", None, "initial-sha", drafts)
        # The existing project queue can still receive edits while the Lead is active.
        await task_queue.advance(manifest, add=("Ordinary queue entry", 1000))
        run, work = await task_queue.claim_campaign(key)
        assert work["key"] == "first"
        return run

    async def publish(run):
        candidate = await store.get_run(run)
        node = await store.add_node(run, "verify:full", "verifier")
        await store.finish_node(node, "done", metrics={"passed": True})
        await store.update_run(
            run, status="merged", cost={**candidate.cost, "published_ref": f"revision-{run}"},
        )
        proof = await rsi._gate_evidence(run, run)
        assert proof["full_gate_passed"]
        return await strategy.finish(key, candidate.cost["rsi_work"], run, run, proof)

    async def review(work):
        assert await task_queue.claim_campaign(key) is None
        assert (await rsi.campaign(key))["status"] == "paused"
        await strategy.review(key, work, check)

    async with instance(tmp_path / "affected.db") as affected, instance(
        tmp_path / "unrelated.db",
    ) as unrelated:
        other_run = await setup(unrelated)
        other_queue = await task_queue.snapshot(manifest)
        other_lead = await strategy.view(key)
        first = await setup(affected)
        finding = {"kind": "coordination-integrity", "location": "claim",
                   "evidence": "Baseline reproduces a duplicate claim", "acceptance": "One claim wins"}
        vote = {"decision": "block", "lens": "isolation", "project_findings": [finding, finding]}
        approve = {"decision": "approve", "lens": "work order"}
        # Neither repeated findings nor repeated lenses are independent corroboration.
        await strategy.record_red_findings(first, [vote, vote, approve])
        assert not any(item["blocker"] for item in (await strategy.view(key))["items"])
        assert await publish(first) == "review"
        assert (await strategy.view(key))["accepted_run"] is None
        await review("first")
        assert (await strategy.view(key))["accepted_run"] == first

        await rsi._update(key, status="running")
        second, work = await task_queue.claim_campaign(key)
        assert work["key"] == "dependent"  # Highest ready priority after explicit acceptance.
        assert (await store.get_run(second)).parent_id == first
        await strategy.record_red_findings(second, [vote, {**vote, "lens": "reproducibility"}, approve])
        # The blocker doesn't interrupt the active claim. It wins the next dispatch.
        assert (await rsi.campaign(key))["current_run"] == second
        assert await publish(second) == "pending"
        blocker_run, blocker = await task_queue.claim_campaign(key)
        assert blocker["blocker"] and blocker["parent"] == first
        assert (await strategy.view(key))["decisions"][0]["work_key"] == blocker["key"]
        assert await publish(blocker_run) == "review"
        assert (await strategy.view(key))["accepted_run"] == first
        await review(blocker["key"])

        for expected, parent in (("dependent", blocker_run), ("later", None)):
            await rsi._update(key, status="running")
            run, chosen = await task_queue.claim_campaign(key)
            assert chosen["key"] == expected
            if parent:
                assert chosen["parent"] == parent
            else:
                assert chosen["parent"] == prior
            assert await publish(run) == "review"
            await review(expected)
            prior = run
        assert (await rsi.campaign(key))["status"] == "completed"
        assert (await strategy.view(key))["accepted_run"] == prior

        use(unrelated)
        assert await task_queue.snapshot(manifest) == other_queue
        assert await strategy.view(key) == other_lead
        assert (await rsi.campaign(key))["current_run"] == other_run
