"""Record scoped, directed handoffs on the existing durable event stream."""
from .events import bus


async def handoff(
    run_id: str, sender: str, recipient: str, topic: str, summary: str,
    *, from_slot: str | None = None, to_slot: str | None = None,
    from_agent_id: str | None = None, to_agent_id: str | None = None,
    work_item: dict | None = None,
) -> None:
    await bus.publish(
        run_id, node=sender, role="orchestrator", kind="handoff", message=summary[:500],
        data={"from_agent": sender, "to_agent": recipient, "topic": topic,
              "from_slot": from_slot, "to_slot": to_slot,
              "from_agent_id": from_agent_id, "to_agent_id": to_agent_id,
              **({"work_item": work_item} if work_item else {})},
    )
