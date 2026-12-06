import pytest

from swarm import rsi, rsi_strategy as strategy
from swarm.db import Session, init_db
from swarm.models import RsiCampaign
from swarm.store import add_node, create_run, finish_node, get_run, update_run


def work(key, *, priority=50, deps=None):
    return strategy.WorkDraft(
        key=key, title=key, acceptance="Show executable evidence", priority=priority,
        depends_on=deps or [],
    )


async def seed(key, milestones):
    await init_db()
    async with Session() as session:
        session.add(RsiCampaign(id=key, goal="Improve the project"))
        await session.flush()
        await strategy.seed(session, key, "Improve the project", None, "pinned-base", milestones)
        await session.commit()


async def candidate(key, *, work_key, parent=None, label="trial"):
    return await create_run(
        "agent-harness", label, parent, metadata={
            "rsi_id": key, "rsi_iteration": 1, "rsi_work": work_key, "base_ref": "pinned-base",
        },
    )


async def mark_published(run_id, *checks):
    run = await get_run(run_id)
    node = await add_node(run.id, "verify:full", "verifier")
    await finish_node(node, "done", metrics={"passed": True, "verified_checks": list(checks)})
    await update_run(run.id, status="merged", cost={**run.cost, "published_ref": "a" * 40})


def red(location, lens, note="Candidate-independent evidence"):
    return {"decision": "block", "lens": lens, "project_findings": [
        {"kind": "verification-gap", "location": location,
         "evidence": note, "acceptance": "Demonstrate the gate catches a bad candidate"}
    ]}


@pytest.mark.asyncio
async def test_corroborated_project_finding_preempts_one_campaign_only():
    await seed("scope-a", [work("interface", priority=100), work("followers", deps=["interface"])])
    await seed("scope-b", [work("unrelated")])
    a = await strategy.next_work("scope-a")
    assert a["key"] == "interface"
    await rsi._update("scope-a", iteration=1)
    run = await candidate("scope-a", work_key="interface")
    await strategy.record_red_findings(run.id, [
        red("src/gate.py", "correctness"), red("src/gate.py", "correctness"), {"decision": "approve"},
    ])
    assert len((await strategy.view("scope-a"))["items"]) == 2
    reports = [red("src/gate.py", "correctness"), red("src/gate.py", "scope"), {"decision": "approve"}]
    await strategy.record_red_findings(run.id, reports)
    await strategy.record_red_findings(run.id, reports)
    assert len((await strategy.view("scope-a"))["items"]) == 3
    assert await strategy.finish("scope-a", "interface", run.id, None, {}) == "pending"
    blocker = await strategy.next_work("scope-a")
    assert blocker["blocker"] and blocker["evidence"]["source"] == "red_team"
    assert blocker["parent"] is None and blocker["base_ref"] == "pinned-base"
    assert (await strategy.next_work("scope-b"))["key"] == "unrelated"
    assert not any(item["blocker"] for item in (await strategy.view("scope-b"))["items"])
    with pytest.raises(ValueError, match="belong"):
        await strategy.report_blocker("scope-b", strategy.BlockerDraft(
            title="Foreign", acceptance="must not cross scope", evidence="from A", run_id=run.id,
        ))

    repaired = await candidate("scope-a", work_key=blocker["key"], label="repair the gate")
    await mark_published(repaired.id, "test_reject_bad_candidate")
    assert await strategy.finish("scope-a", blocker["key"], repaired.id, repaired.id, {
        "full_gate_passed": True,
    }) == "review"
    assert await strategy.next_work("scope-a") is None
    await strategy.review("scope-a", blocker["key"], strategy.ReviewDraft(
        action="accept", reason="Confirmed checker rejects the bad fixture.",
    ))
    await rsi._update("scope-a", status="running")
    resumed = await strategy.next_work("scope-a")
    assert resumed["key"] == "interface" and resumed["parent"] == repaired.id


@pytest.mark.asyncio
async def test_loop_reorders_by_readiness_and_ends_after_proven_goals(monkeypatch):
    from swarm.rsi_acceptance import Assessment

    key = "finite-roadmap"
    await seed(key, [
        work("dependent", priority=100, deps=["prerequisite"]),
        work("prerequisite", priority=25),
    ])
    order = []

    async def execute(run_id):
        run = await get_run(run_id)
        order.append((run.cost["rsi_work"], run.id, run.parent_id))
        await mark_published(run.id, "test_required")

    async def assess(*args):
        return Assessment(verdict="accept", reason="Gate executed the milestone check.", checks=["test_required"])

    monkeypatch.setattr(rsi, "execute_run", execute)
    monkeypatch.setattr(rsi.rsi_acceptance, "evaluate", assess)
    monkeypatch.setattr(rsi.settings, "rsi_auto_evidence", True)
    monkeypatch.setattr(rsi.settings, "rsi_interval_s", 0)
    await rsi._loop(key, "Improve reliable dispatch", None, "pinned-base")
    assert [entry[0] for entry in order] == ["prerequisite", "dependent"]
    assert order[1][2] == order[0][1]
    assert (await rsi.campaign(key))["status"] == "completed"
    assert (await strategy.view(key))["accepted_run"] == order[1][1]


@pytest.mark.asyncio
async def test_green_pipeline_does_not_auto_accept_without_full_gate_proof(monkeypatch):
    key = "candidate-review"
    await seed(key, [work("requires-full-evidence"), work("next", deps=["requires-full-evidence"])])

    async def execute(run_id):
        await update_run(run_id, status="merged")

    monkeypatch.setattr(rsi, "execute_run", execute)
    monkeypatch.setattr(rsi.settings, "rsi_evidence_retries", 0)
    await rsi._loop(key, "Fix verification", None, "pinned-base")
    state = await strategy.view(key)
    assert await rsi.campaign(key)
    assert (await rsi.campaign(key))["status"] == "paused"
    assert state["accepted_run"] is None
    assert {x["key"]: x["status"] for x in state["items"]} == {
        "requires-full-evidence": "blocked", "next": "pending",
    }


def test_bad_dependency_graph_is_not_actionable():
    with pytest.raises(ValueError, match="cycle"):
        strategy._validate([work("a", deps=["b"]), work("b", deps=["a"])])


@pytest.mark.asyncio
async def test_published_normal_work_is_deferred_if_new_blocker_appears():
    await seed("release-hold", [work("cosmetic")])
    await strategy.next_work("release-hold")
    proposed = await candidate("release-hold", work_key="cosmetic")
    await mark_published(proposed.id, "test_cosmetic")
    await strategy.report_blocker("release-hold", strategy.BlockerDraft(
        title="Release evidence gap",
        evidence="The existing release path has no check for an ignored run result.",
        acceptance="A deliberately ignored run result blocks release.",
        run_id=proposed.id,
    ))
    assert await strategy.finish("release-hold", "cosmetic", proposed.id, proposed.id, {
        "full_gate_passed": True,
    }) == "pending"
    plan = await strategy.view("release-hold")
    assert plan["accepted_run"] is None
    assert any(d["action"] == "deferred" for d in plan["decisions"])
    assert (await strategy.next_work("release-hold"))["title"] == "Release evidence gap"


@pytest.mark.asyncio
async def test_roadmap_http_exposes_blocker_and_selection():
    import httpx

    from swarm.api.main import app

    await seed("http-roadmap", [work("cosmetic", priority=100)])
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/api/rsi/http-roadmap/blockers", json={
            "title": "False green", "evidence": "A deliberately bad result bypasses the current gate.",
            "acceptance": "A bad result is rejected by the gate.",
        })
        assert response.status_code == 200
        blocker_key = response.json()["key"]
        assert (await strategy.next_work("http-roadmap"))["key"] == blocker_key
        response = await client.get("/api/rsi/http-roadmap/roadmap")
        assert response.status_code == 200
        body = response.json()
        assert body["decisions"][0]["work_key"] == blocker_key
        assert body["decisions"][0]["data"]["deferred"] == ["cosmetic"]
        assert (await client.get("/api/rsi/does-not-exist/roadmap")).status_code == 404


@pytest.mark.asyncio
async def test_autonomous_rsi_repairs_evidence_then_advances(monkeypatch):
    from swarm.rsi_acceptance import Assessment

    key = "auto-evidence"
    await seed(key, [work("prove", priority=90), work("follow", deps=["prove"])])
    calls = []
    published = []

    async def execute(run_id):
        run = await get_run(run_id)
        calls.append(run)
        await mark_published(run.id, "test_scoping")
        published.append(run.id)

    async def assess(w, run_id):
        if len(published) == 1:
            return Assessment(verdict="repair", reason="No proof of scoping.", next_check="Replay the foreign event.")
        return Assessment(verdict="accept", reason="Recorded the matching assertion.", checks=["test_scoping"])

    monkeypatch.setattr(rsi.settings, "rsi_auto_evidence", True)
    monkeypatch.setattr(rsi.settings, "rsi_interval_s", 0)
    monkeypatch.setattr(rsi, "execute_run", execute)
    monkeypatch.setattr(rsi.rsi_acceptance, "evaluate", assess)
    await rsi._loop(key, "prove isolation", None, "pinned-base")
    assert [run.cost["rsi_work"] for run in calls] == ["prove", "prove", "follow"]
    assert calls[1].parent_id is None and "Replay the foreign event." in calls[1].goal
    assert calls[2].parent_id == calls[1].id
    assert calls[0].id != calls[2].parent_id
    decisions = (await strategy.view(key))["decisions"]
    assert any(d["action"] == "evidence_retry" for d in decisions)
    assert (await rsi.campaign(key))["status"] == "completed"


@pytest.mark.asyncio
async def test_unproven_autonomous_roadmap_has_finite_repair_budget(monkeypatch):
    from swarm.rsi_acceptance import Assessment

    key = "finite-repairs"
    await seed(key, [work("missing-proof")])
    attempts = []

    async def execute(run_id):
        attempts.append(run_id)
        await mark_published(run_id, "test_unrelated")

    async def assess(*args):
        return Assessment(verdict="repair", reason="No matching check ran.", next_check="Run the focused test.")

    monkeypatch.setattr(rsi.settings, "rsi_auto_evidence", True)
    monkeypatch.setattr(rsi.settings, "rsi_evidence_retries", 1)
    monkeypatch.setattr(rsi, "execute_run", execute)
    monkeypatch.setattr(rsi.rsi_acceptance, "evaluate", assess)
    await rsi._loop(key, "verify isolation", None, "pinned-base")
    assert len(attempts) == 2
    assert (await rsi.campaign(key))["status"] == "paused"
    plan = await strategy.view(key)
    assert plan["accepted_run"] is None and plan["items"][0]["status"] == "blocked"


def test_verifier_evidence_excludes_skipped_or_failing_tests(tmp_path):
    from swarm.tools.verify import _passed_junit

    p = tmp_path / "checks.xml"
    p.write_text("""<testsuites><testsuite>
      <testcase classname="scope" name="real_check" />
      <testcase classname="scope" name="optional"><skipped /></testcase>
      <testcase classname="scope" name="false_green"><failure /></testcase>
    </testsuite></testsuites>""")
    assert _passed_junit(p) == ["scope::real_check"]


@pytest.mark.asyncio
async def test_independent_reviewer_cannot_cite_unexecuted_check(monkeypatch):
    from types import SimpleNamespace
    from swarm import rsi_acceptance as acceptance

    async def get_candidate(_):
        return SimpleNamespace(status="merged", project="agent-harness", cost={"published_ref": "a" * 40, "base_ref": "b" * 40})

    async def nodes(_):
        return [{"name": "verify:full", "status": "done",
                 "metrics": {"passed": True, "verified_checks": ["scope::smoke"]}}]

    async def git_show(*args, **kwargs):
        return "+relevant code"

    async def invented_result(_):
        return acceptance.Assessment(verdict="accept", reason="Looks good.", checks=["scope::not_run"])

    monkeypatch.setattr(acceptance, "get_run", get_candidate)
    monkeypatch.setattr(acceptance, "list_nodes", nodes)
    monkeypatch.setattr(acceptance, "load_manifest", lambda _: SimpleNamespace(repo="."))
    monkeypatch.setattr(acceptance, "_run", git_show)
    monkeypatch.setattr(acceptance, "_judge", invented_result)
    result = await acceptance.evaluate({"title": "Scope", "acceptance": "Prove separation"}, "candidate")
    assert result.verdict == "unavailable"
    assert "did not execute" in result.reason


@pytest.mark.asyncio
async def test_acceptance_outage_rechecks_same_candidate_after_resume(monkeypatch):
    from swarm.rsi_acceptance import Assessment

    key = "resume-independent-review"
    await seed(key, [work("prove")])
    builds, reviews = [], []

    async def execute(run_id):
        builds.append(run_id)
        await mark_published(run_id, "test_deliverable")

    async def assess(item, run_id):
        reviews.append(run_id)
        if len(reviews) <= 2:
            return Assessment(verdict="unavailable", reason="Provider timed out.")
        return Assessment(verdict="accept", reason="Checked the actual candidate.", checks=["test_deliverable"])

    monkeypatch.setattr(rsi, "execute_run", execute)
    monkeypatch.setattr(rsi.rsi_acceptance, "evaluate", assess)
    monkeypatch.setattr(rsi.settings, "rsi_auto_evidence", True)
    monkeypatch.setattr(rsi.settings, "rsi_interval_s", 0)
    await rsi._loop(key, "prove", None, "pinned-base")
    plan = await strategy.view(key)
    assert (await rsi.campaign(key))["status"] == "paused"
    assert plan["items"][0]["status"] == "review"
    assert plan["items"][0]["evidence"].get("evidence_retries", 0) == 0
    assert [x["action"] for x in plan["decisions"]].count("review_unavailable") == 2
    monkeypatch.setattr(rsi, "_launch", lambda *args, **kwargs: None)
    await rsi.recover_campaigns()  # Repeat the startup path before resuming from disk.
    await rsi.resume(key)
    await rsi._loop(key, "prove", None, "pinned-base")
    assert len(builds) == 1 and reviews == builds * 3
    assert (await strategy.view(key))["accepted_run"] == builds[0]


@pytest.mark.asyncio
async def test_failed_learning_write_rolls_back_milestone_and_allows_replay(monkeypatch):
    from swarm import evolution
    from swarm.rsi_acceptance import Assessment

    key = "transactional-review"
    await seed(key, [work("prove")])
    await strategy.next_work(key)
    run = await candidate(key, work_key="prove")
    await mark_published(run.id, "test_deliverable")
    await strategy.finish(key, "prove", run.id, run.id, {"full_gate_passed": True,
                                                        "verified_checks": ["test_deliverable"]})
    assessment = Assessment(verdict="accept", reason="Independent check passed.",
                            checks=["test_deliverable"], patch_digest="fixture")

    async def interrupted(*args, **kwargs):
        raise RuntimeError("simulated interruption before policy storage")

    monkeypatch.setattr(evolution.settings, "rsi_policy_evolution", True)
    with monkeypatch.context() as change:
        change.setattr(evolution, "observe", interrupted)
        with pytest.raises(RuntimeError, match="interruption"):
            await strategy.resolve_evidence(key, "prove", run.id, assessment)
    plan = await strategy.view(key)
    assert plan["accepted_run"] is None and plan["items"][0]["status"] == "review"
    await strategy.resolve_evidence(key, "prove", run.id, assessment)
    await strategy.resolve_evidence(key, "prove", run.id, assessment)
    assert (await strategy.view(key))["accepted_run"] == run.id
    assert [s["run_id"] for s in (await evolution.history(strategy.PROJECT))["samples"]].count(run.id) == 1


@pytest.mark.asyncio
async def test_rsi_waits_for_claimed_approval_before_deciding_to_retry(monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from swarm import graph
    from swarm.rsi_acceptance import Assessment

    key = "publication-in-progress"
    await seed(key, [work("prove")])
    claimed, may_publish = asyncio.Event(), asyncio.Event()
    approvals, attempts = [], []
    update = rsi._update

    async def observe(key, **fields):
        await update(key, **fields)
        if fields.get("note") == "Finishing the active run":
            assert (await get_run(fields["current_run"])).status == "running"
            may_publish.set()

    class Checkpoint:
        async def aget_state(self, *_):
            return SimpleNamespace(next=("publish",))

        async def ainvoke(self, _, config):
            claimed.set()
            await asyncio.wait_for(may_publish.wait(), timeout=6)
            await mark_published(config["configurable"]["thread_id"], "test_objective")
            return {"status": "merged"}

    async def execute(run_id):
        attempts.append(run_id)
        assert len(attempts) == 1
        await update_run(run_id, status="waiting_approval")
        approvals.append(asyncio.create_task(graph.approve_run(run_id, True)))
        await asyncio.wait_for(claimed.wait(), timeout=6)

    async def assess(*_):
        return Assessment(verdict="accept", reason="Confirmed the published work.", checks=["test_objective"])

    monkeypatch.setattr(graph, "build_graph", lambda *_: Checkpoint())
    monkeypatch.setattr(rsi, "_update", observe)
    monkeypatch.setattr(rsi, "execute_run", execute)
    monkeypatch.setattr(rsi.rsi_acceptance, "evaluate", assess)
    monkeypatch.setattr(rsi.settings, "rsi_auto_evidence", True)
    await rsi._loop(key, "prove", None, "pinned-base")
    assert await asyncio.gather(*approvals) == ["merged"]
    plan = await strategy.view(key)
    assert plan["accepted_run"] == attempts[0] and (await rsi.campaign(key))["status"] == "completed"
    assert all(d["action"] != "repair" for d in plan["decisions"])
