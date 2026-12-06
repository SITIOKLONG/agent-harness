"""Bounded, opt-in lineage search across isolated Git worktrees."""
from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from .db import Session
from .events import bus
from .models import RsiCampaign, RsiWork
from .schemas import Manifest, RunInfo
from .store import create_run, get_run
from .tools.worktree import resolve_commit


async def starting_ref(manifest: Manifest, run: RunInfo) -> str | None:
    if manifest.worktree != "git":
        return None
    if run.cost.get("base_ref"):
        return run.cost["base_ref"]
    if run.parent_id:
        parent = await get_run(run.parent_id)
        if not parent or parent.project != run.project or parent.status != "merged":
            raise ValueError("Git parent must be a published run in the same project")
        if not parent.cost.get("published_ref"):
            raise ValueError("parent has no recorded publish commit")
        return await resolve_commit(manifest.repo or "", parent.cost["published_ref"])
    return await resolve_commit(manifest.repo or "")


async def backtrack(manifest: Manifest, run: RunInfo, final: dict) -> RunInfo | None:
    if manifest.worktree != "git" or final.get("status") != "pruned":
        return None
    if "queue_task_id" in run.cost:
        return None  # A failed queue task needs a human decision.
    count = run.cost.get("backtracks", 0)
    base = run.cost.get("base_ref")
    if not base or count >= manifest.backtrack_limit:
        return None
    campaign_id = run.cost.get("rsi_id")
    if campaign_id:
        async with Session() as session:
            campaign = await session.get(RsiCampaign, campaign_id)
            if not campaign or campaign.status != "running":
                return None
            work_key = run.cost.get("rsi_work")
            item = await session.get(RsiWork, (campaign_id, work_key)) if work_key else None
            if item and not item.blocker:
                blocker = await session.scalar(select(RsiWork.key).where(
                    RsiWork.campaign_id == campaign_id, RsiWork.blocker.is_(True),
                    RsiWork.status != "accepted",
                ).limit(1))
                if blocker:
                    return None
    # The failed branch never becomes a base. Retry as its sibling, at the same
    # approved ancestor commit (or as another root at the original baseline).
    run_id = uuid.uuid5(uuid.NAMESPACE_URL, f"swarm:backtrack:{run.id}").hex[:12]
    stage = final.get("failure_stage", "verification")
    try:
        child = await create_run(
            run.project, run.goal, run.parent_id, run_id=run_id,
            metadata={
                **{k: run.cost[k] for k in ("rsi_id", "rsi_iteration", "rsi_work", "evolution_scope", "lead_policy", "lead_experiment") if k in run.cost},
                "base_ref": base, "backtracks": count + 1, "backtracked_from": run.id,
                "search_feedback": (
                    f"Previous branch was pruned at {stage}. "
                    f"{str(final.get('error') or 'No accepted improvement')[:700]}. Try a different approach."
                ),
            },
        )
    except IntegrityError:
        return None
    await bus.publish(
        run.id, role="orchestrator", kind="backtrack",
        message=f"Scheduled alternative {child.id} from the same approved base",
        data={"child_id": child.id, "parent_id": child.parent_id, "base_ref": base},
    )
    return child
