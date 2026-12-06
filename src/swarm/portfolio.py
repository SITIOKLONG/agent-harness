"""Read-only, project-attributed activity for this harness instance."""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import UTC

from sqlalchemy import String, and_, case, column, func, or_, select, values
from sqlalchemy.orm import aliased

from .agents import pool
from .config import settings
from .db import Session
from .models import NodeRun, QueueTask, RsiCampaign, RsiWork, Run
from .profiles import list_manifests

ACTIVE = ("queued", "running", "waiting_approval")
ACTIVE_PER_PROJECT = 24


def _active_runs(names: tuple[str, ...]):
    ranked = select(
        Run.id, Run.project, Run.goal, Run.status, Run.created_at,
        func.row_number().over(
            partition_by=Run.project, order_by=(Run.created_at.desc(), Run.id.desc())
        ).label("position"),
        func.count().over(partition_by=Run.project).label("active_run_count"),
    ).where(Run.project.in_(names), Run.status.in_(ACTIVE)).subquery()
    node = (
        select(NodeRun.name).where(NodeRun.run_id == ranked.c.id)
        .order_by(case((NodeRun.status == "running", 0), else_=1), NodeRun.started_at.desc(), NodeRun.id.desc())
        .limit(1).correlate(ranked).scalar_subquery()
    )
    stage = case(
        (ranked.c.status.in_(("queued", "waiting_approval")), ranked.c.status),
        else_=func.coalesce(node, "starting"),
    ).label("stage")
    return (
        select(ranked.c.id, ranked.c.project, ranked.c.goal, ranked.c.status, stage, ranked.c.active_run_count)
        .where(ranked.c.position <= ACTIVE_PER_PROJECT)
        .order_by(ranked.c.project, ranked.c.position)
    )


def _last_results(names: tuple[str, ...]):
    # One top-one index lookup per configured project, within one SQL request.
    # Unlike loading history, it returns at most one terminal result per name.
    configured = values(column("name", String(120))).data([(name,) for name in names]).cte("portfolio_profiles")
    prior = aliased(Run)
    latest_id = (
        select(prior.id).where(prior.project == configured.c.name, prior.status.not_in(ACTIVE))
        .order_by(prior.updated_at.desc(), prior.id.desc()).limit(1)
        .correlate(configured).scalar_subquery()
    )
    return select(Run.project, Run.id, Run.status, Run.updated_at).select_from(
        configured.join(Run, Run.id == latest_id)
    )


def _queues(names: tuple[str, ...], copies: tuple[str, ...]):
    # Match the queue's status semantics, including the Git publication guard.
    # A foreign/invalid run pointer is not a completed task for either project.
    published = func.coalesce(Run.cost["published_ref"].as_string(), "") != ""
    completed = and_(Run.status == "merged", or_(QueueTask.project.in_(copies), published))
    active_or_completed = or_(Run.status.in_(ACTIVE), completed)
    pending = QueueTask.run_id.is_(None)
    blocked = and_(QueueTask.run_id.is_not(None), or_(Run.id.is_(None), ~active_or_completed))
    return (
        select(
            QueueTask.project,
            func.count().filter(pending).label("pending"),
            func.count().filter(blocked).label("blocked"),
        ).select_from(QueueTask)
        .outerjoin(Run, and_(QueueTask.run_id == Run.id, QueueTask.project == Run.project))
        .where(QueueTask.project.in_(names), QueueTask.skipped.is_(False))
        .group_by(QueueTask.project)
    )


def _seat_runs(slots: list[dict]) -> list[tuple[str | None, str]]:
    claims: dict[tuple[str | None, str, str], set[str]] = defaultdict(set)
    for slot in slots:
        role, name, run_id = (slot.get(key) for key in ("role", "name", "run_id"))
        if slot.get("status") != "working" or slot.get("node") == "lead:plan" or not all(
            isinstance(value, str) and value for value in (role, name, run_id)
        ):
            continue
        project = slot.get("project")
        claims[project if isinstance(project, str) and project else None, role, name].add(run_id)
    # Duplicate emissions from a seat are not extra seats. Do not attribute a
    # contradictory snapshot's seat to either project.
    return [(project, next(iter(owners))) for (project, _, _), owners in claims.items() if len(owners) == 1]


def _campaign(project: str):
    owner = func.coalesce(RsiCampaign.current_run, RsiCampaign.last_published)
    accepted = select(func.count()).where(
        RsiWork.campaign_id == RsiCampaign.id, RsiWork.status == "accepted"
    ).correlate(RsiCampaign).scalar_subquery()
    total = select(func.count()).where(RsiWork.campaign_id == RsiCampaign.id).correlate(RsiCampaign).scalar_subquery()
    return (
        select(RsiCampaign.status, RsiCampaign.goal, RsiCampaign.iteration, accepted.label("accepted"),
               total.label("total"), RsiCampaign.note)
        .outerjoin(Run, Run.id == owner)
        .where(or_(owner.is_(None), Run.project == project))
        .order_by(RsiCampaign.created_at.desc(), RsiCampaign.id.desc()).limit(1)
    )


async def snapshot(*, slots: list[dict] | None = None) -> dict:
    manifests = {manifest.name: manifest for manifest in list_manifests()}
    projects = {
        name: {
            "name": name, "description": manifest.description, "enabled": manifest.enabled,
            "active_runs": [], "active_run_count": 0, "pending_tasks": 0, "blocked_tasks": 0,
            "last_result": None, "working_seats": 0, "campaign": None,
        }
        for name, manifest in sorted(manifests.items())
    }
    names = tuple(projects)
    if not names:
        return {"instance_id": settings.instance_id, "projects": []}
    copies = tuple(name for name in names if manifests[name].worktree != "git")
    seats = _seat_runs(pool.snapshot() if slots is None else slots)

    async with Session() as session:
        for row in (await session.execute(_active_runs(names))).mappings():
            run = dict(row)
            project = projects[run.pop("project")]
            project["active_run_count"] = run.pop("active_run_count")
            project["active_runs"].append(run)
        for row in (await session.execute(_last_results(names))).mappings():
            updated = row["updated_at"]
            projects[row["project"]]["last_result"] = {
                "id": row["id"], "status": row["status"],
                "updated_at": (updated.replace(tzinfo=UTC) if updated.tzinfo is None else updated).isoformat(),
            }
        for project, pending, blocked in (await session.execute(_queues(names, copies))):
            projects[project].update(pending_tasks=pending, blocked_tasks=blocked)
        if seats:
            run_ids = {run_id for _, run_id in seats}
            owners = dict((await session.execute(
                select(Run.id, Run.project).where(Run.id.in_(run_ids), Run.project.in_(names))
            )).all())
            for project, count in Counter(
                owners[run_id] for declared, run_id in seats
                if run_id in owners and (declared is None or declared == owners[run_id])
            ).items():
                projects[project]["working_seats"] = count
        rsi_project = settings.rsi_project
        if rsi_project in projects:
            campaign = (await session.execute(_campaign(rsi_project))).mappings().first()
            projects[rsi_project]["campaign"] = dict(campaign) if campaign is not None else None

    return {"instance_id": settings.instance_id, "projects": list(projects.values())}
