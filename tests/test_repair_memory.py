from pathlib import Path

import pytest

from swarm import graph, repair_memory, rsi, rsi_strategy, store
from swarm.db import Session, init_db
from swarm.models import RsiCampaign
from swarm.schemas import Manifest, Metrics, TaskSpec
from swarm.tools import coding


@pytest.mark.asyncio
async def test_failed_round_reaches_next_lead_strategists_and_builders(tmp_path, monkeypatch):
    await init_db()
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "value").write_text("base")
    manifest = Manifest(name="memory-test", repo=str(repo), worktree="copy", allow=["value"],
                        second_strategist=True, roles={"red_team": False, "writer": False})
    meta = {"rsi_id": "repair-memory", "rsi_work": "same-milestone"}
    for project, campaign, work in [(manifest.name, "other", meta["rsi_work"]),
                                    (manifest.name, meta["rsi_id"], "other"),
                                    ("different-project", meta["rsi_id"], meta["rsi_work"])]:
        foreign = await store.create_run(project, "unrelated", metadata={"rsi_id": campaign, "rsi_work": work})
        node = await store.add_node(foreign.id, "verify:full", "verifier")
        await store.finish_node(node, "failed", detail="FOREIGN_DETAIL")
        await store.update_run(foreign.id, status="pruned")

    first = await store.create_run(manifest.name, "Preserve duplicates", metadata=meta)
    prompts, strategies = [], []

    async def plan(goal, *args, **kwargs):
        strategies.append(kwargs.get("repair_brief", ""))
        return TaskSpec(goal=goal, summary="Exercise duplicate input")

    async def build(manifest, wt, spec, error, run_id, attempt, variant):
        assert (Path(wt.path) / "value").read_text() == "base"
        prompt = coding._prompt(manifest, spec, error, variant)
        prompts.append(prompt)
        repaired = "dropped duplicate row" in prompt
        (Path(wt.path) / "value").write_text("correct" if repaired else "wrong")
        return coding.BuildResult("Preserved order" if repaired else "Deduplicated by key", "fixture")

    async def verify(manifest, tier, run_id, path, *args, **kwargs):
        ok = tier != "full" or (Path(path) / "value").read_text() == "correct"
        return Metrics(passed=ok, score=1, error=None if ok else "dropped duplicate row; token=should-hide")

    monkeypatch.setattr(graph, "load_manifest", lambda _: manifest)
    monkeypatch.setattr(graph.strategist, "strategize", plan)
    monkeypatch.setattr(coding, "build", build)
    monkeypatch.setattr(graph.verify, "run", verify)
    monkeypatch.setattr(graph.settings, "runs_dir", str(tmp_path / "runs"))
    monkeypatch.setattr(graph.settings, "builder_slots", 2)
    monkeypatch.setattr(graph.settings, "auto_approve", True)
    assert await graph.execute_run(first.id) == "pruned"
    second = await store.create_run(manifest.name, "Preserve duplicates", metadata=meta)
    assert await graph.execute_run(second.id) == "merged"
    lead = next(n for n in await store.list_nodes(second.id) if n["name"] == "lead:dispatch")
    notes = lead["metrics"]["repair_memory"]
    assert [n["run"] for n in notes] == [first.id]
    assert notes[0]["stage"] == "full" and notes[0]["attempt"] == "Deduplicated by key"
    assert notes[0]["files"] == ["value"]
    assert len(prompts) == len(strategies) == 4
    for text in [*strategies[2:], *prompts[2:]]:
        assert first.id in text and "dropped duplicate row" in text
        assert "should-hide" not in text and "FOREIGN_DETAIL" not in text


@pytest.mark.asyncio
async def test_legacy_outage_goes_to_lead_without_spending_builder_budget(monkeypatch):
    await init_db()
    key = "repair-memory-outage"
    async with Session.begin() as session:
        session.add(RsiCampaign(id=key, goal="Improve checkout"))
        await session.flush()
        await rsi_strategy.seed(session, key, "Improve checkout", None, "base")
    work = await rsi_strategy.next_work(key)
    metadata = {"rsi_id": key, "rsi_work": work["key"], "base_ref": "base"}
    run = await store.create_run(rsi.PROJECT, "Improve checkout", metadata=metadata)
    node = await store.add_node(run.id, "red_team#0", "red_team")
    await store.finish_node(node, "failed", detail="provider unavailable")
    await store.update_run(run.id, status="review_unavailable")
    monkeypatch.setattr(rsi.settings, "rsi_auto_evidence", True)
    assert await rsi_strategy.finish(key, work["key"], run.id, None,
                                     {"terminal_status": "review_unavailable"}) == "blocked"
    plan = await rsi_strategy.view(key)
    assert plan["decisions"][0]["action"] == "infrastructure_hold"
    assert not plan["items"][0]["evidence"].get("run_repairs")
    retry = await store.create_run(rsi.PROJECT, "retry after lead triage", metadata=metadata)
    async with Session() as session:
        note, = await repair_memory.recall(session, retry)
    assert note["owner"] == "lead" and note["base"] == "base"
    assert note["observation"] == "provider unavailable" and "reviewer" in note["next_check"]


@pytest.mark.asyncio
async def test_independent_review_carries_candidate_and_requested_replay():
    from swarm.models import RsiDecision

    await init_db()
    key = "repair-memory-acceptance"
    async with Session.begin() as session:
        session.add(RsiCampaign(id=key, goal="Preserve order"))
        await session.flush()
        await rsi_strategy.seed(session, key, "Preserve order", None, "pinned")
    meta = {"rsi_id": key, "rsi_work": "campaign-goal", "base_ref": "pinned"}
    run = await store.create_run(rsi.PROJECT, "Preserve order", metadata=meta)
    await store.update_run(run.id, status="merged", cost={**meta, "published_ref": "revision"})
    node = await store.add_node(run.id, "build#0.1", "builder", "selected")
    await store.finish_node(node, "done", detail="Sorted the event stream")
    node = await store.add_node(run.id, "verify:full", "verifier", "selected")
    await store.finish_node(node, "done")
    retry = await store.create_run(rsi.PROJECT, "Preserve order", metadata=meta)
    async with Session.begin() as session:
        assert await repair_memory.recall(session, retry) == []
        session.add(RsiDecision(campaign_id=key, work_key=meta["rsi_work"], action="evidence_retry",
                                reason="Ties were untested.", data={"run_id": run.id, "next_check": "Replay tied timestamps."}))
    async with Session() as session:
        note, = await repair_memory.recall(session, retry)
    assert note["stage"] == "milestone acceptance" and note["attempt"] == "Sorted the event stream"
    assert (note["base"], note["revision"]) == ("pinned", "revision")
    assert note["observation"] == "Ties were untested." and note["next_check"] == "Replay tied timestamps."
