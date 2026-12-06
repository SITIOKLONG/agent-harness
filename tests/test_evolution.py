import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from swarm import evolution, evolution_audit, graph, rsi, rsi_strategy
from swarm.db import Session, init_db, lock_project
from sqlalchemy import select
from swarm.models import EventRow, RsiCampaign, RsiWork
from swarm.rsi_acceptance import Assessment
from swarm.schemas import Manifest, RedVerdict, TaskSpec
from swarm.store import create_run, get_run, update_run

PROJECT = "agent-harness"


@pytest.mark.parametrize(("owner", "expected"), [
    ("src.swarm.test_acceptance_display.TestMinutes", True),
    ("src.swarm.test_acceptance_display.TestNested.TestExamples", True),
    ("src/swarm/test_acceptance_display.py", True),
    ("test_acceptance_display", True),
    ("src.swarm.test_acceptance_package.test_unrelated.TestMinutes", False),
    ("src.swarm.unrelated_test_acceptance_display", False),
    ("src.swarm.test_generic", False),
])
def test_focused_recognizes_executed_module_in_junit_classnames(owner, expected):
    assert evolution.focused([owner + "::test_acceptance_result"]) is expected


def test_red_replay_rejects_rule_that_would_block_a_previous_good_result():
    old_good = {"run_id": "known-good", "focused": False}
    older_miss = {"run_id": "holdout", "focused": False}
    result = evolution.replay(evolution.RED_RULE, [old_good], [older_miss])
    assert result["baseline_misses"] == 1
    assert result["candidate_misses"] == 0
    assert result["false_blocks"] == 1
    assert result["promote"] is False


@pytest.mark.asyncio
async def test_real_git_runner_closes_two_learning_cycles(tmp_path, monkeypatch):
    """Script models, but use actual Git, pytest evidence, graph gates and persisted policy decisions."""
    repo = tmp_path / "project"
    repo.mkdir()

    def git(*args):
        return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()

    git("init", "-q")
    git("config", "user.name", "Evolution fixture")
    git("config", "user.email", "fixture@localhost")
    (repo / "tests").mkdir()
    (repo / "tests/test_general.py").write_text("def test_unrelated_regression():\n    assert 1 + 1 == 2\n")
    git("add", ".")
    git("commit", "-qm", "fixed verifier baseline")
    base = git("rev-parse", "HEAD")
    py = shlex.quote(sys.executable)
    full = (
        'set -- tests; for f in src/test_acceptance_*.py; do '
        '[ ! -f "$f" ] || set -- "$@" "$f"; done; '
        f'{py} -m pytest -q -p no:cacheprovider --junitxml "$SWARM_JUNIT_XML" "$@" && '
        'echo \'{"passed":true,"score":1}\''
    )
    manifest = Manifest(
        name=PROJECT, repo=str(repo), worktree="git", backtrack_limit=0,
        allow=["notes.txt", "src/**"], protected=["tests/**"],
        verify={"smoke": "echo '{\"passed\":true,\"score\":1}'",
                "medium": "echo '{\"passed\":true,\"score\":1}'", "full": full},
    )
    key = "evolution-real-runner"
    await init_db()
    async with Session() as session:
        session.add(RsiCampaign(id=key, goal="Prevent release without executed scoping evidence"))
        await session.flush()
        await rsi_strategy.seed(session, key, "Prevent release without proof", None, base, [
            rsi_strategy.WorkDraft(
                key="scope", title="Prove project scoping",
                acceptance="An executed acceptance check proves the scoped output belongs to alpha.",
            ),
        ])
        await session.commit()
    calls = []

    async def plan(*args, **kwargs):
        return TaskSpec(goal="Improve proof", summary="Produce the evidence")

    async def build(_manifest, wt, spec, error, run_id, attempt, variant=0):
        run = await get_run(run_id)
        calls.append((run_id, run.cost.get("lead_policy"), run.goal))
        p = Path(wt.path)
        (p / "notes.txt").write_text("alpha" if run.cost.get("lead_policy") else f"alpha attempt {len(calls)}")
        if run.cost.get("lead_policy"):
            (p / "src").mkdir(exist_ok=True)
            (p / "src/test_acceptance_scope.py").write_text(
                "from pathlib import Path\n"
                "def test_alpha_scoped_output():\n"
                "    assert Path('notes.txt').read_text() == 'alpha'\n"
            )
        return graph.coding.BuildResult("Scripted builder supplied a reproducible candidate", "fixture")

    async def red(*args, **kwargs):
        return RedVerdict(decision="approve", reasons=["General verifier passed; no extra evidence policy"])

    async def judge(payload):
        checks = [x for x in payload["verified_checks"] if "test_alpha_scoped_output" in x]
        if checks and "test_alpha_scoped_output" in payload["patch"]:
            return Assessment(verdict="accept", reason="Independent proof check executed.", checks=checks)
        return Assessment(verdict="repair", defect="missing_proof",
                          reason="The unrelated green test did not prove project scoping.",
                          next_check="Add a focused, executable scoping check.")

    async def design(payload):
        assert len({x["run_id"] for x in payload["observed_misses"]}) == 2
        return evolution.LeadExperiment(method="contrast_two_cases", hypothesis="A general check misses scoping.",
                                        expected_observation="Only alpha appears when alpha is selected.")

    monkeypatch.setattr(evolution, "_design_experiment", design)
    monkeypatch.setattr(rsi.settings, "rsi_auto_evidence", True)
    monkeypatch.setattr(rsi.settings, "rsi_policy_evolution", True)
    monkeypatch.setattr(rsi.settings, "rsi_evidence_retries", 2)
    monkeypatch.setattr(rsi.settings, "rsi_interval_s", 0)
    monkeypatch.setattr(rsi.settings, "runs_dir", str(tmp_path / "runs"))
    monkeypatch.setattr(rsi.settings, "builder_slots", 1)
    monkeypatch.setattr(rsi.settings, "red_team_slots", 1)
    monkeypatch.setattr(rsi.settings, "auto_approve", True)
    monkeypatch.setattr(rsi.settings, "report_enabled", False)
    monkeypatch.setattr(graph, "load_manifest", lambda _: manifest)
    monkeypatch.setattr(graph.strategist, "strategize", plan)
    monkeypatch.setattr(graph.coding, "build", build)
    monkeypatch.setattr(graph.red_team, "review", red)
    monkeypatch.setattr(rsi.rsi_acceptance, "load_manifest", lambda _: manifest)
    monkeypatch.setattr(rsi.rsi_acceptance, "_judge", judge)

    await rsi._loop(key, "Prevent release without proof", None, base)
    assert [policy is None for _, policy, _ in calls] == [True, True, False]
    canary, trial_id, goal = calls[-1]
    assert "proof-first approach" in goal and "contrast_two_cases" in goal
    experiment = (await get_run(canary)).cost["lead_experiment"]
    assert experiment["registered_on"] == canary and experiment["expected_observation"] in goal
    state = await rsi_strategy.view(key)
    assert (await rsi.campaign(key))["status"] == "completed"
    assert state["accepted_run"] == canary
    one, two = [x[0] for x in calls[:2]]
    policies = (await evolution.history(PROJECT))["policies"]
    red_rule = next(p for p in policies if p["role"] == "red_team")
    lead_rule = next(p for p in policies if p["id"] == trial_id)
    assert red_rule["evidence"]["discovered_on"] == one
    assert two in red_rule["evidence"]["held_out"] and one not in red_rule["evidence"]["held_out"]
    assert red_rule["evidence"]["positive_canary"] == canary
    assert red_rule["status"] == lead_rule["status"] == "promoted"
    assert lead_rule["evidence"]["canary_run"] == canary
    assert lead_rule["evidence"]["experiment"] == experiment
    assert git("rev-parse", "HEAD") == base

    probe = await create_run(PROJECT, "probe", metadata={"evolution_scope": red_rule["scope"]})
    assert (await evolution.red_guard(probe.id, PROJECT, ["tests.test_general::test_unrelated"]))["id"] == red_rule["id"]
    assert await evolution.red_guard(probe.id, PROJECT, ["src.test_acceptance_scope::test_alpha_scoped_output"]) is None
    foreign = await create_run("other", "other project", metadata={"evolution_scope": red_rule["scope"]})
    assert await evolution.red_guard(foreign.id, "other", []) is None
    assert await evolution.red_guard(foreign.id, PROJECT, []) is None
    rolled_back = await evolution.rollback(PROJECT, red_rule["id"])
    assert rolled_back["evidence"]["rollback"]["from"] == "promoted"
    history = await evolution.history(PROJECT, run_id=two)
    assert [s["run_id"] for s in history["samples"]] == [two]
    assert sorted(p["id"] for p in history["policies"]) == sorted([red_rule["id"], trial_id])
    with pytest.raises(LookupError):
        await evolution.history("other", run_id=two)
    async with Session() as session:
        events = await session.scalars(select(EventRow).where(EventRow.run_id == canary,
                                       EventRow.node == "evolution", EventRow.role == "red_team").order_by(EventRow.id))
        assert [event.data["policy"]["status"] for event in events] == ["promoted", "rolled_back"]
    assert await evolution.red_guard(probe.id, PROJECT, []) is None

    check = await evolution_audit.audit_once()
    assert check["checked_items"] == 1 and not check["findings"]


@pytest.mark.asyncio
async def test_periodic_red_audit_assigns_and_deduplicates_repair():
    await init_db()
    key = "evolution-audit-invariant"
    async with Session() as session:
        session.add(RsiCampaign(id=key, goal="Audit release records"))
        await session.flush()
        await rsi_strategy.seed(session, key, "Audit release records", None, "base")
        work = await session.get(RsiWork, (key, "campaign-goal"))
        work.status = "accepted"
        await session.commit()
    first = await evolution_audit.audit_once()
    await evolution_audit.audit_once()
    assert len(first["findings"]) == 1
    items = (await rsi_strategy.view(key))["items"]
    [repair] = [x for x in items if x["blocker"]]
    assert repair["evidence"]["source"] == "red_team_audit"
    assert (await rsi_strategy.next_work(key))["key"] == repair["key"]


@pytest.mark.asyncio
async def test_duplicate_patch_does_not_count_as_an_independent_holdout(monkeypatch):
    await init_db()
    monkeypatch.setattr(evolution.settings, "rsi_policy_evolution", True)
    project = "proof-dedup"
    scope = evolution.scope_for(project, {"title": "Independent proof", "acceptance": "Run the focused check"})
    runs = []
    for idx, digest in enumerate(("same-diff", "same-diff", "different-diff")):
        run = await create_run(project, f"case {idx}", metadata={"evolution_scope": scope})
        await update_run(run.id, status="merged", cost={**run.cost, "published_ref": f"{idx+1}" * 40})
        runs.append(run.id)
        async with Session.begin() as session:
            await lock_project(session, project)
            variations = await evolution.observe(
                session, run.id, project, scope, accepted=False, coverage_miss=True,
                checks=["test_other::test_regression"], baseline_approved=True,
                reason="Missing independently executed evidence", patch_digest=digest,
            )
        if idx < 2:
            assert variations == []
    observed = (await evolution.history(project))["policies"]
    red, = [x for x in observed if x["role"] == "red_team"]
    assert red["status"] == "trial"
    assert red["evidence"]["discovered_on"] == runs[0]
    assert red["evidence"]["held_out"] == [runs[2]]
