from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime

from .config import settings
from .events import bus
from .store import add_agent, finish_agent


@dataclass
class Slot:
    role: str
    name: str
    status: str = "resting"
    run_id: str | None = None
    node: str = ""
    agent_id: str | None = None
    since: datetime | None = None


MODEL_LABEL = {
    "lead": "policy:milestone-evidence",
    "strategist": "codex:gpt-6.2-sol(high)",
    "builder": "mixed:codex+deepseek-flash",
    "red_team": "mixed:deepseek-flash+codex",
    "writer": "mixed:deepseek-flash+codex",
}


class AgentPool:
    """A small, honest agent pool.

    Slots are real concurrency limits: N builders means at most N builder
    processes at once. Idle slots are visible as ``resting`` in the dashboard.
    """

    def __init__(self) -> None:
        caps = {
            "lead": 1,
            "strategist": max(1, settings.strategist_slots),
            "builder": max(1, settings.builder_slots),
            "red_team": max(1, settings.red_team_slots),
            "writer": 1,
        }
        self._lock = asyncio.Lock()
        self._sems = {role: asyncio.Semaphore(cap) for role, cap in caps.items()}
        self._slots = {
            role: [Slot(role=role, name=f"{role}-{i + 1}") for i in range(cap)]
            for role, cap in caps.items()
        }

    def capacities(self) -> dict[str, int]:
        return {role: len(slots) for role, slots in self._slots.items()}

    async def acquire(self, role: str, run_id: str, node: str, *, model: str = "") -> Slot:
        sem = self._sems.get(role)
        if sem is None:
            raise ValueError(f"unknown role: {role}")
        await sem.acquire()
        try:
            async with self._lock:
                slot = next((s for s in self._slots[role] if s.status == "resting"), None)
                if slot is None:
                    raise RuntimeError(f"no resting slot for {role}")
                slot.status = "working"
                slot.run_id = run_id
                slot.node = node
                slot.since = datetime.now(UTC)
                slot.agent_id = await add_agent(
                    run_id, role, slot.name, node, model=model or MODEL_LABEL.get(role, "")
                )
        except Exception:
            sem.release()
            raise
        await bus.publish(
            run_id,
            node=node,
            role=role,
            kind="status",
            message=f"{slot.name} working",
            data={"slot": slot.name, "agent_id": slot.agent_id},
        )
        return slot

    async def release(self, slot: Slot, status: str = "done") -> None:
        async with self._lock:
            run_id = slot.run_id or ""
            node = slot.node
            name = slot.name
            agent_id = slot.agent_id
            slot.status = "resting"
            slot.run_id = None
            slot.node = ""
            slot.agent_id = None
            slot.since = None
        try:
            if agent_id:
                await finish_agent(agent_id, status)
        finally:
            self._sems[slot.role].release()
        await bus.publish(
            run_id,
            node=node,
            role=slot.role,
            kind="status",
            message=f"{name} resting",
            data={"slot": name, "status": status},
        )

    def snapshot(self) -> list[dict]:
        out: list[dict] = []
        for role, slots in self._slots.items():
            for s in slots:
                out.append(
                    {
                        "role": role,
                        "name": s.name,
                        "status": s.status,
                        "run_id": s.run_id,
                        "node": s.node,
                        "since": s.since.isoformat() if s.since else None,
                    }
                )
        return out


pool = AgentPool()
