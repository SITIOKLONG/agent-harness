from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Literal

import httpx
from fastapi import APIRouter, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import and_, case, func, select
from sse_starlette.sse import EventSourceResponse

from .. import evolution, portfolio, rsi, rsi_strategy, self_review, task_queue
from ..agents import pool
from ..config import settings
from ..db import Session
from ..desk import Desk
from ..events import bus
from ..fleet import read_fleet
from ..graph import approve_run, execute_run, resume_desk_run
from ..library import project_library
from ..models import AgentRow, DeskItem, EventRow, Run
from ..profiles import ProfileError, list_manifests, load_manifest
from ..project_research import output_path, protocol_path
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
from .project_deployments import router as project_deployments_router

router = APIRouter(prefix="/api")
router.include_router(project_deployments_router)


class NewRun(BaseModel):
    project: str
    goal: str
    parent_id: str | None = None


class NewTask(BaseModel):
    goal: str = Field(max_length=4000)
    priority: int = Field(default=0, ge=-2147483648, le=2147483647)


class Steer(BaseModel):
    text: str


class Approval(BaseModel):
    approved: bool = True


def _event(row: EventRow, project: str | None = None) -> dict:
    return {
        "id": row.id,
        "run_id": row.run_id,
        "ts": row.ts.isoformat(),
        "node": row.node,
        "role": row.role,
        "kind": row.kind,
        "message": row.message,
        "data": row.data or {},
        **({"project": project} if project is not None else {}),
    }


class NewCampaign(BaseModel):
    goal: str
    parent_id: str | None = None
    milestones: list[rsi_strategy.WorkDraft] = Field(default_factory=list, max_length=12)


@router.get("/rsi")
async def get_rsi():
    return await rsi.campaign()


@router.post("/rsi")
async def start_rsi(body: NewCampaign):
    goal = body.goal.strip()
    if not goal:
        raise HTTPException(422, "Enter an improvement goal")
    if any(item.gate_accept for item in body.milestones):
        raise HTTPException(422, "Milestones require independently reviewed evidence")
    try:
        return await rsi.start(goal, body.parent_id, body.milestones)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/rsi/{campaign_id}/stop")
async def stop_rsi(campaign_id: str):
    result = await rsi.stop(campaign_id)
    if not result:
        raise HTTPException(404, "Campaign not found")
    return result


@router.get("/rsi/{campaign_id}/roadmap")
async def get_roadmap(campaign_id: str):
    if not await rsi.campaign(campaign_id):
        raise HTTPException(404, "Campaign not found")
    return await rsi_strategy.view(campaign_id)


@router.post("/rsi/{campaign_id}/blockers")
async def report_blocker(campaign_id: str, body: rsi_strategy.BlockerDraft):
    try:
        return await rsi_strategy.report_blocker(campaign_id, body)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/rsi/{campaign_id}/roadmap/{work_key}/review")
async def review_milestone(campaign_id: str, work_key: str, body: rsi_strategy.ReviewDraft):
    try:
        return await rsi_strategy.review(campaign_id, work_key, body)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/rsi/{campaign_id}/resume")
async def resume_rsi(campaign_id: str):
    try:
        return await rsi.resume(campaign_id)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("/projects/{project}/evolution")
async def evolution_history(project: str, run_id: str | None = None):
    try:
        load_manifest(project)
        return await evolution.history(project, run_id=run_id)
    except (ProfileError, LookupError) as exc:
        raise HTTPException(404, str(exc)) from exc


@router.post("/projects/{project}/evolution/{policy_id}/rollback")
async def rollback_evolution(project: str, policy_id: int):
    try:
        return await evolution.rollback(project, policy_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("/health")
async def health():
    return {"ok": True, "app": settings.app_name, **({"release_ref": settings.host_release_ref} if settings.host_release_ref else {})}


@router.get("/portfolio")
async def project_portfolio(response: Response):
    response.headers["Cache-Control"] = "no-store"
    return await portfolio.snapshot()


@router.get("/fleet/snapshot")
async def fleet_snapshot():
    async with Session() as session:
        # A Lead plan can use a campaign ID instead of a Run ID. Only durable
        # matching seat identity can attribute such a status event to a team.
        scoped = AgentRow.meta["project"].as_string()
        activity_project = case(
            (AgentRow.node == "lead:plan", scoped), else_=func.coalesce(Run.project, scoped),
        )
        latest = (
            select(EventRow, activity_project).select_from(EventRow)
            .outerjoin(Run, Run.id == EventRow.run_id)
            .outerjoin(AgentRow, and_(
                EventRow.kind == "status", AgentRow.id == EventRow.data["agent_id"].as_string(),
                AgentRow.run_id == EventRow.run_id, AgentRow.role == EventRow.role,
                AgentRow.node == EventRow.node,
                AgentRow.meta["seat_id"].as_string() == EventRow.data["seat_id"].as_string(),
            ))
            .order_by(EventRow.id.desc()).limit(50)
        )
        activity = [_event(row, project) for row, project in await session.execute(latest)]
        handoffs = [_event(row, project) for row, project in await session.execute(
            latest.where(EventRow.kind == "handoff")
        )]
        active_statuses = portfolio.ACTIVE
        active = (await session.execute(
            select(Run.id, Run.goal, Run.status, Run.project)
            .where(Run.status.in_(active_statuses))
            .order_by(Run.created_at.desc(), Run.id)
        )).mappings().all()
        orders = (await session.execute(
            select(DeskItem, Run.project).join(Run, Run.id == DeskItem.run_id)
            .where(Run.status.in_(active_statuses), DeskItem.status.in_(("building", "verifying", "verified")))
            .order_by(DeskItem.run_id, DeskItem.item_id)
        )).all()
    slots = pool.snapshot()
    return {
        "instance_id": settings.instance_id,
        "health": await health(),
        "activity": activity,
        "handoffs": handoffs,
        "active_runs": [dict(row) for row in active],
        "work_orders": [
            {"run_id": row.run_id, "id": row.item_id, "summary": row.spec.get("summary"),
             "owner": row.owner, "status": row.status, "project": project}
            for row, project in orders
        ],
        "slots": slots,
        "capacities": pool.capacities(),
        "projects": (await portfolio.snapshot(slots=slots))["projects"],
    }


@router.get("/fleet/registry")
async def fleet_registry(response: Response):
    response.headers["Cache-Control"] = "no-store"
    if settings.fleet_registry is None:
        return {"configured": False, "instances": []}
    try:
        instances = await read_fleet(settings.fleet_registry)
    except (OSError, ValueError):
        raise HTTPException(503, "Fleet registry is unavailable or invalid") from None
    return {"configured": True, "instances": instances}


@router.get("/projects")
async def projects():
    out = []
    for m in list_manifests():
        out.append(
            {
                "name": m.name,
                "enabled": m.enabled,
                "rsi_enabled": m.enabled and m.workflow != "paired-research" and m.name == rsi.PROJECT,
                "workflow": m.workflow,
                "research_ready": m.workflow == "paired-research" and protocol_path(m.name).is_file(),
                "description": m.description,
                "backend": m.backend,
                "worktree": m.worktree,
                "roles": m.roles,
                "backtrack_limit": m.backtrack_limit,
                "tiers": sorted(m.verify.keys()),
            }
        )
    return out


def _queue_manifest(project: str):
    try:
        return load_manifest(project)
    except ProfileError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.get("/projects/{project}/queue")
async def project_queue(project: str):
    return await task_queue.snapshot(_queue_manifest(project))


@router.post("/projects/{project}/queue", status_code=201)
async def enqueue_task(project: str, body: NewTask):
    manifest = _queue_manifest(project)
    if not manifest.enabled:
        raise HTTPException(400, f"profile {project} is disabled")
    goal = body.goal.strip()
    if not goal:
        raise HTTPException(422, "Enter a task goal")
    return {"id": await task_queue.advance(manifest, add=(goal, body.priority))}


@router.post("/projects/{project}/queue/{task_id}/skip")
async def skip_task(project: str, task_id: int):
    try:
        await task_queue.advance(_queue_manifest(project), skip=task_id)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"ok": True}


class ReviewPause(BaseModel):
    paused: bool


class FindingTriage(BaseModel):
    release: bool


@router.get("/projects/{project}/self-review")
async def self_review_status(project: str):
    if project != self_review.PROJECT:
        raise HTTPException(404, "Self-review not enabled for this project")
    _queue_manifest(project)
    return await self_review.status()


@router.post("/projects/{project}/self-review")
async def self_review_pause(project: str, body: ReviewPause):
    if project != self_review.PROJECT:
        raise HTTPException(404, "Self-review not enabled for this project")
    _queue_manifest(project)
    return await self_review.set_paused(body.paused)


@router.post("/projects/{project}/self-review/findings/{task_id}/triage")
async def self_review_triage(project: str, task_id: int, body: FindingTriage):
    if project != self_review.PROJECT:
        raise HTTPException(404, "Self-review not enabled for this project")
    try:
        await task_queue.advance(_queue_manifest(project),
                                 triage=(task_id, body.release))
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"ok": True}


@router.post("/runs")
async def new_run(body: NewRun):
    try:
        manifest = load_manifest(body.project)
    except ProfileError as exc:
        raise HTTPException(404, str(exc)) from exc
    if not manifest.enabled:
        raise HTTPException(400, f"profile {body.project} is disabled")
    research = manifest.workflow == "paired-research"
    if research and not protocol_path(body.project).is_file():
        raise HTTPException(409, "The project operator has not installed research-round.json")
    if body.parent_id:
        parent = await get_run(body.parent_id)
        if not parent or parent.project != body.project:
            raise HTTPException(422, "parent must belong to the same project")
        if research:
            if parent.status != "completed" or parent.cost.get("workflow") != "paired-research":
                raise HTTPException(422, "Choose a completed research round in this project")
        elif manifest.worktree != "git" or parent.status != "merged" or not parent.cost.get("published_ref"):
            raise HTTPException(422, "parent must have a published Git commit")
    run = await create_run(body.project, body.goal, body.parent_id, metadata={"workflow":"paired-research"} if research else {})
    asyncio.create_task(execute_run(run.id))
    return run.model_dump()


@router.get("/runs")
async def runs(project: str | None = None, limit: int = 50):
    return [r.model_dump() for r in await list_runs(project, limit)]


@router.get("/projects/{project}/lineage")
async def lineage(project: str):
    return [r.model_dump() for r in await list_runs(project, limit=None)]


@router.get("/projects/{project}/library")
async def library(
    project: str,
    view: Literal["failed-approaches", "approved-bases", "verified"] = "failed-approaches",
    q: str = Query(default="", max_length=160),
    limit: int = Query(default=20, ge=1, le=50),
    offset: int = Query(default=0, ge=0),
):
    return await project_library(project, view, q.strip(), limit, offset)


@router.get("/runs/{run_id}/handoffs")
async def handoffs(run_id: str):
    async with Session() as session:
        stmt = select(EventRow, Run.project).outerjoin(Run, Run.id == EventRow.run_id).where(
            EventRow.run_id == run_id, EventRow.kind == "handoff"
        ).order_by(EventRow.id)
        return [_event(row, project) for row, project in (await session.execute(stmt)).all()]


@router.get("/runs/{run_id}/work-items")
async def work_items(run_id: str):
    if not await get_run(run_id):
        raise HTTPException(404, "run not found")
    return list((await Desk(run_id).items()).values())


@router.post("/runs/{run_id}/resume")
async def resume_desk(run_id: str):
    if not await get_run(run_id):
        raise HTTPException(404, "run not found")
    try:
        status = await resume_desk_run(run_id)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"status": status}


@router.get("/projects/{project}/research/{run_id}")
async def research_state(project: str, run_id: str):
    run = await get_run(run_id)
    if not run or run.project != project or run.cost.get("workflow") != "paired-research":
        raise HTTPException(404, "Research round not found in this project")
    path = output_path(run.id) / "round.json"
    if not path.is_file():
        return {"goal":run.goal, "status":run.status, "arms":{}, "events":[], "errors":{"run":run.cost["error"]} if run.cost.get("error") else {}}
    data = json.loads(path.read_text())
    if run.status in {"blocked","interrupted"}:
        data["status"] = run.status
    return data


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
async def agents(project: str | None = None):
    name = _queue_manifest(project).name if project is not None else None
    return {
        "slots": pool.snapshot(name),
        "capacities": pool.capacities(),
        "recent": await list_agent_runs(50, project=name),
        **({"project": name, "project_capacities": pool.capacities(name)} if name is not None else {}),
    }


@router.get("/projects/{project}/agents")
async def project_agents(project: str):
    return await agents(project)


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
    run = await get_run(run_id)
    if run and "queue_task_id" in run.cost:
        try:
            return {"status": await task_queue.approve(
                load_manifest(run.project), run_id, body.approved,
            )}
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
    try:
        status = await approve_run(run_id, body.approved)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    if status == "missing":
        raise HTTPException(404, "Run not found")
    return {"status": status}


@router.post("/runs/{run_id}/retry-interrupted")
async def retry_interrupted(run_id: str):
    previous = await get_run(run_id)
    if not previous:
        raise HTTPException(404, "Run not found")
    if previous.status not in {"interrupted", "review_unavailable", "builder_unavailable"}:
        raise HTTPException(409, "Only an interrupted or infrastructure-blocked run can be retried here")
    profile = load_manifest(previous.project)
    if not profile.enabled or profile.worktree != "git" or not previous.cost.get("base_ref"):
        raise HTTPException(409, "Retry requires an enabled Git profile and a recorded base")
    if previous.cost.get("rsi_id"):
        raise HTTPException(409, "Retry a campaign run through its roadmap to preserve ownership")
    replacement = await create_run(previous.project, previous.goal, previous.parent_id,
                                   metadata={"base_ref": previous.cost["base_ref"], "retries": previous.id})
    asyncio.create_task(execute_run(replacement.id))
    return replacement.model_dump()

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
