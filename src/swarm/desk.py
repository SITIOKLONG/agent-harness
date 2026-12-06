"""Persisted cooperative work and the fence around integration-branch writes."""
from __future__ import annotations

import fcntl
import time
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from .config import settings
from .db import Session
from .events import bus
from .models import DeskItem, DeskRun, EventRow
from .schemas import Event

LEASE_SECONDS = 90
LIVE = {"building", "verifying", "verified"}
FAILED = {"failed", "blocked", "conflict"}


class Interrupted(RuntimeError):
    pass


class Ambiguous(RuntimeError):
    """Git and the durable integration journal disagree. Never replay blindly."""


@contextmanager
def local_lock(run_id: str):
    """One scheduler per run on the shared local Git/runs filesystem."""
    path = Path(settings.runs_dir).resolve() / run_id
    path.mkdir(parents=True, exist_ok=True)
    with (path / "desk.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise Interrupted("Desk scheduler is already active") from exc
        yield lock.fileno()


def view(row: DeskItem) -> dict:
    return dict(row.spec, status=row.status, owner=row.owner,
                generation=row.generation, expires_at=row.expires_at,
                commit=row.commit, detail=row.detail)


class Desk:
    def __init__(self, run_id: str):
        self.run_id = run_id

    async def _items(self, session):
        return {r.item_id: r for r in await session.scalars(
            select(DeskItem).where(DeskItem.run_id == self.run_id).order_by(DeskItem.item_id))}

    async def items(self) -> dict[str, dict]:
        async with Session() as session:
            return {key: view(row) for key, row in (await self._items(session)).items()}

    async def head(self) -> str:
        async with Session() as session:
            return (await session.get(DeskRun, self.run_id)).head

    async def initialize(self, base: str, specs: dict) -> str:
        async with Session.begin() as session:
            insert = sqlite_insert if session.bind.dialect.name == "sqlite" else pg_insert
            created = await session.execute(insert(DeskRun).values(
                run_id=self.run_id, base=base, head=base,
            ).on_conflict_do_nothing(index_elements=[DeskRun.run_id]))
            if created.rowcount:
                session.add_all(DeskItem(run_id=self.run_id, item_id=key, spec=spec)
                                for key, spec in specs.items())
            journal = await session.get(DeskRun, self.run_id)
            if not created.rowcount:
                rows = await self._items(session)
                if journal.base != base or specs != {k: r.spec for k, r in rows.items()}:
                    raise Ambiguous("Desk base or immutable work plan changed")
            return journal.head

    @asynccontextmanager
    async def _transaction(self):
        events, committed = [], []
        async with Session.begin() as session:
            # Lock before reading, including on SQLite which ignores FOR UPDATE.
            # All mutations and every Git publication serialize on this same row.
            await session.execute(update(DeskRun).where(DeskRun.run_id == self.run_id)
                                  .values(head=DeskRun.head))
            journal = await session.get(DeskRun, self.run_id)
            yield session, journal, events
            if events:
                await session.flush()
                for row in events:
                    # Capture scalar fields before closing the session.
                    row_event = Event(id=row.id, run_id=row.run_id, ts=row.ts, node=row.node,
                                      role=row.role, kind=row.kind, message=row.message, data=row.data)
                    committed.append(row_event)
        for event in committed:
            bus.broadcast(event)

    def _event(self, session, events, row, action):
        event = EventRow(run_id=self.run_id, node=f"work:{row.item_id}", role="orchestrator",
                         kind="work_item", message=f"{row.item_id}: {action} ({row.status})",
                         data={"action": action, "work_item": view(row)})
        session.add(event)
        events.append(event)

    def _interrupt(self, session, events, row, action, detail):
        row.status, row.detail, row.expires_at = "interrupted", detail, None
        row.verified_commit = None
        self._event(session, events, row, action)

    async def recover(self, *, orphaned=False, retry=False):
        """Only the local scheduler lock holder may identify or retry orphans."""
        async with self._transaction() as (session, journal, events):
            if journal is None:
                return
            for row in (await self._items(session)).values():
                if row.status in LIVE:
                    if row.expires_at <= time.time():
                        self._interrupt(session, events, row, "expire", "lease expired")
                    elif orphaned:
                        self._interrupt(session, events, row, "release", "scheduler interrupted")
                if retry and row.status == "interrupted":
                    row.status, row.detail, row.owner = "pending", "", None
                    self._event(session, events, row, "retry")

    async def claim(self, key: str, owner: str) -> tuple[dict, str] | None:
        async with self._transaction() as (session, journal, events):
            rows = await self._items(session)
            row = rows[key]
            if row.status != "pending":
                return None
            deps = [rows[d].status for d in row.spec["depends_on"]]
            if any(status in FAILED for status in deps):
                row.status, row.detail = "blocked", "prerequisite did not integrate"
                self._event(session, events, row, "blocked")
                return None
            if any(status != "integrated" for status in deps):
                return None
            row.status, row.owner = "building", owner
            row.generation += 1
            row.expires_at = time.time() + LEASE_SECONDS
            self._event(session, events, row, "claim")
            return view(row), journal.head

    async def change(self, key, generation, action, *, failure=None, commit=None, publish=None) -> dict | None:
        async with self._transaction() as (session, journal, events):
            row = await session.get(DeskItem, (self.run_id, key))
            if row.generation != generation or row.status not in LIVE:
                return None
            now = time.time()
            if row.expires_at <= now:
                self._interrupt(session, events, row, "expire", "lease expired")
                return None
            if action == "renew":
                row.expires_at = now + LEASE_SECONDS
                return view(row)
            if action == "verify" and row.status == "building":
                row.status = "verifying"
            elif action == "verified" and row.status == "verifying":
                if not commit:
                    raise ValueError("verified commit required")
                row.status, row.verified_commit = "verified", commit
            elif action == "release":
                row.status, reason = failure
                row.detail, row.expires_at = str(reason)[:1000], None
            elif action == "integrate" and row.status == "verified":
                # No await between checking the live lease and Git. Keep the DB
                # fence until head, item outcome and events commit together.
                status, commit, detail = publish(journal.head, row.verified_commit)
                row.status, row.commit, row.detail = status, commit, detail[:1000]
                row.expires_at = None
                if status == "integrated":
                    journal.head = commit
                else:
                    action = "release"
            else:
                raise ValueError(f"invalid Desk transition {row.status} -> {action}")
            self._event(session, events, row, action)
            if action == "integrate":
                self._event(session, events, row, "release")
            return view(row)


async def recover_orphans():
    async with Session() as session:
        run_ids = (await session.scalars(select(DeskRun.run_id).join(
            DeskItem, DeskItem.run_id == DeskRun.run_id,
        ).where(DeskItem.status.in_(LIVE)).distinct())).all()
    for run_id in run_ids:
        try:
            with local_lock(run_id):
                await Desk(run_id).recover(orphaned=True)
        except Interrupted:
            continue  # The local scheduler (or its Git process) is still alive.
