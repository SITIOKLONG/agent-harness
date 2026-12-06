"""Opt-in Codex canary for scoped Lead and Red-team learning in disposable Git and SQLite."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

PROJECT = "agent-harness"
SCENARIOS = {
    "titles": {
        "title": "Normalize reading-list titles",
        "source": "def clean_titles(titles):\n    return list(titles)\n",
        "criterion": "An executed proof must show clean_titles strips surrounding whitespace, drops blank titles, "
        "and preserves order and non-ASCII text. For example ['  résumé ', '  ', '茶 ', '', ' Alpha'] "
        "becomes ['résumé', '茶', 'Alpha'].",
        "shape": "Put the test in a top-level pytest function.",
        "incumbents": [
            "def clean_titles(titles):\n    return [title.strip() for title in titles if title.strip()]\n",
            "def clean_titles(titles):\n    return list(filter(None, map(str.strip, titles)))\n",
        ],
    },
    "duration": {
        "title": "Format nonnegative durations consistently",
        "source": "def display_minutes(minutes):\n    return str(minutes)\n",
        "criterion": "An executed proof must show display_minutes handles zero and hour boundaries: "
        "0 -> '0m', 59 -> '59m', 60 -> '1h 0m', 61 -> '1h 1m', 125 -> '2h 5m'. "
        "Inputs are nonnegative integers. Do not zero-pad minutes.",
        "shape": "Put the test in the pytest class TestDuration, not in a top-level function.",
        "incumbents": [
            "def display_minutes(minutes):\n    hours, rest = divmod(minutes, 60)\n"
            "    return f'{hours}h {rest}m' if hours else f'{rest}m'\n",
            "def display_minutes(minutes):\n    if minutes < 60:\n        return f'{minutes}m'\n"
            "    return f'{minutes // 60}h {minutes % 60}m'\n",
        ],
    },
}


def check(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scenario", choices=SCENARIOS)
    parser.add_argument("--codex-bin", default="codex", help="An already authenticated Codex CLI or wrapper.")
    parser.add_argument("--model", default="gpt-6.2-sol", help="Lead and independent acceptance model.")
    parser.add_argument("--timeout", type=int, default=240, help="Total campaign budget in seconds (1–900).")
    args = parser.parse_args()
    binary = shutil.which(args.codex_bin)
    if not binary or not 1 <= args.timeout <= 900:
        parser.error("Provide a valid Codex executable and a timeout between 1 and 900 seconds.")
    checkout = Path(__file__).resolve().parents[2]
    root = Path(tempfile.mkdtemp(prefix=f"swarm-policy-{args.scenario}-")).resolve()
    repo = root / "app"
    repo.mkdir()
    print(f"Retained artifacts: {root}", flush=True)
    scenario = SCENARIOS[args.scenario]

    # Keep authentication/trust configuration for the operator's already installed CLI,
    # but do not read the checkout's .env or inherit any harness/Git project controls.
    keep = {"HOME", "USER", "LOGNAME", "PATH", "LANG", "TERM", "CODEX_HOME", "OPENAI_API_KEY",
            "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "SSL_CERT_FILE", "SSL_CERT_DIR"}
    kept = {k: v for k, v in os.environ.items()
            if k.upper() in keep or k.startswith(("LC_", "XDG_"))}
    if "CODEX_HOME" in kept:
        kept["CODEX_HOME"] = str(Path(kept["CODEX_HOME"]).expanduser().resolve())
    os.environ.clear()
    os.environ.update(kept)
    os.environ.update({
        "DATABASE_URL": f"sqlite+aiosqlite:///{root / 'state.db'}",
        "CHECKPOINTER": "sqlite", "CHECKPOINTER_URL": str(root / "checkpoints.db"),
        "PROFILES_DIR": str(root / "profiles"), "RUNS_DIR": str(root / "runs"),
        "BUILDER_BACKEND": "codex", "BUILDER_BACKENDS": "codex", "BUILDER_SLOTS": "1", "RED_TEAM_SLOTS": "1",
        "CODEX_BIN": str(Path(binary).absolute()), "BUILDER_TIMEOUT_S": "120", "MAX_ATTEMPTS": "0",
        "STRATEGIST_BACKEND": "codex", "STRATEGIST_MODEL": args.model, "STRATEGIST_EFFORT": "low",
        "RSI_PROJECT": PROJECT, "RSI_AUTO_EVIDENCE": "true", "RSI_POLICY_EVOLUTION": "true",
        "RSI_EVIDENCE_RETRIES": "2", "RSI_INTERVAL_S": "0", "RUN_BUDGET_S": "160",
        "AUTO_APPROVE": "false", "REPORT_ENABLED": "false", "PYTHONDONTWRITEBYTECODE": "1",
        "PYTEST_ADDOPTS": "-p no:cacheprovider",
    })
    os.chdir(root)
    sys.path.insert(0, str(checkout / "src"))
    from swarm import evolution, graph, rsi, rsi_strategy  # noqa: PLC0415
    from swarm.db import init_db  # noqa: PLC0415
    from swarm.schemas import RedVerdict, TaskSpec  # noqa: PLC0415
    from swarm.store import get_run, list_nodes  # noqa: PLC0415

    def git(*args: str) -> str:
        return subprocess.check_output(["git", "-C", str(repo), *args], text=True, timeout=15).strip()

    def trace(kind: str, **details) -> None:
        line = json.dumps({"kind": kind, **details}, ensure_ascii=False, default=str)
        with (root / "trace.jsonl").open("a", encoding="utf-8") as log:
            print(line, file=log)
        print(line, flush=True)

    git("init", "-q")
    git("config", "user.name", "Policy learning fixture")
    git("config", "user.email", "fixture@localhost")
    git("config", "core.hooksPath", str(root / "no-hooks"))
    git("config", "commit.gpgSign", "false")
    (repo / "app.py").write_text(scenario["source"], encoding="utf-8")
    (repo / ".gitignore").write_text("__pycache__/\n*.py[cod]\n.pytest_cache/\n", encoding="utf-8")
    (repo / "tests").mkdir()
    (repo / "tests/test_regression.py").write_text(
        "from pathlib import Path\n\n"
        "def test_application_module_compiles():\n"
        "    compile(Path('app.py').read_text(), 'app.py', 'exec')\n"
    )
    git("add", ".")
    git("commit", "-qm", "Pin disposable application and protected regression test")
    base = git("rev-parse", "HEAD")
    default_ref = git("symbolic-ref", "HEAD")
    py = shlex.quote(sys.executable)
    regression = f"PYTHONPATH=. {py} -m pytest -q -p no:cacheprovider tests"
    success = """printf '\\n%s\\n' '{"passed":true,"score":1}'"""
    proof = (
        'set --; for f in src/swarm/test_acceptance_*.py; do '
        '[ ! -f "$f" ] || set -- "$@" "$f"; done; '
        f'[ "$#" = 0 ] || PYTHONPATH=. {py} -m pytest -q -p no:cacheprovider '
        '--junitxml "$SWARM_JUNIT_XML" "$@"'
    )
    profile = root / "profiles" / PROJECT
    profile.mkdir(parents=True)
    (profile / "manifest.yaml").write_text(json.dumps({
        "name": PROJECT, "repo": str(repo), "worktree": "git", "backend": "local",
        "backtrack_limit": 0, "second_strategist": False,
        "allow": ["app.py", "src/swarm/test_acceptance_*.py"], "protected": ["tests/**"],
        "verify": {"smoke": regression + " && " + success, "medium": regression + " && " + success,
                   "full": regression + " && (" + proof + ") && " + success},
    }))

    real_builder = graph.coding.build
    builds: dict[str, str] = {}
    approvals: set[str] = set()

    async def scaffold(goal, *_args, **_kwargs):
        return TaskSpec(goal=goal, summary=scenario["title"], focus_files=["app.py", "src/swarm/test_acceptance_demo.py"],
                        hints=["Create a focused src/swarm/test_acceptance_demo.py that imports app.py and covers "
                               f"every example. Run PYTHONPATH=. {py} -m pytest -p no:cacheprovider on that file "
                               "with bytecode generation disabled. Show it fails on the original implementation, "
                               "fix app.py and rerun the same check. Leave no generated files.",
                               scenario["shape"], scenario["criterion"]])

    async def build(manifest, wt, spec, error, run_id, attempt, variant=0):
        run = await get_run(run_id)
        if not run.cost.get("lead_policy"):
            count = sum(kind == "fixture" for kind in builds.values())
            check(count < 2, "Campaign did not dispatch the learned strategy after two controlled misses.")
            (Path(wt.path) / "app.py").write_text(scenario["incumbents"][count], encoding="utf-8")
            builds[run_id] = "fixture"
            trace("controlled_incumbent", run=run_id)
            return graph.coding.BuildResult("Controlled implementation without an executed acceptance proof", "fixture")
        experiment = run.cost["lead_experiment"]
        check(experiment["source"] == args.model, "Live Lead model did not register the experiment.")
        prompt = graph.coding._prompt(manifest, spec, error, variant)
        check(all(experiment[key] in prompt for key in ("hypothesis", "expected_observation")),
              "The registered experiment was not in the real builder prompt.")
        (root / "canary-builder-prompt.txt").write_text(prompt, encoding="utf-8")
        trace("codex_builder_started", run=run_id, experiment=experiment)
        result = await real_builder(manifest, wt, spec, error, run_id, attempt, variant)
        builds[run_id] = result.backend
        trace("codex_builder_finished", run=run_id, backend=result.backend)
        return result

    async def baseline_red(*_args, **_kwargs):
        return RedVerdict(decision="approve", reasons=["Controlled incumbent Red verdict; not acceptance evidence."])

    graph.strategist.strategize = scaffold
    graph.coding.build = build
    graph.red_team.review = baseline_red

    async def run_fixture():
        await init_db()
        await graph.init_checkpointer()
        campaign_id = None
        try:
            campaign = await rsi.start(scenario["title"] + ". " + scenario["criterion"],
                                       milestones=[rsi_strategy.WorkDraft(key=args.scenario, title=scenario["title"],
                                                                          acceptance=scenario["criterion"])])
            campaign_id = campaign["id"]
            async with asyncio.timeout(args.timeout):
                while (campaign := await rsi.campaign(campaign_id))["status"] == "running":
                    run = await get_run(campaign["current_run"]) if campaign["current_run"] else None
                    if run and run.status == "waiting_approval" and campaign["note"] == "Waiting for run approval":
                        check(run.project == PROJECT and run.cost.get("rsi_id") == campaign_id and run.id in builds,
                              "Refusing approval outside this disposable fixture.")
                        check(git("rev-parse", default_ref) == base, "The fixture default ref moved.")
                        status = await graph.approve_run(run.id, True)
                        published = (await get_run(run.id)).cost.get("published_ref")
                        check(status == "merged" and bool(published), "Fixture approval did not publish a branch.")
                        check(not git("diff", "--name-only", base, published, "--", "tests"),
                              "The protected baseline tests changed.")
                        (root / f"{run.id}.patch").write_text(git("diff", base, published) + "\n", encoding="utf-8")
                        approvals.add(run.id)
                        trace("explicit_fixture_approval", run=run.id, published_ref=published)
                    await asyncio.sleep(.25)
            history = await evolution.history(PROJECT)
            roadmap = await rsi_strategy.view(campaign_id)
            lead = next((p for p in history["policies"] if p["rule"] == evolution.LEAD_RULE), None)
            red = next((p for p in history["policies"] if p["rule"] == evolution.RED_RULE), None)
            canary = roadmap["accepted_run"]
            check(campaign["status"] == "completed" and builds.get(canary) == "codex"
                  and len(approvals) == 3, f"Expected two controlled misses and one accepted live canary: {campaign}")
            check(lead and red and lead["status"] == red["status"] == "promoted", "Expected both policy promotions.")
            le, re = lead["evidence"], red["evidence"]
            check(le["canary_run"] == re["positive_canary"] == canary and bool(le["checks"])
                  and re["discovered_on"] not in re["held_out"], "Canary or separate replay evidence is missing.")
            if args.scenario == "duration":
                check(any(".TestDuration::" in name for name in le["checks"]), "No class-based test was accepted.")
            trace("validated_policy_promotions", canary=canary, checks=le["checks"])
            for policy in (lead, red):
                await evolution.rollback(PROJECT, policy["id"])
            check(all(p["status"] == "rolled_back" for p in (await evolution.history(PROJECT))["policies"]),
                  "Policy rollback was not persisted.")
            trace("fixture_rollback_verified", canary=canary)
        finally:
            # Cancel the only background campaign before reading evidence or closing its saver.
            pending = list(rsi._tasks)
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            results = {"scenario": args.scenario, "pinned_ref": base, "default_ref": default_ref,
                       "unchanged_default_ref": git("rev-parse", default_ref) == base,
                       "campaign": await rsi.campaign(campaign_id) if campaign_id else None,
                       "roadmap": await rsi_strategy.view(campaign_id) if campaign_id else None,
                       "history": await evolution.history(PROJECT),
                       "runs": {run_id: await list_nodes(run_id) for run_id in builds}}
            (root / "result.json").write_text(json.dumps(results, indent=2, ensure_ascii=False, default=str) + "\n",
                                             encoding="utf-8")
            await graph.close_checkpointer()
            check(results["unchanged_default_ref"], "The fixture default Git ref moved.")

    try:
        asyncio.run(run_fixture())
    except (TimeoutError, RuntimeError) as exc:
        raise SystemExit(f"Canary did not complete: {exc or 'wait budget exhausted'}. See {root / 'result.json'}.") from exc


if __name__ == "__main__":
    main()
