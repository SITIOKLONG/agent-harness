"""Evidence-driven, scoped policy learning. Protected gates only get additional checks."""
from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from .config import settings
from .db import Session
from .models import EvolutionAudit, EvolutionPolicy, EvolutionSample, Run

RED_RULE = "require_focused_proof"
LEAD_RULE = "proof_first_trial"
_lock = asyncio.Lock()


def scope_for(project: str, work: dict) -> str:
    payload = json.dumps([project, work["title"], work["acceptance"]], ensure_ascii=False)
    return hashlib.sha256(payload.encode()).hexdigest()[:24]


def focused(checks: Iterable[str]) -> bool:
    return any("test_acceptance_" in check.split("::", 1)[0].rsplit(".", 1)[-1] for check in checks)


def replay(candidate: str, positives: list[dict], held_out_misses: list[dict]) -> dict:
    """Validation examples are separate from the observation that proposed the rule."""
    if candidate != RED_RULE:
        raise ValueError("Unknown policy")
    cases = [
        # Protected control: a legitimately executed, focused test must still pass this extra gate.
        {"expected": "allow", "focused": True, "run_id": None},
        *[{"expected": "allow", **f} for f in positives],
        *[{"expected": "block", **f} for f in held_out_misses],
    ]
    old_misses = sum(c["expected"] == "block" for c in cases)
    new_misses = sum(c["expected"] == "block" and c["focused"] for c in cases)
    false_blocks = sum(c["expected"] == "allow" and not c["focused"] for c in cases)
    return {
        "baseline_misses": old_misses, "candidate_misses": new_misses,
        "false_blocks": false_blocks, "held_out": [c["run_id"] for c in cases if c["run_id"]],
        "promote": bool(old_misses > new_misses and false_blocks == 0),
    }


def _view(policy: EvolutionPolicy) -> dict:
    return {field: getattr(policy, field) for field in (
        "id", "role", "scope", "rule", "status", "evidence"
    )}


async def history(project: str, *, limit: int = 18) -> dict:
    async with Session() as session:
        policies = await session.scalars(select(EvolutionPolicy).where(
            EvolutionPolicy.project == project
        ).order_by(EvolutionPolicy.id.desc()).limit(limit))
        samples = await session.scalars(select(EvolutionSample).where(
            EvolutionSample.project == project
        ).order_by(EvolutionSample.created_at.desc()).limit(limit))
        audit = await session.get(EvolutionAudit, project)
        return {"enabled": settings.rsi_policy_evolution,
                "audit": {"checked_at": audit.checked_at.isoformat(), "checked_items": audit.checked_items,
                          "findings": audit.findings} if audit else None,
                "policies": [_view(x) for x in policies],
                "samples": [{"run_id": x.run_id, "scope": x.scope, **x.facts} for x in samples]}


async def lead_policy(project: str, scope: str, *, session=None) -> dict | None:
    if not settings.rsi_policy_evolution:
        return None
    if session is None:
        async with Session() as local:
            return await lead_policy(project, scope, session=local)
    current = await session.scalar(select(EvolutionPolicy).where(
        EvolutionPolicy.project == project, EvolutionPolicy.scope == scope,
        EvolutionPolicy.role == "lead", EvolutionPolicy.status.in_(("trial", "promoted")),
    ).order_by(EvolutionPolicy.id.desc()).limit(1))
    return _view(current) if current else None


async def red_guard(run_id: str, project: str, checks: list[str]) -> dict | None:
    if not settings.rsi_policy_evolution:
        return None
    async with Session() as session:
        run = await session.get(Run, run_id)
        scope = run.cost.get("evolution_scope") if run and run.project == project else None
        if not scope:
            return None
        rule = await session.scalar(select(EvolutionPolicy).where(
            EvolutionPolicy.project == project, EvolutionPolicy.scope == scope,
            EvolutionPolicy.role == "red_team", EvolutionPolicy.rule == RED_RULE,
            EvolutionPolicy.status == "promoted",
        ).order_by(EvolutionPolicy.id.desc()).limit(1))
        return _view(rule) if rule and not focused(checks) else None


async def rollback(project: str, policy_id: int) -> dict:
    async with _lock, Session() as session:
        policy = await session.get(EvolutionPolicy, policy_id, with_for_update=True)
        if not policy or policy.project != project:
            raise LookupError("Policy not found")
        if policy.status not in {"promoted", "trial"}:
            raise ValueError("Policy is not in use")
        policy.status = "rolled_back"
        await session.commit()
        return _view(policy)


async def close_failed_trial(project: str, policy_id: int, run_id: str, failed_gates: list[str]) -> dict | None:
    """A canary which exhausts its run budget cannot silently stay the default."""
    if not settings.rsi_policy_evolution:
        return None
    async with _lock, Session() as session:
        trial = await session.get(EvolutionPolicy, policy_id, with_for_update=True)
        run = await session.get(Run, run_id)
        if (not trial or trial.project != project or trial.role != "lead" or trial.status != "trial"
                or not run or run.project != project or run.status not in {"failed", "pruned", "blocked"}
                or run.cost.get("lead_policy") != policy_id
                or run.cost.get("evolution_scope") != trial.scope):
            return None
        trial.status = "rejected"
        trial.evidence = {**trial.evidence, "canary_run": run_id, "canary_accepted": False,
                          "failed_gates": failed_gates[:12]}
        await session.commit()
        return _view(trial)


async def observe(
    candidate_id: str, project: str, scope: str, *, accepted: bool, coverage_miss: bool,
    checks: list[str], baseline_approved: bool, reason: str, patch_digest: str, lead_trial: int | None = None,
) -> list[dict]:
    """Learn only from a real, distinct publish/acceptance outcome, not a trace or a chat."""
    if not settings.rsi_policy_evolution or not patch_digest or not (accepted or coverage_miss or lead_trial):
        return []
    async with _lock, Session() as session:
        run = await session.get(Run, candidate_id)
        if (not run or run.project != project or run.status != "merged"
                or not run.cost.get("published_ref") or await session.get(EvolutionSample, candidate_id)):
            return []
        if run.cost.get("evolution_scope") not in (None, scope):
            return []
        sample = EvolutionSample(run_id=candidate_id, project=project, scope=scope, facts={
            "outcome": "accepted" if accepted else "coverage_miss" if coverage_miss else "canary_rejected",
            "focused": focused(checks), "baseline_approved": baseline_approved,
            "reason": reason[:300], "lead_trial": lead_trial, "patch_digest": patch_digest,
        })
        session.add(sample)
        try:
            await session.flush()
        except IntegrityError:
            return []
        snapshots = list(await session.scalars(select(EvolutionPolicy).where(
            EvolutionPolicy.project == project, EvolutionPolicy.scope == scope
        ).order_by(EvolutionPolicy.id)))
        examples = list(await session.scalars(select(EvolutionSample).where(
            EvolutionSample.project == project, EvolutionSample.scope == scope
        ).order_by(EvolutionSample.created_at, EvolutionSample.run_id).limit(60)))
        positives = [{"run_id": x.run_id, **x.facts} for x in examples if x.facts["outcome"] == "accepted"]
        miss_by_patch = {}
        for x in examples:
            if (x.facts["outcome"] == "coverage_miss" and x.facts["baseline_approved"]
                    and x.facts.get("patch_digest")):
                miss_by_patch.setdefault(x.facts["patch_digest"], {"run_id": x.run_id, **x.facts})
        misses = list(miss_by_patch.values())
        changed = []
        # Do not reuse the discovery example to claim a replay win.
        if len(misses) >= 2 and not any(x.role == "red_team" for x in snapshots):
            score = replay(RED_RULE, positives, misses[1:])
            proposed = EvolutionPolicy(
                project=project, scope=scope, role="red_team", rule=RED_RULE,
                status="trial" if score["promote"] else "rejected",
                evidence={"discovered_on": misses[0]["run_id"], **score},
            )
            session.add(proposed)
            changed.append(proposed)
        if accepted:
            trial_red = next((x for x in snapshots if x.role == "red_team" and x.status == "trial"), None)
            if trial_red and len(misses) >= 2:
                score = replay(RED_RULE, positives, misses[1:])
                trial_red.status = "promoted" if score["promote"] else "rejected"
                trial_red.evidence = {**trial_red.evidence, **score, "positive_canary": candidate_id}
                changed.append(trial_red)
        if len(misses) >= 2 and not any(x.role == "lead" for x in snapshots):
            proposed = EvolutionPolicy(
                project=project, scope=scope, role="lead", rule=LEAD_RULE, status="trial",
                evidence={"incumbent_failures": [m["run_id"] for m in misses[:4]],
                          "criterion": "the next distinct candidate passes independent milestone acceptance"},
            )
            session.add(proposed)
            changed.append(proposed)
        if lead_trial:
            trial = next((x for x in snapshots if x.id == lead_trial and x.role == "lead" and x.status == "trial"), None)
            if trial and run.cost.get("lead_policy") == lead_trial:
                anchored = set(trial.evidence.get("incumbent_failures", []))
                if candidate_id not in anchored and len(anchored) >= 2:
                    trial.status = "promoted" if accepted and checks else "rejected"
                    trial.evidence = {**trial.evidence, "canary_run": candidate_id,
                                      "canary_accepted": accepted, "checks": checks[:12]}
                    changed.append(trial)
        await session.commit()
        return [_view(x) for x in changed]
