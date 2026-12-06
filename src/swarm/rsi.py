"""Sequential self-improvement campaigns for the agent-harness profile."""
from __future__ import annotations

import asyncio
import logging
import uuid

from sqlalchemy import select, update

from . import rsi_strategy as strategy, task_queue
from .config import settings
from .db import Session, lock_project
from .events import bus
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
    return {field: getattr(row, field) for field in (
        "id", "status", "goal", "iteration", "current_run", "last_published", "note"
    )}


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
        await lock_project(session, PROJECT)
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
        if milestones:
            await strategy.seed(session, key, goal[:4000], parent_id, base, milestones)
        await session.commit()
        _launch(key, goal[:4000], parent_id, base, suggest=not milestones)
    return await campaign(key)


async def resume(key: str) -> dict:
    async with _start, Session() as session:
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


async def _in_round(campaign_id: str, iteration: int, status: str) -> str | None:
    async with Session() as session:
        # Both Postgres and SQLite support SQLAlchemy's typed JSON accessors.
        return await session.scalar(select(Run.id).where(
            Run.project == PROJECT, Run.status == status,
            Run.cost["rsi_id"].as_string() == campaign_id,
            Run.cost["rsi_iteration"].as_integer() == iteration,
        ).order_by(Run.created_at.desc()).limit(1))


async def _gate_evidence(run_id: str, published: str | None) -> dict:
    candidate = await get_run(published) if published else None
    nodes = await list_nodes(published or run_id)
    full = next((n for n in reversed(nodes) if n["name"] == "verify:full"), None)
    return {
        "full_gate_passed": bool(candidate and candidate.cost.get("published_ref")
                                 and full and full["status"] == "done"
                                 and full["metrics"].get("passed") is True),
        "failed_gates": [n["name"] for n in nodes if n["status"] in {"failed", "block", "blocked"}][:12],
    }


async def _loop(
    key: str, goal: str, parent: str | None, base: str | None, *, suggest: bool = False,
) -> None:
    try:
        drafts = await strategy.propose(goal) if suggest else None
        async with Session() as session:
            await strategy.seed(session, key, goal, parent, base, drafts, source="strategist")
            await session.commit()
        while (await campaign(key) or {}).get("status") == "running":
            claim = await task_queue.claim_campaign(key)
            if not claim:
                if (await campaign(key) or {}).get("status") == "running":
                    await asyncio.sleep(1)
                    continue
                break
            run_id, chosen = claim
            iteration = (await campaign(key))["iteration"]
            await bus.publish(run_id, role="orchestrator", node="roadmap", kind="decision",
                              message=chosen["reason"], data={"milestone": chosen["key"], "role": "Lead"})
            await execute_run(run_id)
            while waiting := await _in_round(key, iteration, "waiting_approval"):
                await _update(key, current_run=waiting, note="Waiting for run approval")
                await asyncio.sleep(2)
            published = await _in_round(key, iteration, "merged")
            if published:
                await _update(key, last_published=published)
            proof = await _gate_evidence(run_id, published)
            await strategy.finish(key, chosen["key"], run_id, published, proof)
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
