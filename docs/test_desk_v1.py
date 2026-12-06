"""Opt-in Desk smoke checks. See desk-v1.md for the isolated invocation."""
import asyncio
import shlex
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import update

from swarm import cooperative, desk, graph
from swarm.agents import AgentPool
from swarm.api.routes import events, work_items
from swarm.config import settings
from swarm.db import Session, init_db
from swarm.models import DeskItem
from swarm.schemas import CooperativePlan, Manifest, WorkItem
from swarm.store import create_run, get_run


def item(name, deps=()):
    return WorkItem(id=name, summary=name, scope=[f"{name}.txt"],
                    depends_on=list(deps), acceptance=f"write {name}")


async def expire(run_id, name):
    async with Session.begin() as session:
        await session.execute(update(DeskItem).where(
            DeskItem.run_id == run_id, DeskItem.item_id == name,
        ).values(expires_at=0))


@pytest.mark.asyncio
async def test_lease_boundary():
    await init_db()
    run = await create_run("desk-test", "exclusive leases")
    board = desk.Desk(run.id)
    specs = {i.id: i.model_dump() for i in [item("parent"), item("child", ["parent"])]}
    await board.initialize("base", specs)
    claims = await asyncio.gather(*(board.claim("parent", f"slot-{i}") for i in range(8)))
    [claim] = [c for c in claims if c]
    old = claim[0]["generation"]
    assert await board.change("parent", old, "verify")
    assert await board.change("parent", old, "verified", commit="candidate")
    assert await board.claim("child", "early") is None
    await expire(run.id, "parent")

    def forbidden(*_):
        pytest.fail("stale lease reached Git publication")

    assert await board.change("parent", old, "integrate", publish=forbidden) is None
    assert (await board.items())["parent"]["status"] == "interrupted"
    assert await board.claim("parent", "premature") is None
    with desk.local_lock(run.id):
        await board.recover(retry=True)
    row, _ = await board.claim("parent", "replacement")
    generation = row["generation"]
    assert generation == old + 1
    assert await board.change("parent", old, "release", failure=("failed", "old")) is None
    assert await board.change("parent", generation, "verify")
    assert await board.change("parent", generation, "verified", commit="new")
    assert await board.change("parent", old, "integrate", publish=forbidden) is None

    def publish(head, commit):
        assert (head, commit) == ("base", "new")
        return "integrated", "next", ""

    assert await board.change("parent", generation, "integrate", publish=publish)
    assert (await board.claim("child", "now-ready"))[1] == "next"
    actions = [event["data"]["action"] for event in await events(run_id=run.id)]
    assert actions == ["claim", "verify", "verified", "expire", "retry", "claim",
                       "verify", "verified", "integrate", "release", "claim"]


def git(wt, *args):
    return subprocess.check_output(["git", "-C", str(wt), *args], text=True).strip()


@pytest.mark.asyncio
@pytest.mark.parametrize("interrupt", [False, True])
async def test_cooperative_git_gates(tmp_path, monkeypatch, interrupt):
    await init_db()
    pool = AgentPool()
    monkeypatch.setattr(graph, "pool", pool)
    monkeypatch.setattr(cooperative, "pool", pool)
    await graph.init_checkpointer()
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "config", "user.email", "desk@example.invalid")
    git(repo, "config", "user.name", "Desk smoke")
    git(repo, "commit", "-qm", "base", "--allow-empty")
    original = git(repo, "rev-parse", "HEAD")
    expected = ["fast", "slow", "child"]
    check = (
        "import json, os; from pathlib import Path; "
        "assert os.environ['SWARM_TIER'] == 'smoke' or "
        f"all(Path(n + '.txt').read_text() == n for n in {expected!r}); "
        "print(json.dumps(dict(passed=True, score=1)))"
    )
    command = shlex.join([sys.executable, "-c", check])
    manifest = Manifest(name="desk-git-smoke", repo=str(repo), worktree="git",
                        builder_mode="cooperative", allow=["*.txt"],
                        roles={"red_team": False, "writer": False},
                        verify=dict.fromkeys(("smoke", "medium", "full"), command))
    monkeypatch.setattr(settings, "auto_approve", False)
    monkeypatch.setattr(graph, "load_manifest", lambda _: manifest)
    run = await create_run(manifest.name, "Desk real Git integration")
    other = await create_run("unrelated-project", "not in this Desk")
    started, child_started = asyncio.Event(), asyncio.Event()
    built = {}

    async def plan(*_, **__):
        return CooperativePlan(items=[
            item("fast"), item("slow"), item("child", ["fast"]),
        ])

    async def build(_manifest, wt, spec, *_args, **_kwargs):
        key = spec.summary
        built.setdefault(key, []).append(wt.path)
        if key == "slow":
            started.set()
            await asyncio.wait_for(child_started.wait(), 10)
            if interrupt and len(built[key]) == 1:
                await expire(run.id, key)
        elif key == "fast":
            await asyncio.wait_for(started.wait(), 10)
        else:
            assert Path(wt.path, "fast.txt").read_text() == "fast"
            child_started.set()
        Path(wt.path, f"{key}.txt").write_text(key)
        return SimpleNamespace(summary=key)

    monkeypatch.setattr(graph.strategist, "strategize", plan)
    monkeypatch.setattr(graph.coding, "build", build)
    status = await asyncio.wait_for(graph.execute_run(run.id), 20)
    if interrupt:
        assert status == "interrupted"
        before = {row["id"]: row for row in await work_items(run.id)}
        assert before["fast"]["status"] == "integrated"
        assert before["slow"]["status"] == "interrupted"
        assert before["child"]["status"] == "integrated"
        status = await asyncio.wait_for(graph.resume_desk_run(run.id), 20)
        assert len(built["slow"]) == 2 and len(set(built["slow"])) == 2
        assert len(built["fast"]) == len(built["child"]) == 1
    assert status == "waiting_approval"
    assert not (Path(settings.runs_dir) / run.id / "publish.json").exists()
    assert await graph.approve_run(run.id) == "merged"
    final = await get_run(run.id)
    ref = final.cost["published_ref"]
    assert git(repo, "rev-list", "--count", f"{original}..{ref}") == "3"
    assert {name: git(repo, "show", f"{ref}:{name}.txt") for name in expected} == {
        name: name for name in expected
    }
    assert await work_items(other.id) == []
    rows = await work_items(run.id)
    assert {row["status"] for row in rows} == {"integrated"}
    assert all(row["commit"] and row["expires_at"] is None for row in rows)
    if interrupt:
        assert before["fast"]["commit"] == next(r for r in rows if r["id"] == "fast")["commit"]
    history = await events(run_id=run.id, limit=1000)
    phases = [(e["data"]["work_item"]["id"], e["data"]["action"])
              for e in history if e["kind"] == "work_item"]
    assert phases.index(("fast", "verify")) < phases.index(("fast", "integrate"))
    assert phases.index(("fast", "integrate")) < phases.index(("child", "claim"))
    assert phases.index(("child", "claim")) < phases.index(("slow", "verify"))
    assert all(e["run_id"] == run.id for e in history)
