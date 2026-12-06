"""Durable project task ownership. Reading the queue never drives dispatch."""
from __future__ import annotations

import asyncio
import logging
import uuid

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from .config import settings
from .db import Session
from .graph import approve_run, execute_run
from .models import ProjectQueue, QueueTask, Run, SelfReviewFinding
from .profiles import ProfileError, load_manifest
from .schemas import Manifest
from .store import update_run

ACTIVE = {"queued", "running", "waiting_approval"}
_workers: set[asyncio.Task] = set()
log = logging.getLogger(__name__)


def _status(task: QueueTask, run: Run | None, manifest: Manifest) -> str:
    if task.skipped:
        return "skipped"
    if not task.run_id:
        return "pending"
    if run and run.status in ACTIVE:
        return "running"
    if run and run.status == "merged" and (
        manifest.worktree != "git" or (run.cost or {}).get("published_ref")
    ):
        return "completed"
    return "blocked"


async def _rows(session, project: str):
    return (await session.execute(
        select(QueueTask, Run).outerjoin(Run, QueueTask.run_id == Run.id)
        .where(QueueTask.project == project)
        .order_by(QueueTask.priority.desc(), QueueTask.id)
    )).all()


async def snapshot(manifest: Manifest) -> list[dict]:
    async with Session() as session:
        held = await _held(session, manifest.name)
        return [
            dict(id=task.id, goal=task.goal, priority=task.priority,
                 status=_status(task, run, manifest), run_id=task.run_id,
                 **({"triage_required": True} if task.id in held and not task.skipped else {}))
            for task, run in await _rows(session, manifest.name)
        ]


async def _held(session, project: str) -> set[int]:
    return set(await session.scalars(select(SelfReviewFinding.task_id).where(
        SelfReviewFinding.project == project, SelfReviewFinding.released.is_(False),
    )))


async def advance(
    manifest: Manifest, *, add: tuple[str, int] | None = None, skip: int | None = None,
    triage: tuple[int, bool] | None = None,
) -> int | None:
    """Serialize queue edits and atomically commit a new run with its task claim."""
    project = manifest.name
    run_id = task_id = None
    async with Session.begin() as session:
        insert = sqlite_insert if session.bind.dialect.name == "sqlite" else pg_insert
        # Write first for SQLite's writer lock. In Postgres the upsert holds a
        # row lock for this project until the claim (or queue edit) commits.
        await session.execute(insert(ProjectQueue).values(project=project).on_conflict_do_update(
            index_elements=[ProjectQueue.project], set_={"project": project},
        ))
        if add is not None:
            task = QueueTask(project=project, goal=add[0], priority=add[1])
            session.add(task)
            await session.flush()
            task_id = task.id
        rows = await _rows(session, project)
        if skip is not None:
            match = next(((task, run) for task, run in rows if task.id == skip), None)
            if match is None or _status(*match, manifest) != "blocked":
                raise ValueError("Only a blocked task in this project can be skipped")
            match[0].skipped = True
        if triage is not None:
            task_id, release = triage
            finding = await session.scalar(select(SelfReviewFinding).where(
                SelfReviewFinding.project == project, SelfReviewFinding.task_id == task_id,
                SelfReviewFinding.released.is_(False),
            ))
            task = next((task for task, _ in rows if task.id == task_id), None)
            if finding is None or task is None or _status(task, None, manifest) != "pending":
                raise ValueError("This finding is not awaiting triage")
            if not release:
                task.skipped = True
                return task_id
            finding.released = True
        if not manifest.enabled or any(
            _status(task, run, manifest) in {"running", "blocked"} for task, run in rows
        ):
            return task_id
        held = await _held(session, project)
        pending = next((task for task, run in rows
                        if task.id not in held and _status(task, run, manifest) == "pending"), None)
        if pending is not None:
            parent = None
            if manifest.worktree == "git":
                parent = await session.scalar(select(Run.id).where(
                    Run.project == project, Run.status == "merged",
                    Run.cost["published_ref"].as_string() != "",
                ).order_by(Run.updated_at.desc(), Run.id.desc()).limit(1))
            run_id = uuid.uuid4().hex[:12]
            session.add(Run(id=run_id, project=project, goal=pending.goal, parent_id=parent,
                            cost={"queue_task_id": pending.id}))
            await session.flush()
            pending.run_id = run_id
    if run_id:
        worker = asyncio.create_task(_run(manifest, run_id))
        _workers.add(worker)
        worker.add_done_callback(_workers.discard)
    return task_id


async def _run(manifest: Manifest, run_id: str) -> None:
    try:
        await execute_run(run_id)
    except Exception:
        log.exception("Queue run %s failed", run_id)
        await update_run(run_id, status="failed")
    try:
        await advance(manifest)
    except Exception:
        log.exception("Could not advance queue for %s", manifest.name)


async def approve(manifest: Manifest, run_id: str, approved: bool) -> str:
    # Claim the approval before resuming the graph so a stale/double request
    # cannot rerun publication after the next queue task has been dispatched.
    async with Session.begin() as session:
        claimed = await session.execute(update(Run).where(
            Run.id == run_id, Run.status == "waiting_approval",
        ).values(status="running"))
        if not claimed.rowcount:
            raise ValueError("The queue run is not waiting for approval")
    try:
        status = await approve_run(run_id, approved)
    except Exception:
        await update_run(run_id, status="failed")
        raise
    if status == "merged":
        await advance(manifest)
    return status


async def recover() -> None:
    async with Session.begin() as session:
        if settings.checkpointer == "memory":
            # An approval cannot resume without the previous process's checkpoint.
            await session.execute(update(Run).where(
                Run.status == "waiting_approval", Run.id.in_(select(QueueTask.run_id)),
            ).values(status="interrupted"))
        projects = (await session.scalars(select(QueueTask.project).distinct())).all()
    for project in projects:
        try:
            await advance(load_manifest(project))
        except ProfileError:
            log.warning("Cannot resume queue for missing profile %s", project)


async def shutdown() -> None:
    workers = tuple(_workers)
    for worker in workers:
        worker.cancel()
    await asyncio.gather(*workers, return_exceptions=True)
