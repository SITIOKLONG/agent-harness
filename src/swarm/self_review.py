"""Durable scheduling for the harness's observational red-team lens."""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from time import time

from sqlalchemy import func, literal, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from .config import settings
from .db import Session
from .desk import LEASE_SECONDS
from .models import ProjectQueue, QueueTask, Run, SelfReviewFinding, SelfReviewRun, SelfReviewSchedule
from .self_review_checks import Finding, inspect

PROJECT = "agent-harness"
PUBLISH_MARKER = "self_review_revision"
MODEL_CALL_BUDGET = 0
log = logging.getLogger(__name__)
_ref = Run.cost["published_ref"].as_string()
_marker = Run.cost[PUBLISH_MARKER].as_string()
_pending = (select(Run.id, _ref).where(
    Run.project == PROJECT, _ref != "", _marker == _ref,
    ~select(SelfReviewRun.key).where(
        SelfReviewRun.project == PROJECT, SelfReviewRun.key == literal("publish:") + _ref,
        SelfReviewRun.outcome != "interrupted",
    ).exists(),
).order_by(Run.updated_at, Run.id).limit(1))
_wake: asyncio.Event | None = None


def _signal() -> None:
    """Wake the same dispatcher that handles ticks. Run.cost is the durable outbox."""
    if _wake is not None:
        _wake.set()


async def record_publication(run_id: str, record: dict) -> None:
    """Persist the publication and its review evidence atomically on the run."""
    revision = record["commit"]
    async with Session.begin() as session:
        await session.execute(update(Run).where(Run.id == run_id).values(updated_at=Run.updated_at))
        row = await session.get(Run, run_id)
        if row is None:
            return
        cost = row.cost
        # Each graph run has one publication. A replay cannot replace it.
        if cost.get("published_ref"):
            return
        row.cost = {**cost, "published_ref": revision}
        if (row.project == PROJECT and record.get("changed")
                and revision != cost.get("base_ref")):
            row.cost[PUBLISH_MARKER] = revision
            row.cost["review_evidence"] = {
                key: record.get(key) for key in ("changed", "full", "red")
            }
    _signal()


@dataclass(frozen=True)
class Claim:
    key: str
    generation: int
    source_run_id: str | None
    approved_revision: str | None


async def _lock(session, now: float) -> SelfReviewSchedule:
    insert = sqlite_insert if session.bind.dialect.name == "sqlite" else pg_insert
    await session.execute(insert(SelfReviewSchedule).values(
        project=PROJECT, next_due=now + settings.self_review_interval_s,
    ).on_conflict_do_update(index_elements=["project"], set_={"project": PROJECT}))
    return await session.get(SelfReviewSchedule, PROJECT)


async def _claim() -> Claim | None:
    async with Session.begin() as session:
        schedule = await _lock(session, time())
        now = time()
        if schedule.active_key:
            if schedule.lease_until > now:
                return None
            expired = await session.get(SelfReviewRun, (PROJECT, schedule.active_key))
            expired.outcome, expired.finished_at = "interrupted", now
            schedule.active_key = schedule.lease_until = None
        if schedule.paused:
            return None

        # A publish also runs the project checks. If both triggers are ready
        # this single claim consumes the tick. An idle-only claim has no SHA.
        pending = (await session.execute(_pending)).first()
        due = schedule.next_due <= now
        if pending:
            run_id, revision = pending
            trigger, key = "publish", f"publish:{revision}"
        elif due:
            run_id = revision = None
            trigger, key = "interval", f"interval:{schedule.next_due:.6f}"
        else:
            return None
        if due:
            schedule.next_due = now + settings.self_review_interval_s
        review = await session.get(SelfReviewRun, (PROJECT, key))
        if review is None:
            review = SelfReviewRun(project=PROJECT, key=key, trigger=trigger, generation=1)
            session.add(review)
        else:
            review.generation += 1
        review.source_run_id, review.approved_revision = run_id, revision
        review.started_at, review.finished_at, review.outcome = now, None, "running"
        schedule.active_key, schedule.lease_until = key, now + LEASE_SECONDS
        return Claim(key, review.generation, run_id, revision)


async def _finish(review: Claim, outcome: str, findings: list[Finding]) -> None:
    async with Session.begin() as session:
        schedule = await _lock(session, time())
        now = time()
        if schedule.active_key != review.key or schedule.lease_until <= now:
            return
        row = await session.get(SelfReviewRun, (PROJECT, review.key))
        if row.generation != review.generation:
            return
        if review.source_run_id:
            # Use the same run lock as publication before validating the evidence
            # binding. The queue lock below is acquired only if we emit findings.
            await session.execute(update(Run).where(Run.id == review.source_run_id)
                                  .values(updated_at=Run.updated_at))
            source = await session.get(Run, review.source_run_id)
            if (source is None or source.project != PROJECT
                    or source.cost.get(PUBLISH_MARKER) != review.approved_revision
                    or source.cost.get("published_ref") != review.approved_revision):
                outcome, findings = "superseded", []
        row.outcome, row.finished_at = outcome, now
        row.findings_seen = len(findings)
        schedule.active_key = schedule.lease_until = None
        if not findings:
            return

        # Same project lock as normal queue edits. Append at the current tail,
        # and hold each new task for human triage rather than starting a builder.
        insert = sqlite_insert if session.bind.dialect.name == "sqlite" else pg_insert
        await session.execute(insert(ProjectQueue).values(project=PROJECT).on_conflict_do_update(
            index_elements=["project"], set_={"project": PROJECT},
        ))
        priority = await session.scalar(select(func.min(QueueTask.priority)).where(
            QueueTask.project == PROJECT,
        ))
        for finding in findings:
            if await session.get(SelfReviewFinding, (PROJECT, finding.key)):
                continue
            task = QueueTask(project=PROJECT, priority=priority if priority is not None else 0,
                             goal=f"Self-review [{finding.severity}] {finding.evidence} "
                                  f"Follow-up: {finding.follow_up}")
            session.add(task)
            await session.flush()
            session.add(SelfReviewFinding(project=PROJECT, key=finding.key, review_key=review.key,
                                          severity=finding.severity, evidence=finding.evidence,
                                          follow_up=finding.follow_up, task_id=task.id))
            row.findings_added += 1


async def dispatch() -> bool:
    """Claim and run at most one request, regardless of which signal woke us."""
    review = await _claim()
    if review is None:
        return False
    try:
        async with asyncio.timeout(settings.self_review_timeout_s):
            findings = await inspect(PROJECT, review.source_run_id, review.approved_revision)
    except TimeoutError:
        await _finish(review, "timed_out", [])
    except asyncio.CancelledError:
        await _finish(review, "interrupted", [])
        raise
    except Exception:
        log.exception("Self-review %s failed", review.key)
        await _finish(review, "failed", [])
    else:
        await _finish(review, "completed", findings)
    return True


async def tick() -> None:
    global _wake
    wake = _wake = asyncio.Event()
    try:
        while True:
            wake.clear()
            try:
                if await dispatch():
                    continue
            except Exception:
                log.exception("Self-review dispatch failed")
            try:
                await asyncio.wait_for(wake.wait(), min(5, settings.self_review_interval_s))
            except TimeoutError:
                pass
    finally:
        _wake = None


def _date(value: float | None) -> str | None:
    return datetime.fromtimestamp(value, UTC).isoformat() if value is not None else None


def _info(review: SelfReviewRun | None) -> dict | None:
    if review is None:
        return None
    return dict(trigger=review.trigger, approved_revision=review.approved_revision,
                started_at=_date(review.started_at), finished_at=_date(review.finished_at),
                outcome=review.outcome, findings_seen=review.findings_seen,
                findings_added=review.findings_added)


async def status() -> dict:
    async with Session() as session:
        schedule = await session.get(SelfReviewSchedule, PROJECT)
        last = await session.scalar(select(SelfReviewRun).where(
            SelfReviewRun.project == PROJECT, SelfReviewRun.finished_at.is_not(None),
        ).order_by(SelfReviewRun.finished_at.desc(), SelfReviewRun.key).limit(1))
        active = (await session.get(SelfReviewRun, (PROJECT, schedule.active_key))
                  if schedule and schedule.active_key else None)
        pending_publish = await session.scalar(_pending) is not None or bool(
            active and active.trigger == "publish" and schedule.lease_until <= time()
        )
    paused = bool(schedule and schedule.paused)
    now = time()
    interval_due = schedule.next_due if schedule else None
    next_due = (min(interval_due or now, now) if pending_publish else interval_due)
    return dict(paused=paused, last=_info(last), active=_info(active),
                next_due=_date(None if paused else next_due), publish_pending=pending_publish,
                interval_s=settings.self_review_interval_s, timeout_s=settings.self_review_timeout_s,
                model_call_budget=MODEL_CALL_BUDGET)


async def set_paused(paused: bool) -> dict:
    async with Session.begin() as session:
        schedule = await _lock(session, time())
        schedule.paused = paused
    _signal()
    return await status()
