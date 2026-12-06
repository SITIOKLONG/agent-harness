from __future__ import annotations

import json
from pathlib import Path

from ..config import settings
from ..schemas import Manifest
from ..tools.worktree import _run, resolve_commit


async def publish(run_id: str, state: dict, manifest: Manifest) -> dict:
    out_dir = Path(settings.runs_dir).resolve() / run_id
    out_dir.mkdir(parents=True, exist_ok=True)

    record = {
        "run_id": run_id,
        "project": manifest.name,
        "status": "merged",
        "benchmark": state.get("benchmark_full") or None,
        "score": (state.get("m_full") or state.get("m_medium") or {}).get("score"),
        "smoke": state.get("m_smoke"),
        "medium": state.get("m_medium"),
        "full": state.get("m_full"),
        "red": state.get("red"),
        "changed": state.get("changed", []),
        **({"work_items": state["work_items"]} if state.get("work_items") else {}),
    }
    if manifest.worktree == "git" and state.get("worktree"):
        wt = state["worktree"]
        if manifest.builder_mode == "cooperative":
            commit = await resolve_commit(wt)
            if commit != state.get("integrated_commit"):
                raise RuntimeError("integration HEAD changed since the candidate was assembled")
            record["commit"] = commit
        else:
            await _run(["git", "-C", wt, "add", "-A"])
            await _run(["git", "-C", wt, "commit", "-m", f"swarm: publish {run_id}"])
            record["commit"] = await resolve_commit(wt)

    (out_dir / "publish.json").write_text(json.dumps(record, indent=2), encoding="utf-8")

    with (out_dir / "knowledge.md").open("a", encoding="utf-8") as fh:
        fh.write(
            f"\n## {run_id}\n"
            f"- score: {record['score']}\n"
            f"- changed: {', '.join(record['changed']) or '(none)'}\n"
            f"- red: {record['red']}\n"
        )

    return record
