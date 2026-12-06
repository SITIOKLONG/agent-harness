import json
import os
import subprocess

import pytest

from swarm import evolution, graph, rsi_strategy, selection_checks
from swarm.agents import AgentPool
from swarm.db import Session, init_db
from swarm.models import RsiCampaign, RsiWork
from swarm.schemas import Manifest, TaskSpec
from swarm.store import create_run, get_run, list_nodes


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()


def local_repository(tmp_path):
    repo = tmp_path / "project"
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "config", "user.name", "Test comparator")
    git(repo, "config", "user.email", "fixture@localhost")
    (repo / "app.py").write_text("value = 0\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "Pinned parent")
    return repo, git(repo, "rev-parse", "HEAD")


def contract_dir(tmp_path, monkeypatch, project, work_key, scope, revision, *, code=None, **override):
    folder = tmp_path / "protected"
    folder.mkdir()
    monkeypatch.setattr(selection_checks, "_OWNER_UID", os.getuid())
    name = "test_acceptance_comparator.py"
    (folder / name).write_text(code or "from app import value\ndef test_value():\n    assert value == 2\n")
    record = {"version": 1, "project": project, "work_key": work_key,
              "scope": scope, "base_ref": revision, "test_file": name, **override}
    (folder / (scope + ".json")).write_text(json.dumps(record))
    return folder


def test_contract_cannot_cross_work_base_or_path_boundaries(tmp_path, monkeypatch):
    project, work_key, scope, revision = "project", "business-work", "0" * 24, "1" * 40
    folder = contract_dir(tmp_path, monkeypatch, project, work_key, scope, revision)
    assert selection_checks._read_contract(folder, project, work_key, scope, revision)
    assert not selection_checks._read_contract(folder, project, "different-work", scope, revision)
    assert not selection_checks._read_contract(folder, project, work_key, scope, "2" * 40)
    assert not selection_checks._read_contract(folder, "foreign-project", work_key, scope, revision)
    path = folder / "test_acceptance_comparator.py"
    path.chmod(0o666)
    with pytest.raises(selection_checks.Unavailable, match="host-owned"):
        selection_checks._read_contract(folder, project, work_key, scope, revision)
    path.unlink()
    path.symlink_to("/etc/passwd")
    with pytest.raises(selection_checks.Unavailable):
        selection_checks._read_contract(folder, project, work_key, scope, revision)
    descriptor = folder / (scope + ".json")
    record = json.loads(descriptor.read_text())
    descriptor.write_text(json.dumps({**record, "test_file": "../test_acceptance_other.py"}))
    with pytest.raises(selection_checks.Unavailable, match="allowlisted"):
        selection_checks._read_contract(folder, project, work_key, scope, revision)


@pytest.fixture
def namespaces():
    try:
        subprocess.run([selection_checks._BWRAP, "--unshare-all", "--ro-bind", "/usr", "/usr",
                        "--ro-bind", "/lib", "/lib", "/usr/bin/true"],
                       check=True, capture_output=True, timeout=3)
    except (OSError, subprocess.SubprocessError):
        pytest.skip("Unprivileged bubblewrap namespaces not available")


@pytest.mark.asyncio
async def test_real_sandbox_receipts_reject_setup_skips_empty_and_imports(tmp_path, monkeypatch, namespaces):
    repo, revision = local_repository(tmp_path)
    monkeypatch.setenv("DASHBOARD_PASSWORD", "DO_NOT_COPY_RUNTIME_SECRET")
    secret_file = tmp_path / "host-only.txt"
    secret_file.write_text("DO_NOT_MOUNT")
    cases = [
        ("from app import value\ndef test_checked():\n"
         "    import os\n    from pathlib import Path\n"
         f"    assert 'DASHBOARD_PASSWORD' not in os.environ and not Path({str(secret_file)!r}).exists()\n"
         "    assert value == 1\n", "assertion_failed", 1),
        ("def test_good():\n    assert True\n", "passed", 1),
        ("def test_type_error():\n    raise TypeError('execution error')\n", "unavailable", 1),
        ("import no_such_sandbox_module\ndef test_broken():\n    assert False\n", "unavailable", 0),
        ("import pytest\n@pytest.fixture\ndef bad():\n    raise AssertionError()\n"
         "def test_setup(bad):\n    assert True\n", "unavailable", 1),
        ("import pytest\ndef test_skip():\n    pytest.skip()\n", "unavailable", 1),
        ("# no tests\n", "unavailable", 0),
    ]
    for code, expected, n in cases:
        card = selection_checks.Contract("0" * 24, revision, "test_acceptance_comparator.py", code.encode())
        result = await selection_checks.probe(card, str(repo))
        assert result.state == expected, result
        assert result.collected == n


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("mode", "second", "expected"),
    [("config", 2, "waiting_approval"), ("config", 3, "pruned"),
     ("absent", 2, "waiting_approval"), ("wrong-work", 2, "waiting_approval"),
     ("non-discriminating", 2, "selection_unavailable")],
)
async def test_real_tied_smoke_uses_scoped_proof_before_protected_gates(
    tmp_path, monkeypatch, namespaces, mode, second, expected,
):
    await init_db()
    repo, revision = local_repository(tmp_path)
    project = rsi_strategy.PROJECT
    title, acceptance = "Application value", "The actual app should serve value two."
    scope = evolution.scope_for(project, {"title": title, "acceptance": acceptance})
    campaign = f"selector-{mode}-{second}"
    key = "right-work"
    async with Session.begin() as session:
        session.add(RsiCampaign(id=campaign, goal=title))
        await session.flush()
        await rsi_strategy.seed(session, campaign, title, None, revision, [
            rsi_strategy.WorkDraft(key=key, title=title, acceptance=acceptance),
        ])
    run = await create_run(project, title, metadata={"base_ref": revision, "rsi_id": campaign,
                                                    "rsi_work": key, "evolution_scope": scope})
    async with Session.begin() as session:
        item = await session.get(RsiWork, (campaign, key))
        item.status, item.run_id = "running", run.id
    directory = None if mode == "absent" else contract_dir(
        tmp_path, monkeypatch, project, key, scope, revision,
        code=("def test_unrelated_behavior():\n    assert True\n" if mode == "non-discriminating" else None),
    )
    if mode == "wrong-work":
        descriptor = directory / (scope + ".json")
        record = json.loads(descriptor.read_text())
        descriptor.write_text(json.dumps({**record, "work_key": "different-work"}))
    for name, value in (("work_checks_dir", directory), ("builder_slots", 2), ("auto_approve", False),
                        ("max_attempts", 0), ("report_enabled", False),
                        ("checkpointer", "memory"), ("runs_dir", str(tmp_path / "runs"))):
        monkeypatch.setattr(graph.settings, name, value)
    monkeypatch.setattr(graph, "pool", AgentPool())
    success = "echo '{\"score\":1,\"passed\":true}'"
    manifest = Manifest(name=project, repo=str(repo), worktree="git", allow=["app.py"], backtrack_limit=0,
                        roles={"red_team": False, "writer": False},
                        verify=dict.fromkeys(("smoke", "medium", "full"), success))
    monkeypatch.setattr(graph, "load_manifest", lambda _: manifest)

    async def plan(goal, *_args, **_kwargs):
        return TaskSpec(goal=goal, summary=goal)

    async def build(_manifest, checkout, *_args, variant=0):
        from pathlib import Path
        Path(checkout.path, "app.py").write_text(f"value = {1 if variant == 0 else second}\n")
        return graph.coding.BuildResult("Controlled tied candidate", "fixture")

    monkeypatch.setattr(graph.strategist, "strategize", plan)
    monkeypatch.setattr(graph.coding, "build", build)
    await graph.init_checkpointer()
    try:
        assert await graph.execute_run(run.id) == expected
        rows = await list_nodes(run.id)
        probes = [x for x in rows if x["name"].startswith("verify:select")]
        if mode == "config":
            assert {r["name"]: r["metrics"]["state"] for r in probes} == {
                "verify:select-parent": "assertion_failed", "verify:select#0.0": "assertion_failed",
                "verify:select#0.1": "passed" if second == 2 else "assertion_failed",
            }
            assert all(r["metrics"]["collected"] == 1 for r in probes)
        if mode in {"absent", "wrong-work"}:
            assert not probes
        if mode == "non-discriminating":
            assert [r["name"] for r in probes] == ["verify:select-parent"]
        if expected == "waiting_approval":
            assert not (await get_run(run.id)).cost.get("published_ref")
            assert await graph.approve_run(run.id, True) == "merged"
            commit = (await get_run(run.id)).cost["published_ref"]
            assert git(repo, "show", commit + ":app.py") == f"value = {2 if mode == 'config' else 1}"
        else:
            assert not (await get_run(run.id)).cost.get("published_ref")
    finally:
        await graph.close_checkpointer()
