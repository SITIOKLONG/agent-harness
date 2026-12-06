from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import case, func, select, update

from .db import Session
from .deployment_control import admit
from .identity import seat_id
from .models import AgentRow, EventRow, NodeRun, Run, VerdictRow
from .schemas import RunInfo, Stats


def _run_info(r: Run) -> RunInfo:
    return RunInfo(
        id=r.id,
        project=r.project,
        goal=r.goal,
        status=r.status,
        parent_id=r.parent_id,
        steering=r.steering or "",
        created_at=r.created_at,
        updated_at=r.updated_at,
        cost=r.cost or {},
    )


async def create_run(
    project: str, goal: str, parent_id: str | None = None, *,
    run_id: str | None = None, metadata: dict | None = None,
) -> RunInfo:
    async with Session() as session:
        await admit(session)
        run = Run(id=run_id or uuid.uuid4().hex[:12], project=project, goal=goal,
                  parent_id=parent_id, cost=metadata or {})
        session.add(run)
        await session.commit()
        await session.refresh(run)
        return _run_info(run)


async def get_run(run_id: str) -> RunInfo | None:
    async with Session() as session:
        run = await session.get(Run, run_id)
        return _run_info(run) if run else None


async def get_run_project(run_id: str) -> str | None:
    async with Session() as session:
        return await session.scalar(select(Run.project).where(Run.id == run_id))


async def update_run(run_id: str, **fields) -> None:
    async with Session() as session:
        run = await session.get(Run, run_id)
        if not run:
            return
        for key, value in fields.items():
            if hasattr(run, key):
                setattr(run, key, value)
        run.updated_at = datetime.now(UTC)
        await session.commit()


async def list_runs(project: str | None = None, limit: int | None = 50) -> list[RunInfo]:
    async with Session() as session:
        stmt = select(Run).order_by(Run.created_at.desc()).limit(limit)
        if project:
            stmt = stmt.where(Run.project == project)
        runs = (await session.execute(stmt)).scalars().all()
        return [_run_info(r) for r in runs]


async def add_node(run_id: str, name: str, role: str, worktree: str | None = None) -> str:
    async with Session() as session:
        node = NodeRun(
            id=uuid.uuid4().hex[:12],
            run_id=run_id,
            name=name,
            role=role,
            worktree=worktree,
            status="running",
        )
        session.add(node)
        await session.commit()
        return node.id


async def finish_node(
    node_id: str,
    status: str,
    *,
    metrics: dict | None = None,
    diff: str = "",
    detail: str = "",
    score: float | None = None,
) -> None:
    async with Session() as session:
        node = await session.get(NodeRun, node_id)
        if not node:
            return
        node.status = status
        node.metrics = metrics or {}
        node.diff = diff[:200_000]
        node.detail = detail[:20_000]
        node.score = score
        node.ended_at = datetime.now(UTC)
        await session.commit()


async def list_nodes(run_id: str) -> list[dict]:
    async with Session() as session:
        stmt = select(NodeRun).where(NodeRun.run_id == run_id).order_by(NodeRun.started_at)
        nodes = (await session.execute(stmt)).scalars().all()
        return [
            {
                "id": n.id,
                "name": n.name,
                "role": n.role,
                "status": n.status,
                "worktree": n.worktree,
                "metrics": n.metrics or {},
                "diff": n.diff,
                "detail": n.detail,
                "score": n.score,
                "started_at": n.started_at,
                "ended_at": n.ended_at,
            }
            for n in nodes
        ]


async def recent_runs(project: str, limit: int = 8) -> list[dict]:
    runs = await list_runs(project, limit)
    out = []
    for r in runs:
        nodes = await list_nodes(r.id)
        scores = [n["score"] for n in nodes if n["score"] is not None]
        out.append(
            {
                "id": r.id,
                "status": r.status,
                "goal": r.goal,
                "best_score": min(scores) if scores else None,
                "created_at": r.created_at.isoformat(),
            }
        )
    return out


async def add_verdict(
    run_id: str, decision: str, reasons: list, risks: list, confidence: float, lens: str = ""
):
    async with Session() as session:
        row = VerdictRow(
            run_id=run_id,
            decision=decision,
            lens=lens,
            reasons=reasons,
            risks=risks,
            confidence=confidence,
        )
        session.add(row)
        await session.commit()


async def get_verdict(run_id: str) -> dict | None:
    async with Session() as session:
        stmt = (
            select(VerdictRow)
            .where(VerdictRow.run_id == run_id)
            .order_by(VerdictRow.created_at.desc(), VerdictRow.id.desc())
            .limit(1)
        )
        row = (await session.execute(stmt)).scalars().first()
        if not row:
            return None
        return {
            "decision": row.decision,
            "lens": row.lens or "",
            "reasons": row.reasons or [],
            "risks": row.risks or [],
            "confidence": row.confidence,
        }


async def get_verdicts(run_id: str) -> list[dict]:
    async with Session() as session:
        stmt = (
            select(VerdictRow)
            .where(VerdictRow.run_id == run_id)
            .order_by(VerdictRow.created_at, VerdictRow.id)
        )
        rows = (await session.execute(stmt)).scalars().all()
        return [
            {
                "decision": r.decision,
                "lens": r.lens or "",
                "reasons": r.reasons or [],
                "risks": r.risks or [],
                "confidence": r.confidence,
            }
            for r in rows
        ]


async def add_agent(
    run_id: str, role: str, name: str, node: str, model: str = "", meta: dict | None = None
) -> str:
    async with Session() as session:
        row = AgentRow(
            id=uuid.uuid4().hex[:12],
            run_id=run_id,
            role=role,
            name=name,
            node=node,
            model=model,
            status="working",
            meta=meta or {},
        )
        session.add(row)
        await session.commit()
        return row.id


async def finish_agent(agent_id: str, status: str) -> None:
    async with Session() as session:
        row = await session.get(AgentRow, agent_id)
        if not row:
            return
        row.status = status
        row.ended_at = datetime.now(UTC)
        await session.commit()


async def list_agent_runs(limit: int = 50, *, project: str | None = None) -> list[dict]:
    recorded = AgentRow.meta["project"].as_string()
    owner = case((AgentRow.node == "lead:plan", recorded), else_=func.coalesce(Run.project, recorded))
    async with Session() as session:
        stmt = (
            select(AgentRow, owner).outerjoin(Run, Run.id == AgentRow.run_id)
            .order_by(AgentRow.started_at.desc(), AgentRow.id.desc()).limit(limit)
        )
        if project is not None:
            stmt = stmt.where(owner == project)
        rows = (await session.execute(stmt)).all()
        return [
            {
                "id": r.id,
                "run_id": r.run_id,
                "role": r.role,
                "name": r.name,
                "project": own_project,
                "seat_id": seat_id(own_project, r.name) if own_project and r.name else None,
                "status": r.status,
                "node": r.node,
                "model": r.model,
                "started_at": r.started_at,
                "ended_at": r.ended_at,
            }
            for r, own_project in rows
        ]


async def recover_agents() -> int:
    async with Session() as session:
        result = await session.execute(
            update(AgentRow).where(AgentRow.status == "working").values(status="interrupted")
        )
        await session.commit()
        return result.rowcount or 0


async def recover_runs() -> int:
    """Mark runs that were mid-flight when the control plane died."""
    async with Session() as session:
        result = await session.execute(
            update(Run)
            .where(Run.status.in_(["running", "queued"]))
            .values(status="interrupted")
        )
        await session.commit()
        return result.rowcount or 0


async def get_stats() -> Stats:
    async with Session() as session:
        runs = (await session.execute(select(func.count()).select_from(Run))).scalar() or 0
        running = (
            await session.execute(
                select(func.count()).select_from(Run).where(Run.status == "running")
            )
        ).scalar() or 0
        merged = (
            await session.execute(
                select(func.count()).select_from(Run).where(Run.status == "merged")
            )
        ).scalar() or 0
        blocked = (
            await session.execute(
                select(func.count()).select_from(Run).where(Run.status == "blocked")
            )
        ).scalar() or 0
        pruned = (
            await session.execute(
                select(func.count()).select_from(Run).where(Run.status == "pruned")
            )
        ).scalar() or 0
        today = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        events_today = (
            await session.execute(
                select(func.count()).select_from(EventRow).where(EventRow.ts >= today)
            )
        ).scalar() or 0
    return Stats(
        runs=runs,
        running=running,
        merged=merged,
        blocked=blocked,
        pruned=pruned,
        events_today=events_today,
    )
