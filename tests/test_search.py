import subprocess

import pytest

from swarm.db import init_db
from swarm.schemas import Manifest
from swarm.search import backtrack, starting_ref
from swarm.store import create_run, update_run
from swarm.tools import coding, worktree


@pytest.mark.asyncio
async def test_backtrack_pins_approved_commit_and_stops_at_budget(tmp_path, monkeypatch):
    def git(*args):
        return subprocess.check_output(["git", "-C", str(tmp_path), *args], text=True).strip()

    git("init", "-q")
    git("-c", "user.name=Test", "-c", "user.email=test@localhost",
        "commit", "--allow-empty", "-m", "approved")
    approved = git("rev-parse", "HEAD")
    git("-c", "user.name=Test", "-c", "user.email=test@localhost",
        "commit", "--allow-empty", "-m", "different HEAD")
    manifest = Manifest(name="search-test", repo=str(tmp_path), worktree="git", backtrack_limit=1)
    await init_db()
    parent = await create_run(manifest.name, "parent")
    await update_run(parent.id, status="merged", cost={"published_ref": approved})
    failed = await create_run(manifest.name, "goal", parent.id)
    assert await starting_ref(manifest, failed) == approved
    failed.cost["base_ref"] = approved

    retry = await backtrack(manifest, failed, {"status": "pruned", "failure_stage": "full"})
    assert retry is not None
    assert retry.parent_id == parent.id
    assert retry.cost["backtracked_from"] == failed.id
    assert await starting_ref(manifest, retry) == approved
    monkeypatch.setattr(worktree.settings, "runs_dir", str(tmp_path / "runs"))
    wt = await worktree.create(manifest, retry.id, base_ref=approved)
    try:
        assert await worktree.resolve_commit(wt.path) == approved
    finally:
        await worktree.remove(wt)
    assert await backtrack(manifest, failed, {"status": "pruned"}) is None
    assert await backtrack(manifest, retry, {"status": "pruned"}) is None


def test_builder_env_does_not_inherit_control_plane(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "control-plane-db")
    monkeypatch.setenv("BUILDER_BACKEND", "opencode")
    monkeypatch.setenv("SWARM_METRICS", "outer-run-metrics")
    monkeypatch.setenv("TEST_BUILDER_SETTING", "custom")
    child_env = coding._builder_env()
    assert not {"DATABASE_URL", "BUILDER_BACKEND", "SWARM_METRICS"} & child_env.keys()
    assert child_env["TEST_BUILDER_SETTING"] == "custom"


@pytest.mark.asyncio
async def test_scheduler_executes_a_clean_alternative_after_prune(tmp_path, monkeypatch):
    from pathlib import Path

    from swarm import graph
    from swarm.schemas import Metrics, TaskSpec
    from swarm.store import get_run, list_runs

    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args):
        return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()

    git("init", "-q")
    git("config", "user.name", "Test")
    git("config", "user.email", "test@localhost")
    (repo / "candidate.txt").write_text("baseline")
    git("add", "candidate.txt")
    git("commit", "-m", "baseline")
    original = git("rev-parse", "HEAD")
    manifest = Manifest(
        name="scheduler-test", repo=str(repo), worktree="git", backtrack_limit=1,
        allow=["candidate.txt"], roles={"red_team": False, "writer": False},
    )
    await init_db()
    root = await create_run(manifest.name, "check clean backtracking")

    async def spec(goal, *_args, **_kwargs):
        return TaskSpec(goal=goal, summary=goal)

    async def build(_manifest, wt, _spec, _error, run_id, *_args, **_kwargs):
        path = Path(wt.path) / "candidate.txt"
        assert path.read_text() == "baseline"
        path.write_text("first failed attempt" if run_id == root.id else "clean alternative")
        return coding.BuildResult("synthetic candidate", "test")

    async def verify(_manifest, tier, run_id, *_args, **_kwargs):
        return Metrics(passed=run_id != root.id or tier != "full", score=1.0)

    monkeypatch.setattr(graph, "load_manifest", lambda _: manifest)
    monkeypatch.setattr(graph.strategist, "strategize", spec)
    monkeypatch.setattr(coding, "build", build)
    monkeypatch.setattr(graph.verify, "run", verify)
    monkeypatch.setattr(graph.settings, "runs_dir", str(tmp_path / "runs"))
    monkeypatch.setattr(graph.settings, "builder_slots", 1)
    monkeypatch.setattr(graph.settings, "auto_approve", True)

    assert await graph.execute_run(root.id) == "pruned"
    assert (await get_run(root.id)).status == "pruned"
    alternatives = [r for r in await list_runs(manifest.name) if r.cost.get("backtracked_from") == root.id]
    assert len(alternatives) == 1
    child = alternatives[0]
    assert child.status == "merged"
    assert child.cost["base_ref"] == original
    assert git("rev-parse", f"{child.cost['published_ref']}^") == original
    assert git("show", f"{child.cost['published_ref']}:candidate.txt") == "clean alternative"
    assert git("rev-parse", "HEAD") == original
