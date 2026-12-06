from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy import select
from sse_starlette.sse import EventSourceResponse

from ..agents import pool
from ..config import settings
from ..db import Session
from ..events import bus
from ..graph import approve_run, execute_run
from ..models import EventRow
from ..profiles import list_manifests, load_manifest
from ..store import (
    create_run,
    get_run,
    get_stats,
    get_verdict,
    get_verdicts,
    list_agent_runs,
    list_nodes,
    list_runs,
    update_run,
)

router = APIRouter(prefix="/api")


class NewRun(BaseModel):
    project: str
    goal: str
    parent_id: str | None = None


class Steer(BaseModel):
    text: str


class Approval(BaseModel):
    approved: bool = True


def _event(row: EventRow) -> dict:
    return {
        "id": row.id,
        "run_id": row.run_id,
        "ts": row.ts.isoformat(),
        "node": row.node,
        "role": row.role,
        "kind": row.kind,
        "message": row.message,
        "data": row.data or {},
    }


@router.get("/health")
async def health():
    return {"ok": True, "app": settings.app_name}


@router.get("/projects")
async def projects():
    out = []
    for m in list_manifests():
        out.append(
            {
                "name": m.name,
                "enabled": m.enabled,
                "description": m.description,
                "backend": m.backend,
                "worktree": m.worktree,
                "roles": m.roles,
                "tiers": sorted(m.verify.keys()),
            }
        )
    return out


@router.post("/runs")
async def new_run(body: NewRun):
    manifest = load_manifest(body.project)
    if not manifest.enabled:
        raise HTTPException(400, f"profile {body.project} is disabled")
    run = await create_run(body.project, body.goal, body.parent_id)
    asyncio.create_task(execute_run(run.id))
    return run.model_dump()


@router.get("/runs")
async def runs(project: str | None = None, limit: int = 50):
    return [r.model_dump() for r in await list_runs(project, limit)]


@router.get("/runs/{run_id}")
async def run_detail(run_id: str):
    run = await get_run(run_id)
    if not run:
        raise HTTPException(404, "run not found")
    report: dict = {}
    report_path = Path(settings.runs_dir).resolve() / run_id / "report.json"
    if report_path.exists():
        try:
            report = json.loads(report_path.read_text())
        except Exception:
            report = {}
    return {
        "run": run.model_dump(),
        "nodes": await list_nodes(run_id),
        "verdict": await get_verdict(run_id),
        "verdicts": await get_verdicts(run_id),
        "report": report,
    }


@router.get("/agents")
async def agents():
    return {
        "slots": pool.snapshot(),
        "capacities": pool.capacities(),
        "recent": await list_agent_runs(50),
    }


@router.get("/runs/{run_id}/report")
async def report_info(run_id: str):
    path = Path(settings.runs_dir).resolve() / run_id / "report.json"
    if not path.exists():
        raise HTTPException(404, "no report for this run")
    return json.loads(path.read_text())


@router.get("/runs/{run_id}/report.pdf")
async def report_pdf(run_id: str):
    path = Path(settings.runs_dir).resolve() / run_id / "report.pdf"
    if not path.exists():
        raise HTTPException(404, "no PDF report")
    return FileResponse(path, media_type="application/pdf", filename=f"{run_id}.pdf")


@router.get("/runs/{run_id}/report.tex")
async def report_tex(run_id: str):
    path = Path(settings.runs_dir).resolve() / run_id / "report.tex"
    if not path.exists():
        raise HTTPException(404, "no TeX report")
    return FileResponse(
        path, media_type="application/x-tex", filename=f"{run_id}.tex"
    )


@router.post("/runs/{run_id}/steer")
async def steer(run_id: str, body: Steer):
    run = await get_run(run_id)
    if not run:
        raise HTTPException(404, "run not found")
    await update_run(run_id, steering=body.text)
    await bus.publish(run_id, role="human", kind="message", message=body.text[:2000])
    return {"ok": True}


@router.post("/runs/{run_id}/approve")
async def approve(run_id: str, body: Approval):
    status = await approve_run(run_id, body.approved)
    return {"status": status}


@router.get("/events")
async def events(run_id: str | None = None, after_id: int = 0, limit: int = 200):
    async with Session() as session:
        stmt = select(EventRow).where(EventRow.id > after_id).order_by(EventRow.id).limit(limit)
        if run_id:
            stmt = stmt.where(EventRow.run_id == run_id)
        rows = (await session.execute(stmt)).scalars().all()
        return [_event(r) for r in rows]


@router.get("/stream")
async def stream(request: Request, run_id: str | None = None):
    async def gen():
        q = bus.subscribe()
        try:
            yield {"event": "hello", "data": json.dumps({"ok": True})}
            while True:
                if await request.is_disconnected():
                    break
                try:
                    ev = await asyncio.wait_for(q.get(), timeout=15)
                except TimeoutError:
                    yield {"event": "ping", "data": "{}"}
                    continue
                if run_id and ev.run_id != run_id:
                    continue
                yield {"event": "event", "data": ev.model_dump_json()}
        finally:
            bus.unsubscribe(q)

    return EventSourceResponse(gen())


@router.get("/stats")
async def stats():
    s = await get_stats()
    s.projects = len(list_manifests())
    if settings.worker_url:
        try:
            async with httpx.AsyncClient(timeout=2) as client:
                r = await client.get(settings.worker_url.rstrip("/") + "/health")
                s.workers_online = 1 if r.status_code == 200 else 0
        except Exception:
            s.workers_online = 0
    return s.model_dump()
