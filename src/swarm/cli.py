from __future__ import annotations

import argparse
import asyncio
import json

from .config import settings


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

    sub.add_parser("serve", help="start the API + dashboard")
    sub.add_parser("info", help="list profiles")
    audit = sub.add_parser("audit-handoffs", help="inspect persisted handoff ownership (read-only)")
    audit.add_argument("--run-id", help="limit the audit to one claimed run")

    args = parser.parse_args()

    if args.cmd == "run":
        return asyncio.run(_run(args.project, args.goal))

    if args.cmd == "audit-handoffs":
        from .handoff_audit import audit_handoffs

        print(json.dumps(asyncio.run(audit_handoffs(args.run_id)), indent=2))
        return 0

    if args.cmd == "serve":
        import uvicorn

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
