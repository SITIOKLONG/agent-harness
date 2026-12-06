"""Read-only project library over durable run and evidence records."""
from pathlib import Path

from sqlalchemy import String, cast, func, or_, select
from sqlalchemy.orm import aliased

from .config import settings
from .db import Session
from .models import DeskItem, DeskRun, EventRow, NodeRun, Run, VerdictRow

FAILURES = ("blocked", "pruned", "rejected")


async def project_library(project: str, view: str, q: str, limit: int, offset: int) -> dict:
    parent = aliased(Run)
    published = Run.cost["published_ref"].as_string()
    base = func.coalesce(Run.cost["base_ref"].as_string(), parent.cost["published_ref"].as_string())
    commit = EventRow.data["commit"].as_string()
    checked_revision = select(commit).where(
        EventRow.run_id == Run.id, EventRow.kind == "metric", commit != "",
        EventRow.node.in_(("verify:medium", "verify:full")),
    ).order_by(EventRow.id.desc()).limit(1).correlate(Run).scalar_subquery()
    integrated = func.coalesce(checked_revision, func.nullif(DeskRun.head, DeskRun.base))
    terminal = select(EventRow.id).where(
        EventRow.run_id == Run.id, EventRow.kind == "status",
        or_(EventRow.node == "prune",
            EventRow.node.in_(("build", "cooperate")) & EventRow.message.startswith("blocked:"),
            (EventRow.node == "publish") & (EventRow.message == "approval denied")),
    ).order_by(EventRow.id.desc()).limit(1).correlate(Run).scalar_subquery()
    gate = select(NodeRun.id).where(
        NodeRun.run_id == Run.id, NodeRun.role == "verifier",
        NodeRun.name.like("verify:%"), NodeRun.ended_at.is_not(None),
    ).order_by(NodeRun.ended_at.desc(), NodeRun.id.desc()).limit(1).correlate(Run).scalar_subquery()
    block = select(NodeRun.detail).where(
        Run.status == "blocked", NodeRun.run_id == Run.id,
        NodeRun.status.in_(("blocked", "failed")),
        NodeRun.detail != "",
    ).order_by(NodeRun.ended_at.desc(), NodeRun.id.desc()).limit(1).correlate(Run).scalar_subquery()
    review = select(VerdictRow.id).where(
        VerdictRow.run_id == Run.id, VerdictRow.lens == "aggregate",
    ).order_by(VerdictRow.id.desc()).limit(1).correlate(Run).scalar_subquery()
    work = select(DeskItem.item_id).where(DeskItem.run_id == Run.id).exists()
    stmt = select(Run, parent.id, base, integrated, EventRow.message, NodeRun.name,
                  NodeRun.metrics, NodeRun.score, VerdictRow.decision, VerdictRow.reasons,
                  block, work).outerjoin(
        parent, (parent.id == Run.parent_id) & (parent.project == Run.project),
    ).outerjoin(DeskRun, DeskRun.run_id == Run.id).outerjoin(
        EventRow, EventRow.id == terminal,
    ).outerjoin(NodeRun, NodeRun.id == gate).outerjoin(
        VerdictRow, VerdictRow.id == review,
    ).where(Run.project == project)
    if view == "failed-approaches":
        stmt = stmt.where(Run.status.in_(FAILURES))
    elif view == "approved-bases":
        # "merged" is recorded after the publish approval path, not after a gate pass.
        stmt = stmt.where(Run.status == "merged", published != "")
    else:
        stmt = stmt.where(Run.status.in_(("waiting_approval", "merged")), integrated.is_not(None),
                          or_(Run.status != "merged", published.is_(None), published == ""))

    if q:
        stmt = stmt.where(or_(*(field.icontains(q, autoescape=True) for field in (
            Run.id, Run.status, Run.goal, parent.id, base, integrated, published,
            EventRow.message, block, NodeRun.metrics["error"].as_string(),
            cast(VerdictRow.reasons, String),
        ))))
    stmt = stmt.order_by(Run.created_at.desc(), Run.id.desc()).offset(offset).limit(limit + 1)
    async with Session() as session:
        rows = (await session.execute(stmt)).all()

    entries = []
    for row in rows[:limit]:
        (run, parent_id, base_ref, head, message, stage, metrics, score,
         decision, reasons, detail, has_work) = row
        published_ref = (run.cost or {}).get("published_ref")
        run_url = f"/r/{run.id}"
        api_url = f"/api/runs/{run.id}"
        report = Path(settings.runs_dir) / run.id / "report.json"
        failure_reason = None
        passed = (metrics or {}).get("passed")
        if run.status in FAILURES:
            gate_error = (metrics or {}).get("error") if passed is False else None
            evidence = [message, gate_error, detail, *((reasons or []) if decision == "block" else [])]
            failure_reason = " · ".join(dict.fromkeys(part[:500] for part in evidence if part))
            failure_reason = failure_reason[:1200] or (
                "Publication approval denied" if run.status == "rejected" else "No reason recorded"
            )
        entries.append({
            "project": run.project, "run_id": run.id, "goal": run.goal[:1000],
            "status": run.status, "reason": failure_reason,
            "revision": published_ref if run.status == "merged" and published_ref else head,
            "parent_revision": base_ref, "parent_run_id": parent_id,
            "publication": "published" if run.status == "merged" and published_ref else "not published",
            "review": decision,
            "validation": {"stage": stage, "passed": passed, "score": score},
            "links": {
                "run": run_url, "parent": f"/r/{parent_id}" if parent_id else None,
                "evidence": f"{run_url}#library-evidence",
                "work_items": f"{api_url}/work-items" if has_work else None,
                "report": f"{api_url}/report" if report.is_file() else None,
            },
        })
    return {"entries": entries, "next_offset": offset + limit if len(rows) > limit else None}
