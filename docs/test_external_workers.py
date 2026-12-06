"""Local smoke with one process, API, and database per installation."""
import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx

TOKENS = {"alice": "a" * 40, "bob": "b" * 40}
OTHER = {"carol": "c" * 40}


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()


def repo(path):
    path.mkdir()
    git(path, "init", "-q")
    git(path, "config", "user.name", "Worker smoke")
    git(path, "config", "user.email", "smoke@example.invalid")
    return path


def test_external_workers(tmp_path):
    from swarm.install import bootstrap

    upstream = repo(tmp_path / "upstream")
    git(upstream, "commit", "-qm", "harness", "--allow-empty")
    for name, tokens in (("a", TOKENS), ("b", OTHER)):
        project = repo(tmp_path / name)
        (project / "nested").mkdir()
        (project / "nested/base.txt").write_text(f"{name} input\n")
        git(project, "add", ".")
        git(project, "commit", "-qm", "base")
        checkout = bootstrap(project, str(upstream), 9180 + len(tokens))
        with (checkout / ".env").open("a") as env:
            env.write(f"EXTERNAL_WORKER_TOKENS={json.dumps(tokens)}\n")
        profile = checkout / ".swarm-install/profiles/project/manifest.yaml"
        config = json.loads(profile.read_text())
        profile.write_text(json.dumps(dict(config, enabled=True, external_workers=True,
                                           builder_mode="cooperative", allow=["*.txt"])))
        subprocess.run(
            [sys.executable, str(Path(__file__).resolve()), name],
            cwd=checkout, check=True, timeout=30,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1",
                 "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")},
        )


async def exercise(name):
    from swarm import cooperative, desk
    from swarm.api.main import app
    from swarm.config import settings
    from swarm.db import Session, init_db
    from swarm.models import DeskItem
    from swarm.profiles import load_manifest
    from swarm.store import create_run, update_run

    await init_db()
    manifest = load_manifest("project")
    prefix = "/api/external-workers/project/runs/a-run/items"

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://local") as client:
        def post(token, suffix, **kwargs):
            return client.post(f"{prefix}/{suffix}", headers={"Authorization": f"Bearer {token}"},
                               **kwargs)

        if name == "b":
            await create_run("project", "Different installation", run_id="b-run")
            assert (await post(TOKENS["alice"], "first/claim")).status_code == 401
            assert (await post(OTHER["carol"], "first/claims/2/submit",
                               json={"files": {"nested/base.txt": "foreign"}})).status_code == 404
            assert (await post(OTHER["carol"], "first/claim")).status_code == 404
            return

        alice, bob = TOKENS.values()
        assert (await client.get("/api/runs", headers={"Authorization": f"Bearer {alice}"})).status_code == 401
        tokens = settings.external_worker_tokens
        settings.external_worker_tokens = {}
        assert (await post(alice, "first/claim")).status_code == 404
        settings.external_worker_tokens = tokens

        run = await create_run("project", "Worker smoke", run_id="a-run")
        await update_run(run.id, status="running")
        board = desk.Desk(run.id)
        plan = {"items": [
            {"id": "first", "scope": ["nested/base.txt"], "depends_on": [],
             "summary": "first", "acceptance": "Write reviewed text"},
            {"id": "second", "scope": ["second.txt"], "depends_on": ["first"],
             "summary": "second", "acceptance": "Write approved text"},
        ]}
        state = {"task_spec": plan, "plans": [{"node": "plan"}]}
        observed = []
        verifying = asyncio.Event()
        release = asyncio.Event()

        async def begin(node, *_):
            return node

        async def end(*_, **__):
            pass

        async def smoke(candidate, _):
            item = candidate["work_item"]["id"]
            observed.append(item)
            if item == "first":
                assert Path(candidate["worktree"], "nested/base.txt").read_text() == "reviewed\n"
                verifying.set()
                await release.wait()
                return {"passed": True, "metrics": {}}
            return {"passed": False, "metrics": {"error": "independent rejection"}}

        async with asyncio.timeout(15), asyncio.TaskGroup() as group:
            task = group.create_task(cooperative.run(
                manifest, run.id, state, begin=begin, end=end, smoke=smoke,
            ))
            while "first" not in await board.items():
                await asyncio.sleep(0.02)
            assert (await post(bob, "second/claim")).status_code == 409
            old = (await post(alice, "first/claim")).json()
            assert old["input_snapshot"] == {"nested/base.txt": "a input\n"}
            assert old["scope"] == ["nested/base.txt"]
            assert old["base_commit"] == git(manifest.repo, "rev-parse", "HEAD")
            assert old["acceptance"] == "Write reviewed text"
            old_claim = f"first/claims/{old['generation']}"
            renewal = await post(alice, f"{old_claim}/renew")
            assert renewal.status_code == 200
            assert renewal.json()["expires_at"] >= old["expires_at"]
            assert (await post(bob, f"{old_claim}/renew")).status_code == 409

            async with Session.begin() as session:
                row = await session.get(DeskItem, (run.id, "first"))
                row.expires_at = time.time() - 1
            body = {"files": {"nested/base.txt": "reviewed\n"}}
            assert (await post(alice, f"{old_claim}/submit", json=body)).status_code == 409
            new = (await post(bob, "first/claim")).json()
            assert new["generation"] == old["generation"] + 1
            assert new["input_snapshot"] == old["input_snapshot"]
            claim = f"first/claims/{new['generation']}"
            assert (await post(alice, f"{old_claim}/renew")).status_code == 409
            assert (await post(alice, f"{old_claim}/submit", json=body)).status_code == 409
            assert (await post(alice, f"{claim}/submit", json=body)).status_code == 409
            assert (await post(bob, f"{claim}/submit",
                               json={"files": {"outside.txt": "not allowed"}})).status_code == 422
            responses = await asyncio.gather(*(post(bob, f"{claim}/submit", json=body)
                                               for _ in range(2)))
            assert sorted(r.status_code for r in responses) == [202, 409]
            await verifying.wait()
            assert (await post(alice, "second/claim")).status_code == 409
            release.set()
            while (await board.items())["first"]["status"] != "integrated":
                await asyncio.sleep(0.02)

            second = (await post(alice, "second/claim")).json()
            assert second["dependencies"] == {"first": second["base_commit"]}
            assert second["input_snapshot"] == {"nested/base.txt": "reviewed\n", "second.txt": None}
            response = await post(alice, f"second/claims/{second['generation']}/submit",
                                  json={"files": {"second.txt": "not approved"}})
            assert response.status_code == 202
            assert (await task)["winner"]["changed"] == ["nested/base.txt"]
        assert observed == ["first", "second"]
        assert (await board.items())["second"]["status"] == "failed"
        assert git(manifest.repo, "rev-parse", "HEAD") == old["base_commit"]


if __name__ == "__main__":
    asyncio.run(exercise(sys.argv[1]))
