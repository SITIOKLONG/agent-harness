import os
import subprocess
import sys

import pytest
from sqlalchemy import select

from swarm import evolution, proof_profile, rsi_acceptance
from swarm.db import Session, init_db, lock_project
from swarm.models import EventRow
from swarm.schemas import Manifest
from swarm.store import add_node, create_run, finish_node, update_run
from swarm.tools.verify import _passed_junit


@pytest.mark.asyncio
async def test_red_learns_scoped_review_from_distinct_irrelevant_outcomes(tmp_path, monkeypatch):
    await init_db()
    monkeypatch.setattr(evolution.settings, "rsi_policy_evolution", True)
    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args):
        return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()

    git("init", "-q")
    git("config", "user.name", "Red proof fixture")
    git("config", "user.email", "fixture@localhost")
    (repo / "app.py").write_text("def normalize(value):\n    return value\n")
    git("add", ".")
    git("commit", "-qm", "pinned baseline")
    base = git("rev-parse", "HEAD")
    project = "review-stale-coverage"
    other_project = "review-stale-coverage-other"
    work = {"title": "Normalize leading spaces", "acceptance": "Assert that normalize strips leading spaces."}
    scope = evolution.scope_for(project, work)
    monkeypatch.setattr(rsi_acceptance, "load_manifest", lambda _:
                        Manifest(name=project, repo=str(repo), worktree="git"))
    record = {}

    async def review(payload):
        profile = record[payload["revision"]]
        profile["input"] = payload
        if profile["accepted"]:
            return rsi_acceptance.IndependentFinding(verdict="accept", reason="The current check establishes the goal.",
                                                     checks=payload["verified_checks"])
        return rsi_acceptance.IndependentFinding(
            verdict="repair", defect="missing_proof", reason="It never checks the promised normalization.",
            irrelevant_checks=[*payload["verified_checks"], "invented::did_not_run"],
        )

    monkeypatch.setattr(rsi_acceptance, "_judge", review)
    source = "from app import normalize\n\nclass TestNormalize:\n    def test_contract(self):\n"
    irrelevant = source + '        assert normalize("text") == "text"\n'
    revised = source + '        assert normalize("  text") == "text"\n'
    test_rel = "tests/test_acceptance_contract.py"

    def commit(label, app, content):
        git("reset", "--hard", base)
        (repo / "app.py").write_text(app)
        check = repo / test_rel
        check.parent.mkdir(exist_ok=True)
        check.write_text(content)
        git("add", ".")
        git("commit", "-qm", label)
        return git("rev-parse", "HEAD")

    def app(suffix):
        return f"def normalize(value):\n    return value.lstrip(){suffix}\n"

    version_one = commit("first diff", app(""), irrelevant)
    version_two = commit("second diff", app(' + ""'), irrelevant)
    improved = commit("same test name, modified assertion", app(' + ""'), revised)
    assert version_one != version_two != improved

    async def run(revision, label, *, accepted, learned=True, supplied_scope=scope, profile=True):
        git("reset", "--hard", revision)
        xml = tmp_path / f"{label}.xml"
        code = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--junitxml", str(xml), test_rel],
            env={**os.environ, "PYTHONPATH": ".", "PYTHONDONTWRITEBYTECODE": "1"},
            cwd=repo, capture_output=True, text=True,
        )
        assert code.returncode == 0, code.stdout + code.stderr
        checks = _passed_junit(xml)
        assert len(checks) == 1 and evolution.focused(checks)
        run = await create_run(project, label, metadata={"evolution_scope": supplied_scope, "base_ref": base})
        await update_run(run.id, status="merged", cost={**run.cost, "published_ref": revision})
        node = await add_node(run.id, "verify:full", "verifier")
        await finish_node(node, "done", metrics={"passed": True, "verified_checks": checks})
        record[revision] = {"accepted": accepted}
        assessment = await rsi_acceptance.evaluate(work, run.id)
        assert assessment.verdict == ("accept" if accepted else "repair")
        assert assessment.irrelevant_checks == ([] if accepted else checks)
        assert len(assessment.proof_profile) == 1
        assert assessment.proof_profile[0].locator.endswith("test_acceptance_contract.py.TestNormalize::test_contract")
        if learned:
            async with Session.begin() as session:
                await lock_project(session, project)
                await evolution.observe(
                    session, run.id, project, supplied_scope, accepted=accepted, coverage_miss=not accepted,
                    checks=checks, baseline_approved=True, reason=assessment.reason,
                    patch_digest=assessment.patch_digest, profile=assessment.proof_profile if profile else [],
                    irrelevant=assessment.irrelevant_checks, accepted_checks=assessment.checks,
                )
        return run, assessment, record[revision]["input"]

    async def learned_red():
        [policy] = [x for x in (await evolution.history(project))["policies"]
                    if x["rule"] == evolution.RED_IRRELEVANCE_RULE]
        return policy

    first, old_check, _ = await run(version_one, "discovery", accepted=False)
    assert (await learned_red())["evidence"]["discovered_on"] == first.id
    assert (await learned_red())["evidence"]["held_out"] == []
    await run(version_one, "same-patch-different-run", accepted=False)
    assert (await learned_red())["evidence"]["held_out"] == []
    second, _, _ = await run(version_two, "heldout", accepted=False)
    evidence = (await learned_red())["evidence"]
    assert evidence["held_out"] == [second.id]
    assert (evidence["baseline_misses"], evidence["candidate_misses"], evidence["false_alerts"]) == (1, 0, 0)
    assert (await learned_red())["status"] == "trial"
    # A legacy acceptance record without immutable test evidence cannot validate the trial.
    await run(improved, "legacy-positive", accepted=True, profile=False)
    assert (await learned_red())["status"] == "trial"
    assert (await learned_red())["evidence"]["profiled_positives"] == []

    latest = commit("distinct good revision", app("  # explicit intent"), revised)
    positive, revised_check, _ = await run(latest, "later-positive", accepted=True)
    assert revised_check.proof_profile[0].locator == old_check.proof_profile[0].locator
    assert revised_check.proof_profile[0].fingerprint != old_check.proof_profile[0].fingerprint
    promoted = await learned_red()
    assert promoted["status"] == "promoted" and promoted["evidence"]["positive_canary"] == positive.id
    assert promoted["evidence"]["excluded_unprofiled_positives"] == 1
    assert promoted["evidence"]["profiled_positives"] == [positive.id]

    # The same asserted name with new proof gets no advisory.
    _, fixed, _ = await run(improved, "repaired-same-name-rerun", accepted=True, learned=False)
    assert fixed.red_advisory is None
    # A match is passed to the actual independent review step, but never vetoes
    # review acceptance if the current independently evaluated application proves the claim.
    probe, proof, payload = await run(version_two, "stale-proof-probe", accepted=True, learned=False)
    assert proof.red_advisory["policy_id"] == promoted["id"]
    assert payload["learned_red_advisory"]["action"] == "prioritize_independent_review"
    assert await evolution.red_guard(probe.id, project, proof.checks) is None
    assert await evolution.red_review_advisory(probe.id, other_project, proof.proof_profile) is None
    _, foreign, _ = await run(version_two, "other-milestone", accepted=True, learned=False, supplied_scope="different")
    assert foreign.red_advisory is None
    async with Session() as session:
        event = await session.scalar(select(EventRow).where(
            EventRow.run_id == probe.id, EventRow.node == "evolution",
        ))
        assert event.data["policy_id"] == promoted["id"]
    await evolution.rollback(project, promoted["id"])
    _, rolled_back, payload = await run(version_two, "after-rollback", accepted=True, learned=False)
    assert rolled_back.red_advisory is None and "learned_red_advisory" not in payload


def test_irrelevance_replay_preserves_all_profiled_positives():
    declaration = {"locator": "test_acceptance_alpha.py::test_contract", "fingerprint": "old"}
    miss = {"run_id": "miss", "profile_version": 1, "focused_profile": {declaration["locator"]: "old"}}
    accepted = {**miss, "run_id": "good"}
    score = evolution._replay_irrelevance(declaration, [accepted, {"run_id": "legacy"}], [miss])
    assert score["baseline_misses"] == 1 and score["candidate_misses"] == 0
    assert score["false_alerts"] == 1 and score["profiled_positives"] == ["good"]
    assert score["excluded_unprofiled_positives"] == 1 and not score["promote"]


@pytest.mark.asyncio
async def test_class_shaped_pytest_module_is_not_a_focused_test(tmp_path):
    suspicious = tmp_path / "pkg" / "test_acceptance_helpers" / "TestHelpers_test.py"
    suspicious.parent.mkdir(parents=True)
    suspicious.write_text("class TestOuter:\n    def test_example(self):\n        assert True\n")
    xml = tmp_path / "report.xml"
    subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
                    "--junitxml", str(xml), str(suspicious.relative_to(tmp_path))],
                   cwd=tmp_path, check=True, capture_output=True)
    [name] = _passed_junit(xml)
    assert name.endswith("test_acceptance_helpers.TestHelpers_test.TestOuter::test_example")
    assert not evolution.focused([name])
    assert await proof_profile.evidence(str(tmp_path), "HEAD", [name]) == []


@pytest.mark.asyncio
async def test_existing_lead_and_red_require_a_new_positive_patch(monkeypatch):
    await init_db()
    monkeypatch.setattr(evolution.settings, "rsi_policy_evolution", True)
    project, scope = "positive-patch-independence", "focused-milestone"
    focused = ["test_acceptance_title::test_proof"]
    base = ["test_general::test_unrelated"]
    candidate = 0

    async def observe(*, digest, accepted, trial=None):
        nonlocal candidate
        candidate += 1
        cost = {"evolution_scope": scope, **({"lead_policy": trial} if trial else {})}
        run = await create_run(project, f"candidate {candidate}", metadata=cost)
        await update_run(run.id, status="merged", cost={**run.cost, "published_ref": f"{candidate:040x}"})
        async with Session.begin() as session:
            await lock_project(session, project)
            results = await evolution.observe(
                session, run.id, project, scope, accepted=accepted, coverage_miss=not accepted,
                baseline_approved=True, checks=focused if accepted else base,
                reason="Focused proof" if accepted else "Missing proof", patch_digest=digest, lead_trial=trial,
            )
        return run, results

    await observe(digest="old-positive", accepted=True)
    await observe(digest="discovery", accepted=False)
    _, started = await observe(digest="heldout", accepted=False)
    lead = next(x for x in started if x["role"] == "lead")
    assert {x["status"] for x in started} == {"trial"}
    for duplicate in ("discovery", "heldout", "old-positive"):
        _, changed = await observe(digest=duplicate, accepted=True, trial=lead["id"])
        assert changed == []
    assert {x["status"] for x in (await evolution.history(project))["policies"]} == {"trial"}
    new, changed = await observe(digest="untested-positive", accepted=True, trial=lead["id"])
    assert {x["role"] for x in changed if x["status"] == "promoted"} == {"lead", "red_team"}
    assert all((x["evidence"].get("canary_run") or x["evidence"].get("positive_canary")) == new.id for x in changed)


@pytest.mark.asyncio
async def test_substantive_rejections_are_lead_evidence_but_not_red_false_passes(monkeypatch):
    await init_db()
    monkeypatch.setattr(evolution.settings, "rsi_policy_evolution", True)
    project, scope = "lead-semantic-outcomes", "lead-decision-boundary"
    counter = 0

    async def observe(digest, reason, *, accepted=False, trial=None):
        nonlocal counter
        counter += 1
        run = await create_run(project, f"attempt {counter}", metadata={"evolution_scope": scope, "lead_policy": trial})
        await update_run(run.id, status="merged", cost={**run.cost, "published_ref": f"{counter:040x}"})
        async with Session.begin() as session:
            await lock_project(session, project)
            updated = await evolution.observe(
                session, run.id, project, scope, accepted=accepted, coverage_miss=False, baseline_approved=True,
                reason=reason, patch_digest=digest, checks=["test_acceptance_scope::test_decision"], lead_trial=trial,
            )
        return run, updated

    unavailable, updated = await observe("", "Provider timed out")
    assert updated == []
    first, updated = await observe("incorrect-target", "Changed the wrong output.")
    assert updated == []
    await observe("incorrect-target", "Replayed the exact same outcome.")
    second, updated = await observe("incomplete-behavior", "Does not account for the blank case.")
    [trial] = updated
    assert trial["role"] == "lead" and trial["status"] == "trial"
    assert trial["evidence"]["incumbent_failures"] == [first.id, second.id]
    assert trial["evidence"]["observations"] == [
        {"run_id": first.id, "reason": "Changed the wrong output."},
        {"run_id": second.id, "reason": "Does not account for the blank case."},
    ]
    _, updated = await observe("incorrect-target", "New verdict on original patch", accepted=True, trial=trial["id"])
    assert updated == []
    candidate, updated = await observe("independent-satisfying-patch", "All required results match.",
                                      accepted=True, trial=trial["id"])
    [promoted] = updated
    assert promoted["status"] == "promoted" and promoted["evidence"]["canary_run"] == candidate.id
    samples = (await evolution.history(project))["samples"]
    assert unavailable.id not in {row["run_id"] for row in samples}
    assert {row["outcome"] for row in samples} == {"accepted", "acceptance_rejected"}


@pytest.mark.asyncio
async def test_actual_source_distinguishes_identical_dotted_junit_ids(tmp_path):
    checked = []
    for label, filename, body in (
        ("focused", "test_acceptance_flow.py", "class TestHelpers_test:\n    def test_receipt(self): pass\n"),
        ("other", "test_acceptance_flow/TestHelpers_test.py", "def test_receipt(): pass\n"),
    ):
        root = tmp_path / label
        path = root / filename
        path.parent.mkdir(parents=True)
        path.write_text(body)
        subprocess.run(["git", "init", "-q"], cwd=root, check=True)
        subprocess.run(["git", "add", filename], cwd=root, check=True)
        subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@localhost",
                        "commit", "-qm", "Fixture sources"], cwd=root, check=True)
        xml = root / "report.xml"
        subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
                        "--rootdir", str(root), "-o", "junit_family=xunit1", "--junitxml", str(xml), filename],
                       cwd=root, check=True, capture_output=True)
        [fallback] = _passed_junit(xml)
        [canonical] = _passed_junit(xml, root)
        assert canonical.startswith(filename + "::")
        assert evolution.focused([canonical]) == (label == "focused")
        profile = await proof_profile.evidence(str(root), "HEAD", [canonical])
        assert bool(profile) == (label == "focused")
        checked.append((fallback, canonical))
    assert checked[0][0] == checked[1][0] and checked[0][1] != checked[1][1]
