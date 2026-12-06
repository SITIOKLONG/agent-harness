"""Persistent campaign-level decisions. Runs execute work; they do not choose goals."""
from __future__ import annotations

import asyncio
import uuid
from typing import Literal

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from . import codex_llm, evolution, llm, repair_memory
from .config import settings
from .events import bus
from .db import Session, lock_project
from .models import RsiCampaign, RsiDecision, RsiRoadmap, RsiWork, Run, VerdictRow
from .schemas import ProjectFinding

_lock = asyncio.Lock()
PROJECT = settings.rsi_project


class WorkDraft(BaseModel):
    key: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,39}$")
    title: str = Field(min_length=1, max_length=180)
    acceptance: str = Field(min_length=1, max_length=1500)
    priority: int = Field(default=50, ge=0, le=100)
    depends_on: list[str] = Field(default_factory=list, max_length=12)
    gate_accept: bool = False


class DraftRoadmap(BaseModel):
    milestones: list[WorkDraft] = Field(min_length=1, max_length=6)


async def propose(goal: str) -> list[WorkDraft] | None:
    """One fresh planning call per campaign, separate from execution calls."""
    prompt = (
        "You are project lead. Turn the given objective into at most six concrete milestones. "
        "Keep the requested scope. If vague, make the first milestone an evidence-based diagnosis. "
        "For each milestone give an outcome, an observable acceptance check, relative priority and "
        "prerequisite keys. Use unique lowercase keys. Do not invent existing results, treat implementation "
        "activity as success, or declare a generic test gate true proof of product acceptance. "
        "Set gate_accept false on every item. This is a finite roadmap, not a stream of speculative chores."
    )
    try:
        if settings.strategist_backend == "codex":
            result = await codex_llm.structured(
                DraftRoadmap, prompt, goal, model=settings.strategist_model,
                effort=settings.strategist_effort, timeout=35,
            )
        elif llm.llm_available():
            async with asyncio.timeout(35):
                result = await llm.structured(DraftRoadmap, prompt, goal)
        else:
            return None
        plan = [x.model_copy(update={"gate_accept": False}) for x in result.milestones]
        _validate(plan)
        return plan
    except Exception:
        return None


class BlockerDraft(BaseModel):
    title: str = Field(min_length=1, max_length=180)
    evidence: str = Field(min_length=1, max_length=1200)
    acceptance: str = Field(min_length=1, max_length=1500)
    run_id: str | None = None


class ReviewDraft(BaseModel):
    action: Literal["accept", "retry"]
    reason: str = Field(min_length=1, max_length=1200)


class Conflict(ValueError):
    pass


def _record(session, key, action, reason, *, work=None, **data):
    session.add(RsiDecision(
        campaign_id=key, action=action, work_key=work, reason=reason, data=data,
    ))


def _pack(row: RsiWork) -> dict:
    return {k: getattr(row, k) for k in (
        "key", "title", "acceptance", "priority", "depends_on", "gate_accept",
        "blocker", "status", "run_id", "evidence",
    )}


async def _items(session, key):
    return list(await session.scalars(
        select(RsiWork).where(RsiWork.campaign_id == key)
        .order_by(RsiWork.created_at, RsiWork.key)
    ))


async def _campaign(session, key) -> RsiCampaign:
    row = await session.scalar(select(RsiCampaign).where(RsiCampaign.id == key).with_for_update())
    if row is None:
        raise LookupError("Campaign not found")
    return row


def _validate(drafts: list[WorkDraft]) -> None:
    if not 1 <= len(drafts) <= 12:
        raise ValueError("A roadmap needs one to twelve milestones")
    items = {x.key: x for x in drafts}
    if len(items) != len(drafts):
        raise ValueError("Milestone keys must be unique")
    resolved: set[str] = set()
    while len(resolved) < len(items):
        ready = {x.key for x in drafts if x.key not in resolved and set(x.depends_on) <= resolved}
        if not ready:
            raise ValueError("Milestone dependencies contain a cycle or unknown key")
        resolved.update(ready)


async def seed(
    session: AsyncSession, key: str, goal: str, parent: str | None, base: str | None,
    drafts: list[WorkDraft] | None = None, *, source: str = "operator",
) -> None:
    if await session.get(RsiRoadmap, key):
        return
    items = drafts or [WorkDraft(
        key="campaign-goal", title=goal[:180],
        acceptance="Demonstrate the goal with reproducible evidence and confirm it in milestone review.",
    )]
    _validate(items)
    session.add(RsiRoadmap(campaign_id=key, base_ref=base, accepted_run=parent))
    await session.flush()
    session.add_all(RsiWork(campaign_id=key, **x.model_dump()) for x in items)
    description = {
        "operator": "the operator's plan", "strategist": "a fresh strategist plan",
        "fallback": "the original goal (no validated multi-step plan)",
    }[source if drafts else "fallback"]
    _record(session, key, "plan", f"Registered {len(items)} milestone(s) from {description}.")


async def view(key: str) -> dict | None:
    async with Session() as session:
        plan = await session.get(RsiRoadmap, key)
        if plan is None:
            return None
        decisions = list(await session.scalars(
            select(RsiDecision).where(RsiDecision.campaign_id == key)
            .order_by(RsiDecision.id.desc()).limit(24)
        ))
        return {
            "accepted_run": plan.accepted_run,
            "base_ref": plan.base_ref,
            "items": [_pack(x) for x in await _items(session, key)],
            "decisions": [{
                "id": x.id, "action": x.action, "work_key": x.work_key, "reason": x.reason,
                "data": x.data, "created_at": x.created_at.isoformat(),
            } for x in decisions],
        }


async def report_blocker(
    key: str, draft: BlockerDraft, *, source: str = "operator", fingerprint: str | None = None,
) -> dict:
    async with _lock, Session() as session:
        await lock_project(session, PROJECT)
        campaign = await _campaign(session, key)
        if campaign.status not in {"running", "paused"} or not await session.get(RsiRoadmap, key):
            raise Conflict("Report blockers on a running or paused campaign with a roadmap")
        if draft.run_id:
            run = await session.get(Run, draft.run_id)
            if not run or run.project != PROJECT or run.cost.get("rsi_id") != key:
                raise ValueError("Evidence run must belong to this campaign")
        for item in await _items(session, key):
            if item.blocker and item.status != "accepted" and (
                item.evidence.get("fingerprint") == fingerprint if fingerprint
                else item.evidence.get("report") == draft.evidence
            ):
                return _pack(item)
        slug = "blocker-" + uuid.uuid4().hex[:10]
        row = RsiWork(
            campaign_id=key, key=slug, title=draft.title, acceptance=draft.acceptance,
            priority=100, depends_on=[], gate_accept=False, blocker=True,
            evidence={"source": source, "report": draft.evidence, "reported_run": draft.run_id,
                      "fingerprint": fingerprint},
        )
        session.add(row)
        _record(session, key, "blocker", "Reported blocker takes priority over other work.",
                work=slug, reported_run=draft.run_id)
        await session.commit()
        return _pack(row)


async def _report_blocker(
    key: str, draft: BlockerDraft, *, fingerprint: str,
) -> dict:
    async with _lock, Session() as session:
        await lock_project(session, PROJECT)
        campaign = await _campaign(session, key)
        if campaign.status not in {"running", "paused"} or not await session.get(RsiRoadmap, key):
            raise Conflict("Report blockers on a running or paused campaign with a roadmap")
        run = await session.get(Run, draft.run_id)
        if (not run or run.project != PROJECT or run.cost.get("rsi_id") != key
                or run.cost.get("rsi_iteration") != campaign.iteration):
            raise Conflict("Evidence must come from this campaign's current round")
        work = await session.get(RsiWork, (key, run.cost.get("rsi_work", "")))
        if not work or work.status != "running":
            raise Conflict("Evidence must come from an active campaign workstream")
        for item in await _items(session, key):
            if item.blocker and item.status != "accepted" and (
                item.evidence.get("fingerprint") == fingerprint
            ):
                return _pack(item)
        slug = "blocker-" + uuid.uuid4().hex[:10]
        row = RsiWork(
            campaign_id=key, key=slug, title=draft.title, acceptance=draft.acceptance,
            priority=100, depends_on=[], blocker=True,
            evidence={"source": "red_team", "report": draft.evidence, "reported_run": draft.run_id,
                      "fingerprint": fingerprint},
        )
        session.add(row)
        _record(session, key, "blocker", "Corroborated baseline blocker takes priority over other work.",
                work=slug, reported_run=draft.run_id)
        await session.commit()
        return _pack(row)


async def record_red_findings(run_id: str, reports: list[dict]) -> None:
    """Only corroborated baseline findings may become a roadmap blocker."""
    if len(reports) < 2:
        return
    async with Session() as session:
        run = await session.get(Run, run_id)
        key = run.cost.get("rsi_id") if run and run.project == PROJECT else None
    if not key:
        return
    by_issue: dict[tuple[str, str], dict[str, ProjectFinding]] = {}
    for report in reports:
        lens = report.get("lens")
        if report.get("decision") != "block" or not lens:
            continue
        for entry in report.get("project_findings", []):
            finding = ProjectFinding.model_validate(entry)
            issue = (finding.kind, finding.location.strip())
            by_issue.setdefault(issue, {}).setdefault(lens, finding)
    for (kind, location), matches in by_issue.items():
        if 2 * len(matches) <= len(reports):
            continue
        finding = next(iter(matches.values()))
        try:
            await _report_blocker(key, BlockerDraft(
                title=f"{kind}: {location}"[:180],
                evidence=f"{len(matches)}/{len(reports)} red-team reviews corroborated this baseline issue. "
                         + finding.evidence,
                acceptance=finding.acceptance,
                run_id=run_id,
            ), fingerprint=f"{kind}:{location}")
        except (Conflict, LookupError):
            # Non-roadmap or stopped campaigns keep their original candidate-level review.
            return


async def choose_work(session: AsyncSession, key: str) -> dict | None:
    """Select within the caller's queue transaction, alongside the run claim."""
    campaign = await _campaign(session, key)
    if campaign.status != "running":
        return None
    plan = await session.get(RsiRoadmap, key)
    items = await _items(session, key)
    accepted = {x.key for x in items if x.status == "accepted"}
    reviews = [x for x in items if x.status in {"review", "running"}]
    blocking = [x for x in items if x.blocker and x.status != "accepted"]
    pending = [x for x in items if x.status == "pending" and set(x.depends_on) <= accepted]
    eligible = [x for x in pending if not blocking or x.blocker] if not reviews else []
    if not eligible:
        if reviews:
            reason = "A candidate needs milestone review before the accepted base can advance."
        elif fault := next((x for x in items if x.status == "blocked" and
                            x.evidence.get("terminal_status") in repair_memory.INFRASTRUCTURE), None):
            reason = fault.evidence["retry_note"]
        elif blocking:
            reason = "An unresolved blocker needs attention. Lower-priority work is on hold."
        elif len(accepted) == len(items):
            reason = "All planned milestones are accepted. No new work was invented."
        else:
            reason = "No ready milestone. Resolve blocked work or accept its prerequisites."
        done = bool(items) and len(accepted) == len(items)
        campaign.status = "completed" if done else "paused"
        campaign.note = reason
        _record(session, key, "complete" if done else "hold", reason)
        return None
    chosen = max(eligible, key=lambda x: x.priority)
    reason = (
        "An evidenced blocker must be resolved before normal work."
        if chosen.blocker else f"Highest ready priority ({chosen.priority}); all prerequisites accepted."
    )
    chosen.status = "running"
    campaign.note = reason
    _record(session, key, "selected", reason, work=chosen.key,
            base_run=plan.accepted_run, deferred=[x.key for x in pending if x.key != chosen.key])
    await session.flush()
    return {**_pack(chosen), "reason": reason, "parent": plan.accepted_run, "base_ref": plan.base_ref}


async def finish(key: str, work: str, run_id: str, published: str | None, gate_proof: dict) -> str:
    async with _lock, Session() as session:
        await lock_project(session, PROJECT)
        campaign = await _campaign(session, key)
        plan = await session.get(RsiRoadmap, key)
        row = await session.get(RsiWork, (key, work))
        if not row or row.status != "running":
            raise Conflict("Result has no active milestone")
        row.run_id = published or run_id
        row.evidence = {**row.evidence, **gate_proof, "latest_run": run_id}
        if not row.blocker and any(x.blocker and x.status != "accepted" for x in await _items(session, key)):
            row.status = "pending"
            action, reason = "deferred", "Milestone deferred until the project blocker is resolved."
        elif not published and gate_proof.get("terminal_status") in repair_memory.INFRASTRUCTURE:
            row.status = "blocked"
            reason = (f"Lead triage for run {run_id}: " +
                      repair_memory.INFRASTRUCTURE[gate_proof["terminal_status"]])
            row.evidence = {**row.evidence, "retry_note": reason}
            action = "infrastructure_hold"
        elif not published or gate_proof.get("full_gate_passed") is not True:
            repairs = int(row.evidence.get("run_repairs", 0))
            if settings.rsi_auto_evidence and campaign.status == "running" and repairs < max(0, settings.rsi_evidence_retries):
                row.status = "pending"
                gates = ", ".join(gate_proof.get("failed_gates", [])) or "see the latest failed run"
                row.evidence = {**row.evidence, "run_repairs": repairs + 1,
                                "retry_note": f"Previous run did not publish ({gates}). Diagnose the failing gate and "
                                              "change the approach. Do not weaken verification."}
                action, reason = "repair", "No candidate published. Retrying with the recorded gate failures."
            else:
                row.status = "blocked"
                action, reason = "blocked", "No candidate published after the run's retry budget."
        else:
            row.status = "review"
            action, reason = "review", "Candidate published. Milestone acceptance still needs review."
        campaign.note = reason
        _record(session, key, action, reason, work=work, run_id=row.run_id)
        await session.commit()
        return row.status


async def review(key: str, work: str, draft: ReviewDraft) -> dict:
    async with _lock, Session() as session:
        await lock_project(session, PROJECT)
        campaign = await _campaign(session, key)
        if campaign.status != "paused":
            raise Conflict("Review a milestone when the campaign is paused")
        row = await session.get(RsiWork, (key, work))
        if not row:
            raise LookupError("Milestone not found")
        plan = await session.get(RsiRoadmap, key)
        if draft.action == "accept":
            if row.status != "review" or not row.run_id:
                raise Conflict("Only published candidates awaiting review can be accepted")
            candidate = await session.get(Run, row.run_id)
            if (not candidate or candidate.project != PROJECT or candidate.status != "merged"
                    or not candidate.cost.get("published_ref") or candidate.cost.get("rsi_id") != key
                    or candidate.cost.get("rsi_work") != work or candidate.parent_id != plan.accepted_run
                    or (not plan.accepted_run and candidate.cost.get("base_ref") != plan.base_ref)
                    or row.evidence.get("full_gate_passed") is not True):
                raise Conflict("Candidate does not extend this campaign's accepted base")
            row.status = "accepted"
            plan.accepted_run = row.run_id
            if all(item.status == "accepted" for item in await _items(session, key)):
                campaign.status = "completed"
        else:
            if row.status not in {"review", "blocked"}:
                raise Conflict("Only blocked or review milestones can be retried")
            row.status = "pending"
            row.evidence = {**row.evidence, "retry_note": draft.reason}
        campaign.note = ("All roadmap work accepted. " if campaign.status == "completed" else "") + draft.reason
        _record(session, key, draft.action, campaign.note, work=work, run_id=row.run_id)
        await session.commit()
        return _pack(row)


async def awaiting_review(key: str) -> dict | None:
    async with Session() as session:
        rows = await _items(session, key)
        return next((_pack(row) for row in rows if row.status == "review" and row.run_id), None)


async def resolve_evidence(key: str, work: str, candidate_id: str, assessment) -> list[dict]:
    async with _lock, Session() as session:
        await lock_project(session, PROJECT)
        campaign = await _campaign(session, key)
        plan = await session.get(RsiRoadmap, key)
        row = await session.get(RsiWork, (key, work))
        if campaign.status != "running" or not row or row.status != "review" or row.run_id != candidate_id:
            return []  # A stop request or newer review superseded this one.
        candidate = await session.get(Run, candidate_id)
        if (not candidate or candidate.project != PROJECT or not candidate.cost.get("published_ref")
                or candidate.cost.get("rsi_id") != key or candidate.cost.get("rsi_work") != work
                or candidate.status != "merged" or candidate.parent_id != plan.accepted_run
                or (not plan.accepted_run and candidate.cost.get("base_ref") != plan.base_ref)):
            raise Conflict("Evidence candidate does not extend the accepted base")
        checks = assessment.checks
        runner_checks = set(row.evidence.get("verified_checks") or [])
        accepted_evidence = (
            assessment.verdict == "accept" and bool(checks) and set(checks) <= runner_checks
            and row.evidence.get("full_gate_passed") is True
        )
        unresolved = any(x.blocker and x.status != "accepted" for x in await _items(session, key))
        row.evidence = {**row.evidence, "acceptance_review": assessment.model_dump()}
        if assessment.verdict == "unavailable":
            # Preserve the published candidate and canary budget for a fresh independent review.
            previous = row.evidence.get("review_outage") or {}
            attempts = previous.get("attempts", 0) + 1 if previous.get("run_id") == candidate_id else 1
            row.evidence = {**row.evidence, "review_outage": {"run_id": candidate_id, "attempts": attempts}}
            if attempts >= 2:
                campaign.status = "paused"
            action, reason = "review_unavailable", assessment.reason
        elif unresolved and not row.blocker:
            row.status = "pending"
            action, reason = "deferred", "Project blocker takes priority over this reviewed candidate."
        elif accepted_evidence:
            row.status = "accepted"
            plan.accepted_run = candidate_id
            action, reason = "accepted", assessment.reason
        else:
            count = int(row.evidence.get("evidence_retries", 0))
            row.evidence = {**row.evidence, "evidence_retries": count + 1,
                            "retry_note": f"{assessment.reason} {assessment.next_check}".strip()[:1200]}
            row.status = "pending" if count < max(0, settings.rsi_evidence_retries) else "blocked"
            action = "evidence_retry" if row.status == "pending" else "blocked"
            reason = assessment.reason if row.status == "pending" else (
                "Evidence repair budget exhausted. " + assessment.reason
            )
        campaign.note = reason
        _record(session, key, action, reason, work=work, run_id=candidate_id,
                checks=checks, next_check=assessment.next_check)
        policies = []
        if action in {"accepted", "evidence_retry", "blocked"}:
            baseline = await session.scalar(select(VerdictRow.decision).where(
                VerdictRow.run_id == candidate_id, VerdictRow.lens == "aggregate",
            ).order_by(VerdictRow.created_at.desc(), VerdictRow.id.desc()).limit(1))
            policies = await evolution.observe(
                session, candidate_id, PROJECT, evolution.scope_for(PROJECT, _pack(row)),
                accepted=action == "accepted",
                coverage_miss=assessment.defect == "missing_proof" and row.evidence.get("full_gate_passed") is True,
                checks=list(row.evidence.get("verified_checks") or []), baseline_approved=baseline == "approve",
                reason=assessment.reason, patch_digest=assessment.patch_digest, lead_trial=candidate.cost.get("lead_policy"),
                profile=assessment.proof_profile, irrelevant=assessment.irrelevant_checks,
                accepted_checks=checks,
            )
        events = [evolution.decision_event(candidate_id, policy) for policy in policies]
        for event in events:
            await bus.record(session, event)
        await session.commit()
        for event in events:
            bus.broadcast(event)
        return policies


async def next_work(key: str) -> dict | None:
    """Standalone/test entry point. Queue dispatch uses choose_work in its own claim transaction."""
    async with _lock, Session.begin() as session:
        await lock_project(session, PROJECT)
        return await choose_work(session, key)
