"""Sequential self-improvement campaigns for the agent-harness profile."""
from __future__ import annotations

import asyncio
import logging
import uuid

from sqlalchemy import select, update

from .config import settings
from .db import Session
from .graph import execute_run
from .models import RsiCampaign, Run
from .profiles import load_manifest
from .store import create_run, get_run
from .tools.worktree import resolve_commit

PROJECT = "agent-harness"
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
            status="paused", note="API restarted. Start a new campaign from the last published run."
        ))
        await session.commit()


async def start(goal: str, parent_id: str | None = None) -> dict:
    manifest = load_manifest(PROJECT)
    if not manifest.enabled or manifest.worktree != "git":
        raise ValueError("agent-harness Git profile is not enabled")
    if parent_id:
        parent = await get_run(parent_id)
        if not parent or parent.project != PROJECT or parent.status != "merged" or not parent.cost.get("published_ref"):
            raise ValueError("Select a published agent-harness run")
    base = await resolve_commit(manifest.repo or "", settings.rsi_base_ref) if not parent_id else None
    async with _start:
        if (await campaign() or {}).get("status") in ACTIVE:
            raise ValueError("An RSI campaign is already active")
        key = uuid.uuid4().hex[:12]
        async with Session() as session:
            session.add(RsiCampaign(id=key, goal=goal[:4000], last_published=parent_id))
            await session.commit()
        task = asyncio.create_task(_loop(key, goal[:4000], parent_id, base))
        _tasks.add(task)
        task.add_done_callback(_tasks.discard)
    return await campaign(key)


async def _in_round(campaign_id: str, iteration: int, status: str) -> str | None:
    async with Session() as session:
        # Both Postgres and SQLite support SQLAlchemy's typed JSON accessors.
        return await session.scalar(select(Run.id).where(
            Run.project == PROJECT, Run.status == status,
            Run.cost["rsi_id"].as_string() == campaign_id,
            Run.cost["rsi_iteration"].as_integer() == iteration,
        ).order_by(Run.created_at.desc()).limit(1))


async def _loop(key: str, goal: str, parent: str | None, base: str | None) -> None:
    try:
        iteration = 0
        while (await campaign(key) or {}).get("status") == "running":
            iteration += 1
            focus = ("dashboard usability and live visibility", "run correctness and reproducibility",
                     "agent coordination and operational reliability")[(iteration - 1) % 3]
            task = f"{goal}\n\nRSI round {iteration}. Propose one measurable, small improvement focused on {focus}."
            metadata = {"rsi_id": key, "rsi_iteration": iteration}
            if not parent and base:
                metadata["base_ref"] = base
            run = await create_run(PROJECT, task, parent, metadata=metadata)
            await _update(key, iteration=iteration, current_run=run.id, note=f"Round {iteration} is active")
            await execute_run(run.id)
            while waiting := await _in_round(key, iteration, "waiting_approval"):
                if (await campaign(key) or {}).get("status") != "running":
                    break
                await _update(key, current_run=waiting, note="Waiting for your approval")
                await asyncio.sleep(2)
            published = await _in_round(key, iteration, "merged")
            if published:
                parent = published
                await _update(key, last_published=published)
            if (await campaign(key) or {}).get("status") != "running":
                break
            if not published:
                await _update(key, status="paused", note="No candidate published after the retry budget")
                return
            for _ in range(max(0, settings.rsi_interval_s)):
                if (await campaign(key) or {}).get("status") != "running":
                    break
                await asyncio.sleep(1)
        await _update(key, status="stopped", note="Stopped. Published branches are unchanged.")
    except Exception:
        log.exception("RSI campaign %s failed", key)
        await _update(key, status="paused", note="Campaign stopped on an execution error. See service logs.")
