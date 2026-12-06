"""Two real checkouts and service processes, using only temporary Git repositories."""
import json
import os
import shutil
import socket
import subprocess
import sys
import time
from contextlib import ExitStack
from pathlib import Path

import httpx
import pytest
from dotenv import dotenv_values


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args])


def new_repo(path):
    path.mkdir()
    git(path, "init", "-q")
    git(path, "config", "user.email", "smoke@example.invalid")
    git(path, "config", "user.name", "Smoke")
    git(path, "commit", "-qm", "initial", "--allow-empty")
    return path


def ports():
    with socket.socket() as a, socket.socket() as b:
        for sock in (a, b):
            sock.bind(("127.0.0.1", 0))
        return a.getsockname()[1], b.getsockname()[1]


SEED = """
import asyncio, sys
from swarm.desk import Desk
from swarm.messages import handoff
from swarm.store import create_run

async def seed(owner, base):
    await create_run("project", "Same task", run_id="same-run")
    desk = Desk("same-run")
    await desk.initialize(base, {"same-item": {"id": "same-item", "depends_on": []}})
    assert await desk.claim("same-item", owner)
    await handoff("same-run", owner, "reviewer", "review", owner + " handoff")

asyncio.run(seed(*sys.argv[1:]))
"""


def stop(proc):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)


def test_bootstrap_repo_local_exclude(tmp_path):
    from swarm.install import bootstrap

    upstream = new_repo(tmp_path / "upstream")
    primary = new_repo(tmp_path / "primary")
    root = tmp_path / "linked"
    git(primary, "worktree", "add", "--detach", str(root))
    (root / "staged").touch()
    git(root, "add", "staged")
    index = Path(os.fsdecode(git(root, "rev-parse", "--absolute-git-dir").strip())) / "index"
    before = index.read_bytes()
    checkout = bootstrap(root, str(upstream), 9181)
    config = checkout / ".env"
    config.write_text(config.read_text() + "# keep me\n")
    original = config.read_bytes()
    assert bootstrap(root, str(upstream), 9182) == checkout
    assert config.read_bytes() == original
    assert index.read_bytes() == before
    assert (primary / ".git/info/exclude").read_text().splitlines().count("/agent-harness/") == 1
    assert git(root, "status", "--porcelain") == b"A  staged\n"
    with pytest.raises(ValueError, match="does not match"):
        bootstrap(root, str(primary), 9181)

    collision = new_repo(tmp_path / "collision")
    (collision / "agent-harness").touch()
    git(collision, "add", "agent-harness")
    with pytest.raises(ValueError, match="already tracks"):
        bootstrap(collision, str(upstream), 9181)
    assert (collision / "agent-harness").is_file()


def test_two_independent_installations(tmp_path, monkeypatch):
    source = Path(__file__).resolve().parents[1]
    upstream = new_repo(tmp_path / "upstream")
    shutil.copytree(source / "swarm", upstream / "src/swarm",
                    ignore=shutil.ignore_patterns("__pycache__"))
    git(upstream, "add", "src")
    git(upstream, "commit", "-qm", "harness")
    command = [sys.executable, "-m", "swarm.cli"]

    def cli(cwd, *args, src=None, check=True):
        return subprocess.run(
            [*command, *map(str, args)], cwd=cwd, check=check, capture_output=True, text=True,
            env={**os.environ, "PYTHONPATH": str(src or cwd / "src")},
        )

    # Inherited settings from another installation cannot route these processes to it.
    monkeypatch.setenv("DATABASE_URL", "sqlite+aiosqlite:////invalid/shared.db")
    monkeypatch.setenv("PORT", "1")
    entries, procs, passwords, tokens = [], [], [], []
    with ExitStack() as stack, httpx.Client(trust_env=False, timeout=2) as client:
        for name, port in zip(("alpha", "beta"), ports(), strict=True):
            root = new_repo(tmp_path / name)
            (root / ".env").write_text("DO_NOT_COPY=secret\n")
            (root / "staged").touch()
            git(root, "add", "staged")
            index = root / ".git/index"
            before = index.read_bytes()
            args = ("bootstrap", root, "--upstream", upstream, "--port", port)
            cli(root, *args, src=source)
            checkout = root / "agent-harness"
            assert git(checkout, "rev-parse", "HEAD") == git(upstream, "rev-parse", "HEAD")
            env_file = checkout / ".env"
            assert "DO_NOT_COPY" not in env_file.read_text()
            assert env_file.stat().st_mode & 0o777 == 0o600
            env_file.write_text(env_file.read_text() + f"# {name} local edit\n")
            local_edit = env_file.read_bytes()
            (checkout / "local-edit").touch()
            cli(root, *args, src=source)
            mismatch = cli(root, "bootstrap", root, "--upstream", source.parent, "--port", port,
                           src=source, check=False)
            assert mismatch.returncode and "does not match" in mismatch.stderr
            assert env_file.read_bytes() == local_edit
            assert (checkout / "local-edit").exists()
            assert index.read_bytes() == before
            assert git(root, "status", "--porcelain").splitlines() == [b"A  staged", b"?? .env"]
            assert (root / ".git/info/exclude").read_text().splitlines().count("/agent-harness/") == 1

            # Absolute paths outside the candidate worktree, unique to each temporary install.
            state = tmp_path / f"state-{name}"
            state.mkdir()
            values = dotenv_values(env_file)
            values.update(DATABASE_URL=f"sqlite+aiosqlite:///{state}/swarm.db",
                          RUNS_DIR=str(state / "runs"),
                          CHECKPOINTER_URL=str(state / "checkpoints.db"))
            env_file.write_text("".join(f"{k}={v}\n" for k, v in values.items()))
            log = stack.enter_context((state / "service.log").open("w+"))
            env = {**os.environ, "PYTHONPATH": str(checkout / "src")}
            proc = subprocess.Popen([*command, "serve"], cwd=checkout, env=env,
                                    stdout=log, stderr=log)
            stack.callback(stop, proc)
            procs.append(proc)
            url = f"http://127.0.0.1:{port}"
            for _ in range(150):
                if proc.poll() is not None:
                    break
                try:
                    if client.get(url + "/api/health").is_success:
                        break
                except httpx.TransportError:
                    pass
                time.sleep(0.1)
            else:
                pytest.fail(f"{name} service did not start")
            assert proc.poll() is None, Path(log.name).read_text()

            subprocess.run([sys.executable, "-c", SEED, name, git(root, "rev-parse", "HEAD")
                            .decode().strip()], cwd=checkout, env=env, check=True)
            token_env = f"FLEET_TEST_{name.upper()}"
            monkeypatch.setenv(token_env, values["FLEET_READ_TOKEN"])
            entries.append(dict(instance_id=values["INSTANCE_ID"], url=url, token_env=token_env))
            passwords.append(values["DASHBOARD_PASSWORD"])
            tokens.append(values["FLEET_READ_TOKEN"])

        registry = tmp_path / "fleet.json"
        registry.write_text(json.dumps(entries))
        assert all(len(set(values)) == 2 for values in (
            [entry["instance_id"] for entry in entries], passwords, tokens,
        ))
        for i, (name, entry) in enumerate(zip(("alpha", "beta"), entries, strict=True)):
            url = entry["url"]
            auth = ("admin", passwords[i])
            profiles = client.get(url + "/api/projects", auth=auth).raise_for_status().json()
            assert [p["name"] for p in profiles] == ["project"]
            items = client.get(url + "/api/runs/same-run/work-items", auth=auth).raise_for_status().json()
            assert [(item["id"], item["owner"], item["status"]) for item in items] == [
                ("same-item", name, "building"),
            ]
            assert client.post(url + "/api/projects/project/queue", json={"goal": "write"},
                               headers={"Authorization": f"Bearer {tokens[i]}"}).status_code == 401
            assert client.get(url + "/api/fleet/snapshot", headers={
                "Authorization": f"Bearer {tokens[1-i]}",
            }).status_code == 401

        def fleet():
            return json.loads(cli(tmp_path, "fleet", registry, src=source).stdout)

        rows = fleet()
        for name, entry, row in zip(("alpha", "beta"), entries, rows, strict=True):
            assert row["status"] == "online" and row["dashboard_url"] == entry["url"] + "/"
            assert [h["message"] for h in row["handoffs"]] == [name + " handoff"]
            claims = [e for e in row["activity"] if e["kind"] == "work_item"]
            assert [e["data"]["work_item"]["owner"] for e in claims] == [name]

        stop(procs[0])
        assert client.get(entries[1]["url"] + "/api/health").is_success
        assert [row["status"] for row in fleet()] == ["offline", "online"]
