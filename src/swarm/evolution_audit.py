"""Periodic defensive verification of the harness's own persisted state."""
from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime

from sqlalchemy import select

from . import dashboard_audit, rsi_strategy
from .agents import pool
from .config import settings
from .db import Session
from .models import EvolutionAudit, RsiCampaign, RsiRoadmap, RsiWork, Run

log = logging.getLogger(__name__)
PROJECT = rsi_strategy.PROJECT


def inspect(item: RsiWork, backing: Run | None) -> str | None:
    if item.status != "accepted":
        return None
    if not backing or backing.status != "merged" or not backing.cost.get("published_ref"):
        return "Accepted milestone has no published Git revision"
    if backing.project != PROJECT or backing.cost.get("rsi_id") != item.campaign_id:
        return "Accepted milestone points outside its campaign"
    if backing.cost.get("rsi_work") != item.key:
        return "Accepted milestone points at evidence for different work"
    return None


async def audit_once() -> dict:
    async with Session() as session:
        campaign = await session.scalar(
            select(RsiCampaign).order_by(RsiCampaign.created_at.desc()).limit(1)
        )
        rows = [] if campaign is None else (await session.execute(
            select(RsiWork, Run).outerjoin(Run, Run.id == RsiWork.run_id)
            .where(RsiWork.campaign_id == campaign.id)
            .order_by(RsiWork.created_at.desc()).limit(100)
        )).all()
        findings = [
            {"key": item.key, "reason": reason}
            for item, backing in rows if (reason := inspect(item, backing))
        ]
        browser = dashboard_audit.current(PROJECT)
        browser_checks = browser["checks"] if browser else []
        for check in browser_checks:
            if not check["passed"]:
                findings.append({"key": f"dashboard:{check['key']}", "reason": check["description"]})
        roadmap_exists = bool(campaign and await session.get(RsiRoadmap, campaign.id))
        prior = await session.get(EvolutionAudit, PROJECT)
        if not prior:
            prior = EvolutionAudit(project=PROJECT)
            session.add(prior)
        prior.checked_at = datetime.now(UTC)
        prior.checked_items = len(rows) + len(browser_checks)
        prior.findings = findings
        await session.commit()
    routed = 0
    if campaign and roadmap_exists and campaign.status in {"running", "paused"}:
        for finding in findings[:3]:
            usability = finding["key"].startswith("dashboard:")
            try:
                await rsi_strategy.report_blocker(
                    campaign.id,
                    rsi_strategy.BlockerDraft(
                        title="Restore the project dashboard journey" if usability else "Repair a verified roadmap evidence mismatch",
                        evidence=(f"Host Chromium check failed on {browser['revision']}: {finding['reason']}." if usability else
                                  f"{finding['reason']}: {finding['key']}. Reproduced by the independent control-state audit."),
                        acceptance=("Reproduce the failed browser journey and pass the same host check on the deployed revision."
                                    if usability else "Reproduce the invalid state in an isolated test, then show that it cannot be accepted "
                                   "or used as a Git base. Do not edit live evidence to make the audit pass."),
                    ),
                    source="red_team_audit",
                    fingerprint=f"roadmap-integrity:{finding['key']}:{finding['reason']}",
                )
                routed += 1
            except (ValueError, LookupError):
                break
    return {"checked_items": len(rows) + len(browser_checks), "findings": findings, "routed": routed}


async def watch() -> None:
    while True:
        slot = None
        outcome = "failed"
        try:
            async with Session() as session:
                current = await session.scalar(select(RsiCampaign).order_by(RsiCampaign.created_at.desc()).limit(1))
            slot = await pool.acquire("red_team", current.current_run if current and current.current_run else "system",
                                      "red_team:self-audit", model="deterministic:control-integrity", project=PROJECT)
            await audit_once()
            outcome = "done"
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Periodic evolution audit failed")
        finally:
            if slot:
                await pool.release(slot, outcome)
        await asyncio.sleep(max(30, settings.rsi_audit_interval_s))
