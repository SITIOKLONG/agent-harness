"""Record scoped, directed handoffs on the existing durable event stream."""
from sqlalchemy import and_, select

from .db import Session
from .events import bus
from .identity import seat_id
from .models import AgentRow, Run


async def handoff(
    run_id: str, sender: str, recipient: str, topic: str, summary: str,
    *, from_slot: str | None = None, to_slot: str | None = None,
    from_agent_id: str | None = None, to_agent_id: str | None = None,
    work_item: dict | None = None,
) -> None:
    # A short label can exist in every project. The owning Run determines
    # the project and an agent invocation must also belong to this exact run.
    ids = {value for value in (from_agent_id, to_agent_id) if value}
    async with Session() as session:
        rows = (await session.execute(
            select(Run.project, AgentRow.id, AgentRow.name).select_from(Run)
            .outerjoin(AgentRow, and_(AgentRow.run_id == Run.id, AgentRow.id.in_(ids)))
            .where(Run.id == run_id)
        )).all()
    project = rows[0][0] if rows else None
    invocations = {agent_id: name for _, agent_id, name in rows if agent_id}

    def scoped(agent_id, label):
        if agent_id and (agent_id not in invocations or (label and invocations[agent_id] != label)):
            return None, None
        name = label or invocations.get(agent_id)
        return agent_id, seat_id(project, name) if project and name else None

    from_agent_id, from_seat = scoped(from_agent_id, from_slot)
    to_agent_id, to_seat = scoped(to_agent_id, to_slot)
    await bus.publish(
        run_id, node=sender, role="orchestrator", kind="handoff", message=summary[:500],
        data={"from_agent": sender, "to_agent": recipient, "topic": topic,
              "from_slot": from_slot, "to_slot": to_slot,
              "from_agent_id": from_agent_id, "to_agent_id": to_agent_id,
              "project": project, "from_seat_id": from_seat, "to_seat_id": to_seat,
              **({"work_item": work_item} if work_item else {})},
    )
