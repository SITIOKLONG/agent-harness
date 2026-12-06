from __future__ import annotations

import asyncio
from typing import Any

from .db import Session
from .models import EventRow
from .schemas import Event, utcnow


class EventBus:
    """Persist every event, then fan it out to SSE subscribers."""

    def __init__(self) -> None:
        self._subs: set[asyncio.Queue] = set()

    async def publish(
        self,
        run_id: str,
        node: str = "",
        role: str = "",
        kind: str = "message",
        message: str = "",
        data: dict[str, Any] | None = None,
    ) -> Event:
        ev = Event(
            run_id=run_id,
            ts=utcnow(),
            node=node,
            role=role,
            kind=kind,
            message=message,
            data=data or {},
        )
        async with Session() as session:
            row = EventRow(
                run_id=ev.run_id,
                ts=ev.ts,
                node=ev.node,
                role=ev.role,
                kind=ev.kind,
                message=ev.message,
                data=ev.data,
            )
            session.add(row)
            await session.commit()
            await session.refresh(row)
            ev.id = row.id

        self.broadcast(ev)
        return ev

    def broadcast(self, ev: Event) -> None:
        """Fan out an already committed event."""
        for q in list(self._subs):
            try:
                q.put_nowait(ev)
            except asyncio.QueueFull:
                pass

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=1000)
        self._subs.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self._subs.discard(q)


bus = EventBus()
