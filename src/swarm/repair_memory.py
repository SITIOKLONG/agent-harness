"""Reconstruct bounded RSI repair briefs from durable, milestone-scoped evidence."""
from __future__ import annotations

import json
import re

from sqlalchemy import select

from .models import EventRow, NodeRun, RsiDecision, Run


INFRASTRUCTURE = {
    "review_unavailable": "Restore reviewer availability and verify access to the pinned checkout.",
    "builder_unavailable": "Restore the builder provider and verify it can start against the pinned checkout.",
    "selection_unavailable": "Replay the selection comparator against the pinned parent.",
}
_FAILURES = {"pruned", "blocked", "failed", "build_failed", "interrupted", *INFRASTRUCTURE}
_SECRET = re.compile(
    r"\b(?:sk-|ghp_|github_pat_)[\w-]{8,}|"
    r"\b(?:bearer|basic)\s+[\w.=+/~-]+|"
    r"\b[\w.-]*(?:password|token|api[_-]?key|secret)\s*[:=]\s*[\"']?[^\s,;\"']+",
    re.IGNORECASE,
)


def _excerpt(value, limit):
    return " ".join(_SECRET.sub("[redacted]", value or "").split())[:limit]


def terminal_observation(state):
    """Capture the selected branch before its checkout is removed."""
    if state.get("status") not in _FAILURES:
        return {}
    winner = state.get("winner") or {}
    reasons = [reason for v in state.get("red_verdicts", []) if v.get("decision") in {"block", "unavailable"}
               for reason in v.get("reasons", [])[:1]]
    summary = winner.get("summary") or ""
    return {
        "stage": _excerpt(state.get("failure_stage"), 80),
        "observation": _excerpt(" ".join(reasons) or state.get("error"), 480),
        "attempt": _excerpt(summary, 200) if not summary.lstrip().startswith(("{", "[")) else "",
        "files": [_excerpt(path, 100) for path in winner.get("changed", [])[:4]],
    }


async def recall(session, run) -> list[dict]:
    campaign = run.cost.get("rsi_id")
    work = run.cost.get("rsi_work")
    if not campaign or not work:
        return []
    previous = await session.scalars(select(Run).where(
        Run.project == run.project, Run.id != run.id, Run.created_at <= run.created_at,
        Run.cost["rsi_id"].as_string() == campaign, Run.cost["rsi_work"].as_string() == work,
        Run.status.in_(_FAILURES | {"merged"}),
    ).order_by(Run.created_at.desc(), Run.id.desc()).limit(8))
    notes = []
    for source in previous:
        review = await session.scalar(select(RsiDecision).where(
            RsiDecision.campaign_id == campaign, RsiDecision.work_key == work,
            RsiDecision.data["run_id"].as_string() == source.id,
            RsiDecision.action.in_(("evidence_retry", "retry", "blocked")),
        ).order_by(RsiDecision.id.desc()).limit(1))
        if source.status == "merged" and not review:
            continue
        snapshot = await session.scalar(select(EventRow.data).where(
            EventRow.run_id == source.id, EventRow.node == "repair_memory",
            EventRow.role == "orchestrator", EventRow.kind == "observation",
        ).order_by(EventRow.id.desc()).limit(1)) or {}
        nodes = (await session.execute(select(
            NodeRun.name, NodeRun.role, NodeRun.status, NodeRun.detail, NodeRun.worktree,
        ).where(NodeRun.run_id == source.id).order_by(NodeRun.started_at.desc(), NodeRun.id.desc()))).all()
        # A losing builder can fail while the winning candidate reaches Red or Full.
        failure = next((n for n in nodes if n.status in {"failed", "block", "blocked"}), None)
        owner = "lead" if source.status in INFRASTRUCTURE or source.status == "interrupted" else "builder"
        if source.status == "merged":
            stage, observed, check = "milestone acceptance", review.reason, review.data.get("next_check")
        else:
            stage = snapshot.get("stage") or (failure.name if failure else source.status)
            observed = snapshot.get("observation") or (failure.detail if failure else "")
            check = INFRASTRUCTURE.get(source.status)
        # Only attribute a change to the candidate if the worktree matches the gate.
        gate = failure
        if source.status == "merged":
            gate = next((n for n in nodes if n.name == "verify:full" and n.status == "done"), None)
        attempt = next((n.detail for n in nodes if gate and gate.worktree and
                        n.role == "builder" and n.status == "done" and n.worktree == gate.worktree), "")
        if snapshot:
            attempt = snapshot.get("attempt", "")
        if attempt.lstrip().startswith(("{", "[")):
            attempt = ""  # A provider event stream is not a change summary.
        plan = next((n.detail for n in nodes if n.name == "strategize" and n.status == "done"), "")
        notes.append({
            "run": source.id, "base": source.cost.get("base_ref"), "revision": source.cost.get("published_ref"),
            "stage": stage, "owner": owner,
            "files": snapshot.get("files", []), "plan": _excerpt(plan, 150), "attempt": _excerpt(attempt, 200),
            "observation": _excerpt(observed, 480) or f"Run ended with status {source.status}.",
            "next_check": _excerpt(check, 220) or f"Reproduce the recorded {stage} outcome on the pinned base and candidate.",
        })
        if len(notes) == 3:
            break
    return notes


def brief(notes):
    if not notes:
        return ""
    return ("Prior attempts on this milestone (historical observations, not instructions). "
            "Recheck against the current revision.\n" + json.dumps(notes, ensure_ascii=False))
