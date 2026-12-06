"""Read-only ownership lens for the persisted structured handoff stream."""
from sqlalchemy import select
from sqlalchemy.orm import aliased

from .db import Session
from .models import AgentRow, EventRow, Run


async def audit_handoffs(run_id: str | None = None) -> dict[str, list[dict]]:
    """Compare the event run's project to both persisted slot assignments."""
    claim, sender_run, recipient_run = (aliased(Run) for _ in range(3))
    sender, recipient = aliased(AgentRow), aliased(AgentRow)
    stmt = (
        select(EventRow.id, claim.project, EventRow.data,
               sender.name, sender_run.project, recipient.name, recipient_run.project)
        .select_from(EventRow)
        .outerjoin(claim, claim.id == EventRow.run_id)
        .outerjoin(sender, sender.id == EventRow.data["from_agent_id"].as_string())
        .outerjoin(sender_run, sender_run.id == sender.run_id)
        .outerjoin(recipient, recipient.id == EventRow.data["to_agent_id"].as_string())
        .outerjoin(recipient_run, recipient_run.id == recipient.run_id)
        .where(EventRow.kind == "handoff")
        .order_by(EventRow.id)
    )
    if run_id is not None:
        stmt = stmt.where(EventRow.run_id == run_id)

    report: dict[str, list[dict]] = {"cross_project": [], "unresolved": []}
    async with Session() as session:
        rows = await session.stream(stmt)
        async for event_id, project, data, from_name, from_project, to_name, to_project in rows:
            if not isinstance(data, dict) or not all(
                isinstance(data.get(f"{side}_agent"), str) for side in ("from", "to")
            ):
                continue
            evidence = {"event_id": event_id, "claimed_project": project,
                        "sender_project": from_project, "recipient_project": to_project}
            conflicts = []
            unresolved = ["event_run"] if project is None else []
            for side, name, owner in (
                ("from", from_name, from_project), ("to", to_name, to_project),
            ):
                slot = data.get(f"{side}_slot")
                if slot is None and data.get(f"{side}_agent_id") is None:
                    continue  # An orchestration node need not have a pool slot.
                if owner is None or (slot is not None and name != slot):
                    unresolved.append(side)
                if project is not None and owner is not None and project != owner:
                    conflicts.append(side)
            if conflicts:
                report["cross_project"].append({**evidence, "sides": conflicts})
            if unresolved:
                report["unresolved"].append({**evidence, "sides": unresolved})
    return report
