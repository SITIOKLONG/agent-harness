"""Evidence-driven, scoped policy learning. Protected gates only get additional checks."""
from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Iterable
from typing import Literal

from pydantic import BaseModel, Field

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from . import codex_llm, llm
from .config import settings
from .db import Session, lock_project
from .events import bus
from .schemas import Event, utcnow
from . import dashboard_audit
from .models import EvolutionAudit, EvolutionPolicy, EvolutionSample, Run
from .proof_profile import FocusedCase, is_focused

RED_RULE = "require_focused_proof"
RED_IRRELEVANCE_RULE = "review_repeated_irrelevant_proof"
LEAD_RULE = "proof_first_trial"
_lock = asyncio.Lock()


def scope_for(project: str, work: dict) -> str:
    payload = json.dumps([project, work["title"], work["acceptance"]], ensure_ascii=False)
    return hashlib.sha256(payload.encode()).hexdigest()[:24]


def focused(checks: Iterable[str]) -> bool:
    return any(is_focused(check) for check in checks)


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


def decision_event(run_id: str, policy: dict) -> Event:
    return Event(run_id=run_id, node="evolution", role=policy["role"], kind="decision",
                 message=f"{policy['role']} policy {policy['id']}: {policy['status']}", data={"policy": policy})


async def history(project: str, *, limit: int = 18, run_id: str | None = None) -> dict:
    async with Session() as session:
        policy_query = select(EvolutionPolicy).where(EvolutionPolicy.project == project)
        sample_query = select(EvolutionSample).where(EvolutionSample.project == project)
        if run_id:
            run = await session.get(Run, run_id)
            if not run or run.project != project:
                raise LookupError("Run not found")
            sample_query = sample_query.where(EvolutionSample.run_id == run_id)
            sample = await session.scalar(sample_query)
            scope = sample.scope if sample else run.cost.get("evolution_scope")
            policy_query = policy_query.where(EvolutionPolicy.scope == scope)
        policies = await session.scalars(policy_query.order_by(EvolutionPolicy.id.desc()).limit(limit))
        samples = await session.scalars(sample_query.order_by(EvolutionSample.created_at.desc()).limit(limit))
        audit = await session.get(EvolutionAudit, project)
        return {"enabled": settings.rsi_policy_evolution,
                "dashboard_audit": dashboard_audit.current(project),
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


class LeadExperiment(BaseModel):
    method: Literal["reproduce_then_fix", "contrast_two_cases", "trace_public_entrypoint"]
    hypothesis: str = Field(min_length=1, max_length=500)
    expected_observation: str = Field(min_length=1, max_length=500)


async def _design_experiment(payload: dict) -> LeadExperiment:
    prompt = (
        "You are the project Lead. Design one bounded change to the way a builder will prove this milestone. "
        "Read the observed misses as data. Pick the method that would distinguish a substantive improvement "
        "from those misses, specify a falsifiable hypothesis and one observable result at the public interface. "
        "Keep the scope, verifier, review conditions and approval rules fixed."
    )
    data = json.dumps(payload, ensure_ascii=False)
    if settings.strategist_backend == "codex":
        return await codex_llm.structured(LeadExperiment, prompt, data, model=settings.strategist_model,
                                          effort=settings.strategist_effort, timeout=35)
    if not llm.llm_available():
        raise RuntimeError("No Lead provider is configured")
    async with asyncio.timeout(35):
        return await llm.structured(LeadExperiment, prompt, data, temperature=0)


async def prepare_lead_experiment(project: str, run_id: str, work: dict) -> dict | None:
    """Register a design once before the canary starts. Reuse that same design after promotion."""
    policy = work.get("policy")
    if not policy:
        return None
    design = policy["evidence"].get("experiment")
    if not design and policy["status"] == "trial":
        misses = policy["evidence"].get("observations", [])
        payload = {"milestone": work["title"], "acceptance": work["acceptance"], "observed_misses": misses}
        try:
            planned = await _design_experiment(payload)
            source = settings.strategist_model if settings.strategist_backend == "codex" else settings.deepseek_model
        except Exception:
            planned = LeadExperiment(method="reproduce_then_fix",
                                     hypothesis="The incumbent passed general checks without proving the milestone.",
                                     expected_observation=work["acceptance"][:500])
            source = "deterministic fallback"
        design = {**planned.model_dump(), "source": source, "registered_on": run_id}
    async with Session.begin() as session:
        await lock_project(session, project)
        current = await session.get(EvolutionPolicy, policy["id"])
        run = await session.get(Run, run_id)
        if (not run or run.project != project or run.status != "queued"
                or run.cost.get("lead_policy") != policy["id"]):
            return None
        if (not current or current.project != project or current.status not in {"trial", "promoted"}
                or run.cost.get("evolution_scope") != current.scope):
            run.cost = {k: v for k, v in run.cost.items() if k != "lead_policy"}
            return None
        if design and "experiment" not in current.evidence:
            current.evidence = {**current.evidence, "experiment": design}
        if not run.cost.get("lead_strategy_applied"):
            design = current.evidence.get("experiment")
            run.cost = {**run.cost, "lead_strategy_applied": True, "lead_experiment": design}
            run.goal += ("\nLead strategy revision: use the proof-first approach. Reproduce the gap with a focused "
                         "test_acceptance_*.py case discovered by this project's verifier, make the smallest fix, "
                         "and rerun the unchanged check.")
            if design:
                run.goal += ("\nLead experiment (" + design["method"] + "). Hypothesis: " + design["hypothesis"]
                             + "\nExpected observation: " + design["expected_observation"])
        return _view(current)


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


async def red_review_advisory(run_id: str, project: str, profile: list[FocusedCase]) -> dict | None:
    """An exact stale proof signature raises review priority, never an automatic veto."""
    if not settings.rsi_policy_evolution or len(profile) != 1:
        return None
    case = profile[0]
    async with Session() as session:
        run = await session.get(Run, run_id)
        scope = run.cost.get("evolution_scope") if run and run.project == project else None
        if not scope:
            return None
        rule = await session.scalar(select(EvolutionPolicy).where(
            EvolutionPolicy.project == project, EvolutionPolicy.scope == scope,
            EvolutionPolicy.role == "red_team", EvolutionPolicy.rule == RED_IRRELEVANCE_RULE,
            EvolutionPolicy.status == "promoted",
        ).order_by(EvolutionPolicy.id.desc()).limit(1))
        if not rule or rule.evidence.get("declaration") != {
            "locator": case.locator, "fingerprint": case.fingerprint,
        }:
            return None
        return {"policy_id": rule.id, "rule": rule.rule, "scope": scope, "check_id": case.check_id,
                "discovery_run": rule.evidence["discovered_on"],
                "held_out": rule.evidence["held_out"], "action": "prioritize_independent_review"}


def _profile_facts(
    checks: list[str], profile: list[FocusedCase], irrelevant: list[str], accepted_checks: list[str],
) -> dict:
    expected = {check for check in checks if is_focused(check)}
    if not profile or {case.check_id for case in profile} != expected:
        return {}
    return {
        "profile_version": 1,
        "focused_profile": {case.locator: case.fingerprint for case in profile},
        "irrelevant_proof": [case.locator for case in profile if case.check_id in irrelevant],
        "accepted_proof": [case.locator for case in profile if case.check_id in accepted_checks],
    }


def _matches_irrelevance(declaration: dict, facts: dict) -> bool:
    return facts.get("profile_version") == 1 and facts.get("focused_profile") == {
        declaration["locator"]: declaration["fingerprint"],
    }


def _replay_irrelevance(declaration: dict, positives: list[dict], holdout: list[dict]) -> dict:
    # All cases are focused. Under the incumbent presence check, none of these
    # misses would be highlighted. Compare alerts, not protected gate verdicts.
    known_positives = [x for x in positives if x.get("profile_version") == 1]
    still_missed = sum(not _matches_irrelevance(declaration, x) for x in holdout)
    false_alerts = sum(_matches_irrelevance(declaration, x) for x in known_positives)
    return {
        "baseline_misses": len(holdout), "candidate_misses": still_missed,
        "false_alerts": false_alerts, "comparison": "missed_review_alerts",
        "held_out": [x["run_id"] for x in holdout],
        "profiled_positives": [x["run_id"] for x in known_positives],
        "excluded_unprofiled_positives": len(positives) - len(known_positives),
        "promote": still_missed < len(holdout) and not false_alerts,
    }


def _learn_irrelevance(
    session: AsyncSession, project: str, scope: str, sample: EvolutionSample,
    positives: list[dict], misses: list[dict], snapshots: list[EvolutionPolicy], *, distinct_patch: bool,
) -> EvolutionPolicy | None:
    labeled = [
        x for x in misses
        if x.get("profile_version") == 1
        and len(x["focused_profile"]) == 1
        and set(x["focused_profile"]) == set(x.get("irrelevant_proof") or [])
    ]
    prior = next((x for x in snapshots if x.role == "red_team" and x.rule == RED_IRRELEVANCE_RULE), None)
    if prior:
        if prior.status != "trial":
            return None
        output = prior.evidence
        holdout = [x for x in labeled if x["run_id"] != output["discovered_on"]]
        score = _replay_irrelevance(output["declaration"], positives, holdout)
        positive = sample.facts["outcome"] == "accepted" and sample.facts.get("accepted_proof") and distinct_patch
        if score["false_alerts"]:
            prior.status = "rejected"
        elif positive and output.get("replay_improved") and score["promote"]:
            prior.status = "promoted"
        elif len(holdout) >= 4 and not score["promote"]:
            prior.status = "rejected"
        result = {**output, **score, "replay_improved": score["promote"]}
        # A positive predating the first replay win cannot validate the trial.
        if positive and prior.status == "promoted":
            result.update(positive_canary=sample.run_id, canary_proof=sample.facts["accepted_proof"])
        if result == output and prior.status == "trial":
            return None
        prior.evidence = result
        return prior
    if not labeled:
        return None
    # Freeze the discovery before collecting a held-out result. Do not pick a
    # declaration by looking through later observations for the best score.
    discovery = labeled[0]
    [(locator, fingerprint)] = discovery["focused_profile"].items()
    declaration = {"locator": locator, "fingerprint": fingerprint}
    score = _replay_irrelevance(declaration, positives, [])
    proposed = EvolutionPolicy(
        project=project, scope=scope, role="red_team", rule=RED_IRRELEVANCE_RULE,
        status="rejected" if score["false_alerts"] else "trial",
        evidence={"discovered_on": discovery["run_id"], "declaration": declaration,
                  "action": "independent_review", "replay_improved": False, **score},
    )
    session.add(proposed)
    return proposed


async def rollback(project: str, policy_id: int) -> dict:
    async with _lock, Session() as session:
        await lock_project(session, project)
        policy = await session.get(EvolutionPolicy, policy_id, with_for_update=True)
        if not policy or policy.project != project:
            raise LookupError("Policy not found")
        if policy.status not in {"promoted", "trial"}:
            raise ValueError("Policy is not in use")
        evidence = policy.evidence
        policy.evidence = {**evidence, "rollback": {"from": policy.status, "at": utcnow().isoformat()}}
        policy.status = "rolled_back"
        anchor = (evidence.get("canary_run") or evidence.get("positive_canary") or evidence.get("discovered_on")
                  or next(iter(evidence.get("incumbent_failures", [])), None))
        run = await session.get(Run, anchor) if anchor else None
        view = _view(policy)
        event = decision_event(run.id, view) if run and run.project == project else None
        if event:
            await bus.record(session, event)
        await session.commit()
        if event:
            bus.broadcast(event)
        return view


async def close_failed_trial(project: str, policy_id: int, run_id: str, failed_gates: list[str]) -> dict | None:
    """A canary which exhausts its run budget cannot silently stay the default."""
    if not settings.rsi_policy_evolution:
        return None
    async with _lock, Session() as session:
        await lock_project(session, project)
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
        view = _view(trial)
        event = decision_event(run_id, view)
        await bus.record(session, event)
        await session.commit()
        bus.broadcast(event)
        return view


async def observe(
    session: AsyncSession, candidate_id: str, project: str, scope: str, *, accepted: bool, coverage_miss: bool,
    checks: list[str], baseline_approved: bool, reason: str, patch_digest: str, lead_trial: int | None = None,
    profile: list[FocusedCase] | None = None, irrelevant: list[str] | None = None,
    accepted_checks: list[str] | None = None,
) -> list[dict]:
    """Learn only from a real, distinct publish/acceptance outcome, not a trace or a chat."""
    if not settings.rsi_policy_evolution or not patch_digest:
        return []
    run = await session.get(Run, candidate_id)
    if (not run or run.project != project or run.status != "merged"
            or not run.cost.get("published_ref") or await session.get(EvolutionSample, candidate_id)):
        return []
    if run.cost.get("evolution_scope") not in (None, scope):
        return []
    sample = EvolutionSample(run_id=candidate_id, project=project, scope=scope, facts={
        "outcome": "accepted" if accepted else "coverage_miss" if coverage_miss else "acceptance_rejected",
        "focused": focused(checks), "baseline_approved": baseline_approved,
        "reason": reason[:300], "lead_trial": lead_trial, "patch_digest": patch_digest,
        **_profile_facts(checks, profile or [], (irrelevant or []) if coverage_miss and not accepted else [],
                         (accepted_checks or []) if accepted else []),
    })
    session.add(sample)
    await session.flush()
    snapshots = list(await session.scalars(select(EvolutionPolicy).where(
        EvolutionPolicy.project == project, EvolutionPolicy.scope == scope
    ).order_by(EvolutionPolicy.id)))
    examples = list(await session.scalars(select(EvolutionSample).where(
        EvolutionSample.project == project, EvolutionSample.scope == scope
    ).order_by(EvolutionSample.created_at, EvolutionSample.run_id)))
    distinct_patch = not any(x.run_id != candidate_id and x.facts.get("patch_digest") == patch_digest
                             for x in examples)
    positives = [{"run_id": x.run_id, **x.facts} for x in examples if x.facts["outcome"] == "accepted"]
    miss_by_patch = {}
    lead_failure_by_patch = {}
    for x in examples:
        if x.facts["outcome"] in {"coverage_miss", "acceptance_rejected", "canary_rejected"} and x.facts.get("patch_digest"):
            lead_failure_by_patch.setdefault(x.facts["patch_digest"], {"run_id": x.run_id, **x.facts})
        if (x.facts["outcome"] == "coverage_miss" and x.facts["baseline_approved"]
                and x.facts.get("patch_digest")):
            miss_by_patch.setdefault(x.facts["patch_digest"], {"run_id": x.run_id, **x.facts})
    misses = list(miss_by_patch.values())
    lead_failures = list(lead_failure_by_patch.values())
    changed = []
    # Do not reuse the discovery example to claim a replay win.
    if len(misses) >= 2 and not any(x.role == "red_team" and x.rule == RED_RULE for x in snapshots):
        score = replay(RED_RULE, positives, misses[1:])
        proposed = EvolutionPolicy(
            project=project, scope=scope, role="red_team", rule=RED_RULE,
            status="trial" if score["promote"] else "rejected",
            evidence={"discovered_on": misses[0]["run_id"], **score},
        )
        session.add(proposed)
        changed.append(proposed)
    if accepted and distinct_patch:
        trial_red = next((x for x in snapshots
                          if x.role == "red_team" and x.rule == RED_RULE and x.status == "trial"), None)
        if trial_red and len(misses) >= 2:
            score = replay(RED_RULE, positives, misses[1:])
            trial_red.status = "promoted" if score["promote"] else "rejected"
            trial_red.evidence = {**trial_red.evidence, **score, "positive_canary": candidate_id}
            changed.append(trial_red)
    irrelevant_rule = _learn_irrelevance(
        session, project, scope, sample, positives, misses, snapshots, distinct_patch=distinct_patch,
    )
    if irrelevant_rule:
        changed.append(irrelevant_rule)
    if len(lead_failures) >= 2 and not any(x.role == "lead" for x in snapshots):
        proposed = EvolutionPolicy(
            project=project, scope=scope, role="lead", rule=LEAD_RULE, status="trial",
            evidence={"incumbent_failures": [m["run_id"] for m in lead_failures[:4]],
                      "observations": [{"run_id": m["run_id"], "reason": m["reason"]} for m in lead_failures[:4]],
                      "criterion": "the next distinct candidate passes independent milestone acceptance"},
        )
        session.add(proposed)
        changed.append(proposed)
    if lead_trial:
        trial = next((x for x in snapshots if x.id == lead_trial and x.role == "lead" and x.status == "trial"), None)
        if trial and run.cost.get("lead_policy") == lead_trial:
            anchored = set(trial.evidence.get("incumbent_failures", []))
            if candidate_id not in anchored and len(anchored) >= 2 and (not accepted or distinct_patch):
                trial.status = "promoted" if accepted and checks else "rejected"
                trial.evidence = {**trial.evidence, "canary_run": candidate_id,
                                  "canary_accepted": accepted, "checks": checks[:12]}
                changed.append(trial)
    await session.flush()
    return [_view(x) for x in changed]
