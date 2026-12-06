"""Read-only checks over installation-local, run-scoped evidence."""
from dataclasses import dataclass
from time import time

from sqlalchemy import or_, select
from sqlalchemy.orm import aliased

from .db import Session
from .desk import LEASE_SECONDS, LIVE
from .models import AgentRow, DeskItem, DeskRun, EventRow, QueueTask, Run


@dataclass(frozen=True)
class Finding:
    key: str
    severity: str
    evidence: str
    follow_up: str


async def inspect(project: str, run_id: str | None, revision: str | None) -> list[Finding]:
    findings: list[Finding] = []

    def add(key, evidence, follow_up):
        findings.append(Finding(key, "high", evidence, follow_up))

    async with Session() as session:
        source = await session.get(Run, run_id) if run_id else None
        if source and source.project == project and source.cost.get("published_ref") == revision:
            recorded = source.cost.get("review_evidence", {})
            gate = await session.scalar(select(EventRow).where(
                EventRow.run_id == run_id, EventRow.node == "verify:full",
                EventRow.kind == "metric", EventRow.role == "verifier",
            ).order_by(EventRow.id.desc()).limit(1))
            desk = await session.get(DeskRun, run_id)
            if (not gate or gate.data.get("passed") is not True
                    or gate.data.get("run_id") not in (None, "", run_id)
                    or ((desk or gate.data.get("commit")) and gate.data.get("commit") != revision)
                    or (recorded.get("full") or {}).get("passed") is not True
                    or (recorded.get("red") or {}).get("decision") != "approve"):
                add(f"publish-gate:{revision}",
                    f"Run {run_id} published {revision} without matching full-gate and review evidence"
                    f" (full metric event {gate.id if gate else 'missing'}).",
                    "Compare the recorded gate and red-team outcome with the published candidate.")

        queue_claim = (await session.execute(
            select(QueueTask.id, QueueTask.run_id).join(Run, Run.id == QueueTask.run_id)
            .where(QueueTask.project == project, or_(Run.project != project,
                Run.cost["queue_task_id"].as_integer().is_distinct_from(QueueTask.id)))
            .order_by(QueueTask.id).limit(1)
        )).first()
        if queue_claim:
            add(f"queue-claim:{queue_claim.id}:{queue_claim.run_id}",
                f"Queue task {queue_claim.id} disagrees with run {queue_claim.run_id} ownership.",
                "Reconcile the task claim and run metadata.")

        for side in ("from", "to"):
            agent_id = EventRow.data[f"{side}_agent_id"].as_string()
            slot = EventRow.data[f"{side}_slot"].as_string()
            handoff = (await session.execute(
                select(EventRow.id, EventRow.run_id, agent_id)
                .join(Run, Run.id == EventRow.run_id)
                .outerjoin(AgentRow, AgentRow.id == agent_id)
                .where(Run.project == project, EventRow.kind == "handoff",
                       agent_id.is_not(None), or_(AgentRow.id.is_(None),
                       AgentRow.run_id != EventRow.run_id,
                       slot.is_not(None) & (AgentRow.name != slot)))
                .order_by(EventRow.id).limit(1)
            )).first()
            if handoff:
                event, owner, agent = handoff
                add(f"handoff:{side}:{event}", f"Handoff {event} in {owner} misattributes agent {agent}.",
                    "Check that the handoff used the run-scoped session assignment.")

        parent = aliased(Run)
        lineage = (await session.execute(select(Run.id, Run.parent_id)
            .outerjoin(parent, parent.id == Run.parent_id)
            .where(Run.project == project, Run.parent_id.is_not(None),
                   or_(parent.id.is_(None), parent.project != project, parent.id == Run.id))
            .order_by(Run.id).limit(1))).first()
        if lineage:
            child, parent_id = lineage
            add(f"lineage:{child}:{parent_id}", f"Run {child} has invalid parent {parent_id}.",
                "Check parent existence and project ownership.")

        stale = (await session.execute(select(DeskItem.run_id, DeskItem.item_id, DeskItem.generation)
            .join(Run, Run.id == DeskItem.run_id)
            .where(Run.project == project, DeskItem.status.in_(LIVE),
                   DeskItem.expires_at < time() - LEASE_SECONDS)
            .order_by(DeskItem.expires_at).limit(1))).first()
        if stale:
            owner, item, generation = stale
            add(f"stale:{owner}:{item}:{generation}",
                f"Run {owner}, item {item}, generation {generation} remains live a lease past expiry.",
                "Check Desk recovery and generation fencing.")

        desks = (await session.scalars(select(DeskRun.run_id).join(Run, Run.id == DeskRun.run_id)
                 .where(Run.project == project)
                 .order_by((Run.id == run_id).desc(), Run.updated_at.desc(), Run.id).limit(10))).all()
        for owner in desks:
            items = {item.item_id: item for item in await session.scalars(
                select(DeskItem).where(DeskItem.run_id == owner))}
            deps = {key: set(item.spec.get("depends_on", [])) for key, item in items.items()}
            remaining = deps.copy()
            while remaining:
                ready = {key for key, required in remaining.items() if not required}
                if not ready:
                    add(f"dependency:{owner}",
                        f"Run {owner} has cyclic or missing prerequisites for {sorted(remaining)}.",
                        "Compare the stored dependency graph with the immutable work order.")
                    break
                remaining = {key: required - ready for key, required in remaining.items()
                             if key not in ready}

            events = await session.scalars(select(EventRow).where(
                EventRow.run_id == owner, EventRow.role == "verifier", EventRow.kind == "metric",
                EventRow.node.like("verify:smoke#%"), EventRow.data["item"].as_string().is_not(None),
            ).order_by(EventRow.id))
            for event in events:
                data = event.data
                item = items.get(data["item"])
                if item is None or data.get("generation") != item.generation:
                    continue  # A previous, legitimately retired claim is not this work order.
                if item.status == "integrated" and (
                    data.get("passed") is not True or data.get("commit") != item.verified_commit
                    or data.get("run_id") not in (None, "", owner)
                ):
                    add(f"item-gate:{owner}:{item.item_id}:{item.generation}",
                        f"Run {owner} integrated {item.item_id} despite conflicting metric {event.id}.",
                        "Compare the verifier's immutable candidate with the integrated work item.")
                outside = set(data.get("files", [])) - set(item.spec.get("scope", []))
                if outside:
                    add(f"scope:{owner}:{item.item_id}:{item.generation}",
                        f"Run {owner}, item {item.item_id}, metric {event.id} recorded out-of-scope"
                        f" paths {sorted(outside)}.",
                        "Compare the verified diff with the exact paths in the work order.")
    return findings
