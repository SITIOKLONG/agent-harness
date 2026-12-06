from __future__ import annotations

import asyncio
import json
from pathlib import Path

from ..config import settings
from ..schemas import Manifest


async def publish(run_id: str, state: dict, manifest: Manifest) -> dict:
    out_dir = Path(settings.runs_dir).resolve() / run_id
    out_dir.mkdir(parents=True, exist_ok=True)

    record = {
        "run_id": run_id,
        "project": manifest.name,
        "status": "merged",
        "score": (state.get("m_full") or state.get("m_medium") or {}).get("score"),
        "smoke": state.get("m_smoke"),
        "medium": state.get("m_medium"),
        "full": state.get("m_full"),
        "red": state.get("red"),
        "changed": state.get("changed", []),
    }
    (out_dir / "publish.json").write_text(json.dumps(record, indent=2), encoding="utf-8")

    with (out_dir / "knowledge.md").open("a", encoding="utf-8") as fh:
        fh.write(
            f"\n## {run_id}\n"
            f"- score: {record['score']}\n"
            f"- changed: {', '.join(record['changed']) or '(none)'}\n"
            f"- red: {record['red']}\n"
        )

    if manifest.worktree == "git" and state.get("worktree"):
        wt = state["worktree"]
        try:
            await asyncio.create_subprocess_exec("git", "-C", wt, "add", "-A")
            proc = await asyncio.create_subprocess_exec(
                "git", "-C", wt, "commit", "-m", f"swarm: merge {run_id}"
            )
            await proc.wait()
        except Exception:
            pass

    return record
