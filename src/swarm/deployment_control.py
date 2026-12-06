"""Transactional admission control shared by the scheduler and host release service."""

import asyncio
import logging
import time

from sqlalchemy import Float, String, delete, select
from sqlalchemy.orm import Mapped, mapped_column

from .config import settings
from .db import Session, lock_project
from .models import Base, DeskItem, RsiCampaign, Run, SelfReviewSchedule


class MaintenanceBusy(ValueError):
    pass


class Maintenance(Base):
    __tablename__ = "deployment_maintenance"
    service: Mapped[str] = mapped_column(String(40), primary_key=True)
    lease: Mapped[str] = mapped_column(String(32))
    expires_at: Mapped[float] = mapped_column(Float)


async def _current(session):
    # All work admissions and maintenance acquisitions take this row first.
    await lock_project(session, "__harness_deployment__")
    row = await session.get(Maintenance, "swarm-api")
    return row if row and row.expires_at > time.time() else None


async def dispatch_paused(session) -> bool:
    return bool(settings.host_deployment_token_sha256 and await _current(session))


async def admit(session):
    if await dispatch_paused(session):
        raise MaintenanceBusy("A verified release is being activated. Retry after maintenance.")


async def maintenance(lease=None, action=None):
    async with Session.begin() as session:
        current = await _current(session)
        runs = list(
            await session.scalars(
                select(Run.id).where(Run.status.in_(("running", "queued", "waiting_approval")))
            )
        )
        campaigns = list(
            await session.scalars(
                select(RsiCampaign.id).where(RsiCampaign.status.in_(("running", "stopping")))
            )
        )
        orders = list(
            await session.scalars(
                select(DeskItem.item_id)
                .join(Run, Run.id == DeskItem.run_id)
                .where(
                    Run.status.in_(("running", "queued", "waiting_approval")),
                    DeskItem.status.in_(("building", "verifying", "verified")),
                )
            )
        )
        reviews = list(
            await session.scalars(
                select(SelfReviewSchedule.project).where(
                    SelfReviewSchedule.active_key.is_not(None),
                    SelfReviewSchedule.lease_until > time.time(),
                )
            )
        )
        if action:
            if current and current.lease != lease:
                raise MaintenanceBusy("Another host deployment holds the maintenance lease.")
            if action == "acquire":
                if runs or campaigns or orders or reviews:
                    raise MaintenanceBusy(
                        "Project work is active. Deployment will retry when idle."
                    )
                current = await session.merge(
                    Maintenance(service="swarm-api", lease=lease, expires_at=time.time() + 300)
                )
            elif current:
                await session.delete(current)
                current = None
        return {
            "lease": current.lease if current else None,
            "active_runs": runs,
            "active_campaigns": campaigns,
            "active_work_orders": orders,
            "active_reviews": reviews,
        }


async def wake_after_expiry():
    from .task_queue import resume_pending

    while True:
        await asyncio.sleep(15)
        try:
            async with Session.begin() as session:
                expired = await session.execute(
                    delete(Maintenance).where(Maintenance.expires_at <= time.time())
                )
            if expired.rowcount:
                await resume_pending()
        except Exception:
            logging.getLogger(__name__).exception("Could not resume work after maintenance expiry")
