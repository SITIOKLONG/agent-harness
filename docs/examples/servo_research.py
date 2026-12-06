"""Reproduce one paired research loop in an isolated workspace, never on the dashboard DB."""
from __future__ import annotations

import argparse
import asyncio
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SIMULATION = """import json, os, random
from pathlib import Path

gain = float(Path("gain.txt").read_text())
scores = {}
for seed in json.loads(os.environ["SWARM_BENCHMARK_SEEDS"]):
    rng = random.Random(seed)
    position, velocity = rng.choice((-1, 1)) * rng.uniform(0.4, 1), 0.0
    loss = 0.0
    for _ in range(80):
        velocity += 0.1 * (-gain * position - 0.8 * velocity)
        position += 0.1 * velocity
        loss += position ** 2
    scores[seed] = loss
print(json.dumps(dict(passed=True, score=sum(scores.values()) / len(scores),
                      benchmark_id="servo-v1", seed_scores=scores)))
"""


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codex", action="store_true", help="Use the real Codex CLI rather than the scripted fixture")
    parser.add_argument("--codex-bin", default="codex")
    args = parser.parse_args()
    if args.codex and not shutil.which(args.codex_bin):
        parser.error("Codex CLI is unavailable; supply its executable path with --codex-bin.")
    root = Path(tempfile.mkdtemp(prefix="swarm-servo-"))
    repo = root / "servo"
    repo.mkdir()
    os.environ.update({
        "DATABASE_URL": f"sqlite+aiosqlite:///{root / 'swarm.db'}",
        "RUNS_DIR": str(root / "runs"), "CHECKPOINTER": "sqlite",
        "CHECKPOINTER_URL": str(root / "checkpoints.db"),
        "STRATEGIST_BACKEND": "deepseek", "RED_TEAM_BACKENDS": "deepseek", "DEEPSEEK_API_KEY": "",
        "BUILDER_BACKEND": "codex", "BUILDER_BACKENDS": "codex",
        "CODEX_BIN": args.codex_bin, "BUILDER_SLOTS": "1", "RED_TEAM_SLOTS": "1",
        "AUTO_APPROVE": "false", "REPORT_ENABLED": "false", "RSI_POLICY_EVOLUTION": "false",
        "BUILDER_TIMEOUT_S": "120", "MAX_ATTEMPTS": "1",
    })
    # Import the harness only after explicitly isolating configuration.
    from swarm import graph
    from swarm.db import init_db
    from swarm.schemas import Manifest
    from swarm.store import create_run, get_run

    def git(*args: str) -> str:
        return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()

    git("init", "-q")
    git("config", "user.name", "Servo fixture")
    git("config", "user.email", "fixture@localhost")
    (repo / "gain.txt").write_text("0.2\n")
    (repo / "simulate.py").write_text(SIMULATION)
    git("add", ".")
    git("commit", "-qm", "Fixed simulator and initial controller")
    base = git("rev-parse", "HEAD")
    manifest = Manifest(
        name="servo-example", repo=str(repo), worktree="git", allow=["gain.txt"],
        protected=["simulate.py"], verify=dict.fromkeys(
            ("smoke", "medium", "full"), shlex.quote(sys.executable) + " simulate.py"
        ),
        paired_benchmark={"benchmark_id": "servo-v1", "seeds": [1, 5, 9], "min_improvement": 0.3},
    )
    graph.load_manifest = lambda _name: manifest
    if not args.codex:
        async def scripted(_manifest, wt, _spec, error, _run_id, attempt, **_):
            if attempt:
                if not error or "no substantive candidate" not in error:
                    raise AssertionError("Previous attempt's actual failure was not supplied")
                (Path(wt.path) / "gain.txt").write_text("1.0\n")
            return graph.coding.BuildResult("Scripted controller candidate", "fixture")
        graph.coding.build = scripted

    async def run_fixture():
        await init_db()
        await graph.init_checkpointer()
        try:
            run = await create_run(manifest.name, "In gain.txt only, tune the proportional gain from 0.2 to 1.0 "
                                   "to lower position error. Do not change simulate.py or commit.")
            print(f"Artifacts: {root}\nRun: {run.id}\nPinned parent: {base}", flush=True)
            result = await graph.execute_run(run.id)
            if result != "waiting_approval":
                raise SystemExit(f"The research run did not reach approval: {result}. See the SQLite records.")
            await graph.close_checkpointer()
            await graph.init_checkpointer()
            if await graph.approve_run(run.id, True) != "merged":
                raise SystemExit("Opening the durable checkpoint did not publish the reviewed candidate.")
            resolved = await get_run(run.id)
            committed = resolved.cost["published_ref"]
            assert git("rev-parse", f"{committed}^") == base
            assert git("rev-parse", "HEAD") == base
            print((root / "runs" / run.id / "publish.json").read_text())
        finally:
            await graph.close_checkpointer()

    asyncio.run(run_fixture())


if __name__ == "__main__":
    main()
