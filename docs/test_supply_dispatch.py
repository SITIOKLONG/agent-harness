"""Opt-in two-project Supply smoke. See cooperative-builders.md."""
import asyncio
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from swarm import cooperative, desk
from swarm.agents import AgentPool
from swarm.config import settings
from swarm.db import init_db
from swarm.schemas import CooperativePlan, Manifest, WorkItem
from swarm.store import create_run


@pytest.mark.asyncio
async def test_ready_work_across_projects(tmp_path, monkeypatch):
    await asyncio.wait_for(init_db(), timeout=10)
    monkeypatch.setattr(settings, "builder_slots", 2)
    pool = AgentPool()
    monkeypatch.setattr(cooperative, "pool", pool)
    assert pool.capacities()["builder"] == 2
    a1_started, release_a1 = asyncio.Event(), asyncio.Event()
    requests = []
    acquire = pool.acquire

    async def record_request(role, run_id, node, **assignment):
        requests.append(node)
        return await acquire(role, run_id, node, **assignment)

    async def build(_manifest, wt, spec, *_args, **_kwargs):
        key = spec.summary
        if key == "A1":
            a1_started.set()
            await release_a1.wait()
        elif key == "B1":
            working = {slot["node"] for slot in pool.snapshot()
                       if slot["role"] == "builder" and slot["status"] == "working"}
            assert working == {"build:a1", "build:b1"}
        else:
            assert Path(wt.path, "A1.txt").read_text() == "A1"
        Path(wt.path, f"{key}.txt").write_text(key)
        return SimpleNamespace(summary=key)

    async def smoke(candidate, _attempt):
        key = candidate["work_item"]["summary"]
        passed = Path(candidate["worktree"], f"{key}.txt").read_text() == key
        return {"passed": passed, "metrics": {}}

    async def begin(node, *_):
        return node

    async def end(*_, **__):
        pass

    async def project(name, specs):
        repo = tmp_path / name
        repo.mkdir()
        for args in (("init", "-q"), ("config", "user.name", "Supply smoke"),
                     ("config", "user.email", "supply@example.invalid"),
                     ("commit", "--allow-empty", "-qm", "base")):
            subprocess.run(["git", "-C", str(repo), *args], check=True)
        manifest = Manifest(name=name, repo=str(repo), worktree="git",
                            builder_mode="cooperative", allow=["*.txt"],
                            verify=dict.fromkeys(("smoke", "medium", "full"), "true"))
        run = await create_run(name, "Supply boundary smoke")
        plan = CooperativePlan(items=[
            WorkItem(id=key.lower(), summary=key, scope=[f"{key}.txt"],
                     depends_on=[dep.lower() for dep in deps], acceptance=f"Write {key} to {key}.txt")
            for key, deps in specs
        ])
        state = {"task_spec": plan.model_dump(), "plans": [{"node": "plan"}]}
        return run.id, cooperative.run(manifest, run.id, state, begin=begin, end=end, smoke=smoke)

    monkeypatch.setattr(pool, "acquire", record_request)
    monkeypatch.setattr(cooperative.coding, "build", build)
    # Put the blocked child first so selecting before filtering is observable.
    a_id, a = await project("project-a", [("A2", ["a1"]), ("A1", [])])
    board = desk.Desk(a_id)
    async with asyncio.timeout(20), asyncio.TaskGroup() as group:
        a_task = group.create_task(a)
        await a1_started.wait()
        generation = (await board.items())["a1"]["generation"]
        _, b = await project("project-b", [("B1", [])])
        b_task = group.create_task(b)
        duplicate_claims = await asyncio.gather(
            board.claim("a1", "duplicate-1"), board.claim("a1", "duplicate-2"),
        )
        assert duplicate_claims == [None, None]
        assert (await b_task)["status"] == "integrated"
        rows = await board.items()
        assert (rows["a1"]["status"], rows["a1"]["generation"]) == ("building", generation)
        assert (rows["a2"]["status"], rows["a2"]["generation"]) == ("pending", 0)
        assert requests == ["build:a1", "build:b1"]
        release_a1.set()
        assert (await a_task)["status"] == "integrated"

    assert requests == ["build:a1", "build:b1", "build:a2"]
    assert {key: (row["status"], row["generation"])
            for key, row in (await board.items()).items()} == {
        "a1": ("integrated", 1), "a2": ("integrated", 1),
    }
