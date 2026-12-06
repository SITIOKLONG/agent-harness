"""Sequential self-improvement campaigns for the agent-harness profile."""
from __future__ import annotations

import asyncio
import logging
import uuid

from sqlalchemy import select, update

from . import evolution, rsi_acceptance
from . import rsi_strategy as strategy, task_queue
from .agents import pool
from .deployment_control import admit
from .config import settings
from .db import Session, lock_project
from .events import bus
from .messages import handoff
from .graph import execute_run
from .models import RsiCampaign, RsiRoadmap, RsiWork, Run
from .profiles import ProfileError, load_manifest
from .store import get_run, list_nodes
from .tools.worktree import resolve_commit

PROJECT = strategy.PROJECT
ACTIVE = {"running", "stopping"}
_tasks: set[asyncio.Task] = set()
_start = asyncio.Lock()
log = logging.getLogger(__name__)


def _view(row: RsiCampaign | None) -> dict | None:
    if not row:
        return None
    return {"auto_evidence": settings.rsi_auto_evidence, **{field: getattr(row, field) for field in (
        "id", "status", "goal", "iteration", "current_run", "last_published", "note"
    )}}


async def campaign(campaign_id: str | None = None) -> dict | None:
    async with Session() as session:
        row = await session.get(RsiCampaign, campaign_id) if campaign_id else await session.scalar(
            select(RsiCampaign).order_by(RsiCampaign.created_at.desc()).limit(1)
        )
        return _view(row)


async def _update(campaign_id: str, **fields) -> None:
    async with Session() as session:
        await session.execute(update(RsiCampaign).where(RsiCampaign.id == campaign_id).values(**fields))
        await session.commit()


async def stop(campaign_id: str) -> dict | None:
    async with Session() as session:
        await session.execute(update(RsiCampaign).where(
            RsiCampaign.id == campaign_id, RsiCampaign.status == "running"
        ).values(status="stopping", note="Finishing the active round"))
        await session.commit()
    return await campaign(campaign_id)


async def recover_campaigns() -> None:
    async with Session() as session:
        await session.execute(update(RsiCampaign).where(RsiCampaign.status.in_(ACTIVE)).values(
            status="paused", note="API restarted. Review any interrupted milestone before resuming."
        ))
        await session.execute(update(RsiWork).where(RsiWork.status == "running").values(status="blocked"))
        await session.commit()


def _launch(
    key: str, goal: str, parent: str | None = None, base: str | None = None, *, suggest: bool = False,
) -> None:
    task = asyncio.create_task(_loop(key, goal, parent, base, suggest=suggest))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


async def _has_active(session) -> bool:
    return bool(await session.scalar(select(RsiCampaign.id).where(RsiCampaign.status.in_(ACTIVE)).limit(1)))


async def start(
    goal: str, parent_id: str | None = None, milestones: list[strategy.WorkDraft] | None = None,
    *, followup_revision: str | None = None,
) -> dict:
    manifest = load_manifest(PROJECT)
    if not manifest.enabled or manifest.worktree != "git":
        raise ValueError("agent-harness Git profile is not enabled")
    if parent_id:
        parent = await get_run(parent_id)
        if not parent or parent.project != PROJECT or parent.status != "merged" or not parent.cost.get("published_ref"):
            raise ValueError("Select a published agent-harness run")
    base = await resolve_commit(manifest.repo or "", settings.rsi_base_ref) if not parent_id else None
    async with _start, Session() as session:
        await admit(session)
        await lock_project(session, PROJECT)
        if followup_revision:
            from .release_followup import ReleaseFollowup
            if not parent_id or parent.cost.get("published_ref") != followup_revision:
                raise ValueError("Release follow-up requires its exact published parent")
            existing = await session.get(ReleaseFollowup, parent_id)
            if existing:
                return _view(await session.get(RsiCampaign, existing.campaign_id))
        if parent_id and parent.cost.get("rsi_id") and not await session.scalar(
            select(RsiWork.key).where(RsiWork.run_id == parent_id, RsiWork.status == "accepted")
        ):
            raise ValueError("Select an accepted campaign revision as the base")
        if await _has_active(session):
            raise ValueError("An RSI campaign is already active")
        key = uuid.uuid4().hex[:12]
        session.add(RsiCampaign(id=key, goal=goal[:4000], last_published=parent_id,
                                note="Planning a roadmap from the campaign objective" if not milestones else ""))
        await session.flush()
        if followup_revision:
            session.add(ReleaseFollowup(run_id=parent_id, revision=followup_revision, campaign_id=key))
        if milestones:
            await strategy.seed(session, key, goal[:4000], parent_id, base, milestones)
        await session.commit()
        _launch(key, goal[:4000], parent_id, base, suggest=not milestones)
    return await campaign(key)


async def resume(key: str) -> dict:
    async with _start, Session() as session:
        await admit(session)
        await lock_project(session, PROJECT)
        latest = await session.scalar(
            select(RsiCampaign).order_by(RsiCampaign.created_at.desc()).limit(1).with_for_update()
        )
        if not latest or latest.id != key:
            raise strategy.Conflict("Only the latest campaign can resume")
        if latest.status != "paused" or await _has_active(session):
            raise strategy.Conflict("Only a paused campaign can resume")
        if not await session.get(RsiRoadmap, key):
            raise strategy.Conflict("This legacy campaign has no roadmap. Start a new one.")
        latest.status = "running"
        latest.note = "Rechecking the roadmap"
        await session.commit()
        _launch(key, latest.goal)
    return await campaign(key)


async def _in_round(campaign_id: str, iteration: int, *statuses: str) -> Run | None:
    async with Session() as session:
        # Both Postgres and SQLite support SQLAlchemy's typed JSON accessors.
        query = select(Run).where(
            Run.project == PROJECT, Run.cost["rsi_id"].as_string() == campaign_id,
            Run.cost["rsi_iteration"].as_integer() == iteration,
        )
        if statuses:
            query = query.where(Run.status.in_(statuses))
        return await session.scalar(query.order_by(Run.created_at.desc(), Run.id.desc()).limit(1))


async def _gate_evidence(run_id: str, published: str | None) -> dict:
    candidate = await get_run(published) if published else None
    nodes = await list_nodes(published or run_id)
    full = next((n for n in reversed(nodes) if n["name"] == "verify:full"), None)
    return {
        "full_gate_passed": bool(candidate and candidate.cost.get("published_ref")
                                 and full and full["status"] == "done"
                                 and full["metrics"].get("passed") is True),
        "verified_checks": (full["metrics"].get("verified_checks") or []) if full else [],
        "failed_gates": [n["name"] for n in nodes if n["status"] in {"failed", "block", "blocked"}][:12],
    }


async def _loop(
    key: str, goal: str, parent: str | None, base: str | None, *, suggest: bool = False,
) -> None:
    try:
        drafts = None
        if suggest:
            lead = await pool.acquire("lead", key, "lead:plan", model=f"deepseek:{settings.lead_model}", project=PROJECT)
            try:
                drafts = await strategy.propose(goal)
            finally:
                await pool.release(lead)
        async with Session() as session:
            await strategy.seed(session, key, goal, parent, base, drafts, source="strategist")
            await session.commit()
        while (await campaign(key) or {}).get("status") == "running":
            review_work = await strategy.awaiting_review(key) if settings.rsi_auto_evidence else None
            if review_work:
                await _update(key, note="Independently checking the candidate against milestone evidence.")
                candidate_id = review_work["run_id"]
                lead = await pool.acquire("lead", candidate_id, "lead:acceptance")
                try:
                    assessment = await rsi_acceptance.evaluate(review_work, candidate_id)
                    await strategy.resolve_evidence(key, review_work["key"], candidate_id, assessment)
                finally:
                    await pool.release(lead)
                if assessment.verdict == "unavailable" and (await campaign(key))["status"] == "running":
                    await asyncio.sleep(min(30, max(0, settings.rsi_interval_s)))
                continue
            claim = await task_queue.claim_campaign(key)
            if not claim:
                if (await campaign(key) or {}).get("status") == "running":
                    await asyncio.sleep(1)
                    continue
                break
            run_id, chosen = claim
            iteration = (await campaign(key))["iteration"]
            policy = chosen.get("policy")
            lead = await pool.acquire("lead", run_id, "lead:dispatch")
            try:
                if policy:
                    policy = await evolution.prepare_lead_experiment(PROJECT, run_id, chosen)
                await bus.publish(run_id, role="lead", node="roadmap", kind="decision",
                                  message=chosen["reason"], data={"milestone": chosen["key"], "policy": policy})
                await handoff(run_id, "lead:dispatch", "strategize", "milestone",
                              chosen["title"], from_slot=lead.name)
            finally:
                await pool.release(lead)
            await execute_run(run_id)
            # An external approval first claims the checkpoint (running), then publishes.
            # Both states belong to this round, including approvals for a backtracked child.
            while active := await _in_round(key, iteration, "waiting_approval", "running", "queued"):
                if active.status == "waiting_approval" and (await campaign(key) or {}).get("status") != "running":
                    break
                note = "Waiting for run approval" if active.status == "waiting_approval" else "Finishing the active run"
                await _update(key, current_run=active.id, note=note)
                await asyncio.sleep(2)
            merged = await _in_round(key, iteration, "merged")
            published = merged.id if merged else None
            if published:
                await _update(key, last_published=published)
            last = merged or await _in_round(key, iteration)
            evidence_run = last.id if last else run_id
            proof = await _gate_evidence(evidence_run, published)
            if last:
                proof["terminal_status"] = last.status
            outcome = await strategy.finish(key, chosen["key"], evidence_run, published, proof)
            if not published and policy and policy["status"] == "trial" and outcome != "pending":
                await evolution.close_failed_trial(PROJECT, policy["id"], evidence_run, proof["failed_gates"])
        if (await campaign(key) or {}).get("status") == "stopping":
            await _update(key, status="stopped", note="Stopped. Published branches are unchanged.")
    except Exception:
        log.exception("RSI campaign %s failed", key)
        async with Session() as session:
            await session.execute(update(RsiWork).where(RsiWork.campaign_id == key, RsiWork.status == "running")
                                  .values(status="blocked"))
            await session.commit()
        await _update(key, status="paused", note="Campaign stopped on an execution error. See service logs.")
    finally:
        try:
            await task_queue.advance(load_manifest(PROJECT))
        except ProfileError:
            pass
        except Exception:
            log.exception("Could not resume the project queue after campaign %s", key)
