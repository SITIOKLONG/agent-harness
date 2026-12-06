from __future__ import annotations

import argparse
import asyncio
import json
import subprocess
from pathlib import Path


async def _run(project: str, goal: str) -> int:
    from .db import init_db
    from .graph import execute_run, init_checkpointer
    from .store import create_run

    await init_db()
    await init_checkpointer()
    run = await create_run(project, goal)
    print(json.dumps(run.model_dump(mode="json"), indent=2))
    status = await execute_run(run.id)
    print(f"\nstatus: {status}")
    return 0 if status == "merged" else 1


def main() -> int:
    parser = argparse.ArgumentParser(prog="swarm")
    sub = parser.add_subparsers(dest="cmd", required=True)

    run = sub.add_parser("run", help="run one project end-to-end")
    run.add_argument("--project", required=True)
    run.add_argument("--goal", required=True)

    research = sub.add_parser(
        "research-round", help="run one isolated, operator-approved external experiment"
    )
    research.add_argument("protocol", type=Path)
    research.add_argument("--out", type=Path, required=True)
    research.add_argument("--continue-from", type=Path, help="previous completed round.json")

    sub.add_parser("serve", help="start the API + dashboard")
    sub.add_parser("info", help="list profiles")
    install = sub.add_parser("bootstrap", help="install an independent harness in a Git project")
    install.add_argument("project", type=Path)
    install.add_argument("--upstream", required=True)
    install.add_argument("--port", required=True, type=int)
    fleet = sub.add_parser("fleet", help="read a Fleet registry and print instance snapshots")
    fleet.add_argument("registry", type=Path)
    audit = sub.add_parser("audit-handoffs", help="inspect persisted handoff ownership (read-only)")
    audit.add_argument("--run-id", help="limit the audit to one claimed run")

    args = parser.parse_args()

    if args.cmd == "research-round":
        from .research_round import Round, aggregate_results, digest, execute

        try:
            spec = Round.model_validate_json(args.protocol.read_text())
            directory = args.protocol.resolve().parent
            for key in ("repo", "checkpoint", "reference", "oracle", "train_split", "eval_split"):
                setattr(spec, key, (directory / getattr(spec, key)).resolve())
            previous = None
            if args.continue_from:
                prior = json.loads(args.continue_from.read_text())
                if prior.get("status") != "completed" or prior.get(
                    "origin", prior["project"]
                ) != str(spec.repo):
                    raise ValueError(
                        "Continuation must come from a completed round of this project"
                    )
                handoff = prior["handoff"]
                if digest(Path(handoff["checkpoint"])) != handoff["sha256"]:
                    raise ValueError("Previous winning checkpoint changed")
                spec.repo, spec.revision, spec.checkpoint = (
                    Path(handoff["repo"]),
                    handoff["revision"],
                    Path(handoff["checkpoint"]),
                )
                previous = {
                    key: prior.get(key)
                    for key in ("project", "origin", "goal", "base", "decision", "errors")
                }
                previous["measurements"] = aggregate_results(prior)
            result = asyncio.run(execute(spec, args.out, previous=previous))
            print(json.dumps(result["handoff"], indent=2))
        except (OSError, ValueError, KeyError, RuntimeError) as exc:
            parser.exit(1, f"{exc}\n")
        return 0

    if args.cmd == "bootstrap":
        from .install import bootstrap

        try:
            print(bootstrap(args.project, args.upstream, args.port))
        except (ValueError, OSError, subprocess.CalledProcessError) as exc:
            parser.error(str(exc))
        return 0

    if args.cmd == "fleet":
        from .fleet import read_fleet

        try:
            print(json.dumps(asyncio.run(read_fleet(args.registry)), indent=2))
        except (ValueError, OSError) as exc:
            parser.error(str(exc))
        return 0

    if args.cmd == "run":
        return asyncio.run(_run(args.project, args.goal))

    if args.cmd == "audit-handoffs":
        from .handoff_audit import audit_handoffs

        print(json.dumps(asyncio.run(audit_handoffs(args.run_id)), indent=2))
        return 0

    if args.cmd == "serve":
        import uvicorn

        from .config import settings

        uvicorn.run(
            "swarm.api.main:app",
            host=settings.host,
            port=settings.port,
            app_dir="src",
            reload=False,
        )
        return 0

    if args.cmd == "info":
        from .profiles import list_manifests

        for m in list_manifests():
            flag = "on " if m.enabled else "off"
            print(f"[{flag}] {m.name:12s} backend={m.backend:7s} worktree={m.worktree}")
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
