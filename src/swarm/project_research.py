"""Run a project's operator-locked research protocol through the normal run dispatcher."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from sqlalchemy import update

from . import research_round as research
from .agents import pool
from .config import settings
from .db import Session
from .events import bus
from .messages import handoff
from .models import Run
from .profiles import profiles_dir
from .store import add_node, finish_node, get_run, update_run
from .tools import guard


def protocol_path(project):
    return profiles_dir() / project / "research-round.json"


def output_path(run_id):
    return Path(settings.runs_dir).resolve() / run_id / "research"


async def execute(manifest, run):
    meta = {**run.cost, "workflow": "paired-research"}
    async with Session.begin() as session:
        claim = await session.execute(
            update(Run)
            .where(
                Run.id == run.id,
                Run.status == "queued",
            )
            .values(status="running", cost=meta)
        )
    if not claim.rowcount:
        return (await get_run(run.id)).status
    completed_calls = {}

    async def observe(role, message):
        await bus.publish(
            run.id,
            role={"Worker": "builder", "Verifier": "verifier", "Visualization": "writer"}.get(
                role, role.lower()
            ),
            node="research",
            kind="status",
            message=message
            if isinstance(message, str)
            else json.dumps(message, ensure_ascii=False),
        )

    async def invoke(actor, schema, prompt, data):
        role, parent, node, model = {
            research.Advice: ("strategist", None, "strategist:diagnosis", "codex:gpt-6.2-astra"),
            research.Matrix: (
                "lead",
                research.Review if research.Review in completed_calls else research.Advice,
                "lead:matrix",
                f"deepseek:{settings.lead_model}",
            ),
            research.Review: (
                "red_team",
                research.Matrix,
                "red_team:preflight",
                "codex:gpt-6.2-astra",
            ),
            research.Edit: (
                "builder",
                research.Matrix,
                "builder:implementation",
                "codex:gpt-6.2-sol",
            ),
            research.Decision: ("lead", None, "lead:decision", f"deepseek:{settings.lead_model}"),
        }[schema]
        slot = await pool.acquire(role, run.id, node, model=model, project=run.project)
        outcome = "failed"
        node_id = None
        try:
            node_id = await add_node(run.id, node, role)
            if parent:
                sender, previous, agent_id, summary = completed_calls[parent]
                await handoff(
                    run.id,
                    sender,
                    node,
                    "research_assignment",
                    summary,
                    from_slot=previous,
                    to_slot=slot.name,
                    from_agent_id=agent_id,
                    to_agent_id=slot.agent_id,
                )
            if schema is research.Decision:
                await handoff(
                    run.id,
                    "verify:milestones",
                    node,
                    "verified_results",
                    json.dumps(data["final_measurements"]),
                    to_slot=slot.name,
                    to_agent_id=slot.agent_id,
                )
            result = await research.model(actor, schema, prompt, data)
            text = result.model_dump_json()
            await finish_node(node_id, "done", detail=text)
            completed_calls[schema] = (node, slot.name, slot.agent_id, text)
            outcome = "done"
            return result
        except BaseException as exc:
            if node_id:
                await finish_node(node_id, "failed", detail=str(exc)[:1000])
            raise
        finally:
            await pool.release(slot, outcome)

    try:
        if not manifest.enabled or not manifest.repo:
            raise ValueError("Operator research requires an enabled external project")
        prior = None
        if run.parent_id:
            parent = await get_run(run.parent_id)
            if (
                not parent
                or parent.project != run.project
                or parent.status != "completed"
                or parent.cost.get("workflow") != "paired-research"
            ):
                raise ValueError(
                    "Continuation requires a completed research round from this project"
                )
            prior = output_path(parent.id) / "round.json"
        spec, history = research.load_round(
            protocol_path(run.project), prior, project_repo=Path(manifest.repo)
        )
        guard.check(
            {},
            dict.fromkeys(spec.factors.values(), "changed"),
            allow=manifest.allow,
            deny=manifest.deny,
            protected=manifest.protected,
        )
        spec.goal = run.goal.strip() or spec.goal
        meta["base_ref"] = spec.revision
        await update_run(run.id, goal=spec.goal, cost=meta)
        await bus.publish(
            run.id, role="orchestrator", kind="status", message="Research round started"
        )
        result = await research.execute(
            spec, output_path(run.id), previous=history, invoke=invoke, observe=observe
        )
        meta["research_revision"] = result["handoff"]["revision"]
        status = "completed"
    except asyncio.CancelledError:
        await update_run(run.id, status="interrupted", cost=meta)
        raise
    except Exception as exc:
        status = "blocked"
        meta["error"] = research.failure_text(exc)[:1200]
    await update_run(run.id, status=status, cost=meta)
    await bus.publish(
        run.id,
        role="orchestrator",
        kind="status",
        message=meta.get("error") or "Research round completed",
    )
    return status
