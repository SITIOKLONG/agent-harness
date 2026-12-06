"""One bounded improvement campaign per deployed, independently accepted revision."""

from sqlalchemy import ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from . import deployment_requests, rsi
from .config import settings
from .db import Session
from .models import Base, RsiCampaign, RsiWork, Run
from .rsi_strategy import WorkDraft

WORK_KEY = "post-release"


class ReleaseFollowup(Base):
    __tablename__ = "release_followups"
    run_id: Mapped[str] = mapped_column(ForeignKey("runs.id"), primary_key=True)
    revision: Mapped[str] = mapped_column(String(40))
    campaign_id: Mapped[str] = mapped_column(ForeignKey("rsi_campaigns.id"), unique=True)


async def status(run_id: str) -> dict | None:
    async with Session() as session:
        follow = await session.get(ReleaseFollowup, run_id)
        if not follow:
            return None
        campaign = await session.get(RsiCampaign, follow.campaign_id)
        work = await session.get(RsiWork, (follow.campaign_id, WORK_KEY))
        result = await session.get(Run, work.run_id) if work and work.run_id else None
        review = (work.evidence or {}).get("acceptance_review", {}) if work else {}
        return {
            "campaign_id": follow.campaign_id,
            "run_id": result.id if result else None,
            "status": campaign.status,
            "revision": follow.revision,
            "work_status": work.status if work else "pending",
            "checks": review.get("checks", []) if work and work.status == "accepted" else [],
            "result_revision": (result.cost or {}).get("published_ref") if result else None,
        }


async def launch(run_id: str, revision: str) -> dict:
    request = await deployment_requests.get_request(rsi.PROJECT, run_id)
    if not request or request["revision"] != revision or settings.host_release_ref != revision:
        raise ValueError("The requested revision must be serving this instance.")
    receipt = await deployment_requests.activation_receipt(request)
    if not receipt or receipt["state"] != "active":
        raise ValueError("Verified host activation is required before the next campaign.")
    existing = await status(run_id)
    if existing:
        return existing
    goal = (request.get("follow_up_goal") or "").strip()
    if not goal:
        return {
            "status": "no_goal",
            "campaign_id": None,
            "run_id": None,
            "revision": revision,
            "checks": [],
        }
    work = WorkDraft(
        key=WORK_KEY,
        title=goal[:180],
        acceptance=goal[:1150] + "\nSupply an executed focused check of the requested behavior and "
        "evidence of the actual improvement relative to the pinned deployed parent.",
    )
    await rsi.start(goal, run_id, [work], followup_revision=revision)
    return await status(run_id)
