from __future__ import annotations

import asyncio
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime

from .config import settings
from .events import bus
from .identity import seat_id
from .profiles import list_manifests
from .store import add_agent, finish_agent, get_run_project


@dataclass
class Slot:
    role: str
    name: str
    project: str
    status: str = "resting"
    run_id: str | None = None
    node: str = ""
    agent_id: str | None = None
    since: datetime | None = None

    @property
    def seat_id(self) -> str:
        return seat_id(self.project, self.name)


MODEL_LABEL = {
    "lead": "policy:milestone-evidence",
    "strategist": "codex:gpt-6.2-sol(high)",
    "builder": "mixed:codex+deepseek-flash",
    "red_team": "mixed:deepseek-flash+codex",
    "writer": "mixed:deepseek-flash+codex",
}
UNASSIGNED = "_unassigned"


class ProjectSeats:
    def __init__(self, project: str, capacities: dict[str, int]) -> None:
        self.sems = {role: asyncio.Semaphore(cap) for role, cap in capacities.items()}
        self.slots = {
            role: [Slot(role, f"{role}-{index + 1}", project) for index in range(cap)]
            for role, cap in capacities.items()
        }


class AgentPool:
    """Each project owns its own seats and lease queue; host limits still apply globally."""

    def __init__(self) -> None:
        self._host_caps = {
            "lead": max(1, settings.lead_slots),
            "strategist": max(1, settings.strategist_slots),
            "builder": max(1, settings.builder_slots),
            "red_team": max(1, settings.red_team_slots),
            "writer": 1,
        }
        self._project_caps = {**self._host_caps, "lead": 1}
        self._lock = asyncio.Lock()
        self._host_sems = {role: asyncio.Semaphore(cap) for role, cap in self._host_caps.items()}
        self._projects: dict[str, ProjectSeats] = {}

    def _project(self, name: str) -> ProjectSeats:
        if name not in self._projects:
            self._projects[name] = ProjectSeats(name, self._project_caps)
        return self._projects[name]

    def capacities(self, project: str | None = None) -> dict[str, int]:
        return (self._host_caps if project is None else self._project_caps).copy()

    async def acquire(
        self, role: str, run_id: str, node: str, *, model: str = "", project: str | None = None,
    ) -> Slot:
        host_sem = self._host_sems.get(role)
        if host_sem is None:
            raise ValueError(f"unknown role: {role}")
        # Lead planning uses a campaign ID in the legacy event channel, not a Run ID.
        owner = await get_run_project(run_id) if node != "lead:plan" else None
        if owner and project and owner != project:
            raise ValueError("Agent seat project differs from the owning run")
        scope_name = owner or project or UNASSIGNED
        scope = self._project(scope_name)
        project_sem = scope.sems[role]
        await project_sem.acquire()
        host_acquired = False
        lease = None
        try:
            await host_sem.acquire()
            host_acquired = True
            async with self._lock:
                seats = scope.slots[role]
                index = next(i for i, slot in enumerate(seats) if slot.status == "resting")
                # A fresh object prevents a stale release from freeing the next
                # job even when it occupies the exact same physical seat.
                lease = Slot(role, seats[index].name, scope_name, "working", run_id, node, since=datetime.now(UTC))
                seats[index] = lease
            lease.agent_id = await add_agent(
                run_id, role, lease.name, node, model=model or MODEL_LABEL.get(role, ""),
                meta={"project": scope_name, "seat_id": lease.seat_id},
            )
            await bus.publish(
                run_id, node=node, role=role, kind="status", message=f"{lease.name} working",
                data={"slot": lease.name, "agent_id": lease.agent_id, "project": scope_name,
                      "seat_id": lease.seat_id},
            )
            return lease
        except BaseException:
            if lease is not None:
                with suppress(Exception):
                    await self._release(lease, "interrupted", notify=False)
            else:
                if host_acquired:
                    host_sem.release()
                project_sem.release()
            raise

    async def _release(self, slot: Slot, status: str, *, notify: bool) -> None:
        async with self._lock:
            scope = self._projects.get(slot.project)
            seats = scope.slots.get(slot.role, ()) if scope else ()
            index = next((i for i, lease in enumerate(seats) if lease is slot), None)
            if index is None or slot.status != "working":
                return
            run_id, node, agent_id = slot.run_id or "", slot.node, slot.agent_id
            seats[index] = Slot(slot.role, slot.name, slot.project)
            slot.status = "resting"
            slot.run_id = None
            slot.node = ""
            slot.agent_id = None
            slot.since = None
        try:
            if agent_id:
                await finish_agent(agent_id, status)
            if notify:
                await bus.publish(
                    run_id, node=node, role=slot.role, kind="status", message=f"{slot.name} resting",
                    data={"slot": slot.name, "status": status, "project": slot.project,
                          "seat_id": slot.seat_id, "agent_id": agent_id},
                )
        finally:
            self._host_sems[slot.role].release()
            scope.sems[slot.role].release()

    async def release(self, slot: Slot, status: str = "done") -> None:
        await self._release(slot, status, notify=True)

    def snapshot(self, project: str | None = None) -> list[dict]:
        # Include configured, never-run projects without inventing activity.
        names = [project] if project is not None else sorted(
            set(self._projects) | {manifest.name for manifest in list_manifests()}
        )
        return [
            {
                "role": slot.role, "name": slot.name, "project": slot.project, "seat_id": slot.seat_id,
                "status": slot.status, "run_id": slot.run_id, "node": slot.node, "agent_id": slot.agent_id,
                "since": slot.since.isoformat() if slot.since else None,
            }
            for name in names
            for slots in self._project(name).slots.values()
            for slot in slots
        ]


pool = AgentPool()
