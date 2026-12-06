from __future__ import annotations

import asyncio
import json
import logging
from contextlib import AsyncExitStack
from pathlib import Path

from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from sqlalchemy import update

from . import (
    benchmark,
    cooperative,
    desk,
    repair_memory,
    research_round,
    rsi_strategy,
    selection_checks,
    self_review,
)
from .agents import pool
from .config import settings
from .db import Session
from .deployment_control import admit
from .events import bus
from .messages import handoff
from .models import Run
from .profiles import load_manifest
from .roles import publisher, red_team, strategist, writer
from .schemas import CooperativePlan, Manifest, Metrics, RedVerdict, TaskSpec
from .search import backtrack, starting_ref
from .state import SwarmState
from .store import (
    add_node,
    add_verdict,
    finish_node,
    get_run,
    recent_runs,
    update_run,
)
from .tools import coding, guard, verify, worktree

log = logging.getLogger(__name__)

_saver = None
_saver_key: tuple[str, str] | None = None
_exit = AsyncExitStack()

# Five adversarial lenses; the first N are used for N red-team slots.
RED_LENSES = [
    "metric-gaming",
    "held-out-leakage",
    "physics-invariants",
    "reproducibility",
    "scope-protected",
]


async def init_checkpointer():
    global _saver, _saver_key
    key = (settings.checkpointer, settings.checkpointer_url)
    if _saver is not None and _saver_key == key:
        return _saver
    if _saver is not None:
        await close_checkpointer()
    if settings.checkpointer not in {"memory", "sqlite", "postgres"}:
        raise ValueError("Unsupported checkpointer; choose memory, sqlite or postgres")
    try:
        if settings.checkpointer == "sqlite":
            from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

            cm = AsyncSqliteSaver.from_conn_string(settings.checkpointer_url)
            _saver = await _exit.enter_async_context(cm)
        elif settings.checkpointer == "postgres":
            from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

            cm = AsyncPostgresSaver.from_conn_string(settings.checkpointer_url)
            _saver = await _exit.enter_async_context(cm)
            await _saver.setup()
    except Exception as exc:
        await _exit.aclose()
        _saver = None
        raise RuntimeError(f"Configured {settings.checkpointer} checkpointer could not start") from exc

    if _saver is None:
        from langgraph.checkpoint.memory import MemorySaver

        _saver = MemorySaver()
    _saver_key = key
    return _saver


async def close_checkpointer() -> None:
    global _saver, _saver_key
    await _exit.aclose()
    _saver = None
    _saver_key = None


def _metric(state: dict, key: str) -> Metrics:
    return Metrics(**(state.get(key) or {}))


def build_graph(manifest: Manifest, run_id: str, *, resume_desk=False):
    saver = _saver
    if saver is None:
        if settings.checkpointer != "memory":
            raise RuntimeError("Configured persistent checkpointer was not initialized")
        from langgraph.checkpoint.memory import MemorySaver

        saver = MemorySaver()

    g = StateGraph(SwarmState)

    async def emit(node: str = "", role: str = "", kind: str = "message", message: str = "", data=None):
        await bus.publish(
            run_id, node=node, role=role, kind=kind, message=message, data=data or {}
        )

    async def begin(name: str, role: str, wt: str | None = None) -> str:
        nid = await add_node(run_id, name, role, wt)
        await emit(node=name, role=role, kind="status", message=f"{name} started")
        return nid

    async def end(nid: str, name: str, role: str, status: str, **kw) -> None:
        await finish_node(nid, status, **kw)
        await emit(
            node=name,
            role=role,
            kind="status",
            message=f"{name} {status}",
            data={"score": kw.get("score")},
        )

    async def dispatch(state: SwarmState):
        node = "lead:dispatch"
        slot = await pool.acquire("lead", run_id, node, model="policy:project-dispatch", project=manifest.name)
        outcome = "failed"
        try:
            nid = await begin(node, "lead")
            challenger = manifest.workflow != "software" and manifest.second_strategist and manifest.builder_mode == "competitive"
            assignment = {
                "project": manifest.name, "base_ref": state.get("base_ref"),
                "goal": state.get("goal", ""), "mode": manifest.builder_mode, "challenger": challenger,
                "from_slot": slot.name, "from_agent_id": slot.agent_id,
            }
            if state.get("repair_memory"):
                assignment["repair_memory"] = state["repair_memory"]
            if not manifest.enabled:
                detail = "Project disabled. Its Lead stopped dispatch before assigning a strategist."
                await end(nid, node, "lead", "blocked", detail=detail, metrics=assignment)
                return {"status": "blocked", "error": detail}
            detail = ("Dispatch two independent strategies." if challenger else "Dispatch one strategy.")
            if state.get("backtracked_from"):
                detail += f" Carry forward the evidence from {state['backtracked_from']}."
            if assignment.get("repair_memory"):
                detail += " Prior milestone evidence: " + ", ".join(n["run"] for n in assignment["repair_memory"])
            await emit(node, "lead", "decision", detail, assignment)
            await end(nid, node, "lead", "done", detail=detail, metrics=assignment)
            outcome = "done"
            return {"lead_assignment": assignment}
        finally:
            await pool.release(slot, outcome)

    async def software_call(actor, schema, node, instruction, payload, *, sender=None):
        role, model = {
            "Lead": ("lead", f"deepseek:{settings.lead_model}"),
            "Advisor": ("strategist", "codex:gpt-6.2-astra"),
            "Reviewer": ("red_team", "codex:gpt-6.2-astra"),
        }[actor]
        slot = await pool.acquire(role, run_id, node, model=model, project=manifest.name)
        outcome = "failed"
        nid = None
        try:
            nid = await begin(node, role)
            if sender:
                await handoff(
                    run_id,
                    sender["node"],
                    node,
                    "work_order",
                    sender["summary"],
                    from_slot=sender.get("slot"),
                    from_agent_id=sender.get("agent_id"),
                    to_slot=slot.name,
                    to_agent_id=slot.agent_id,
                )
            result = await research_round.model(
                "Lead" if actor == "Lead" else "Astra", schema, instruction, payload
            )
            summary = result.model_dump_json()
            await end(nid, node, role, "done", detail=summary)
            await emit(node, role, "decision", summary, {"model": model, "slot": slot.name})
            outcome = "done"
            return result, {
                "node": node,
                "slot": slot.name,
                "agent_id": slot.agent_id,
                "summary": summary,
            }
        except BaseException as exc:
            if nid:
                await end(nid, node, role, "failed", detail=str(exc))
            raise
        finally:
            await pool.release(slot, outcome)

    async def software_plan(state):
        facts = {
            "recent_runs": (await recent_runs(manifest.name))[:8],
            "project": manifest.name,
            "goal": state.get("goal"),
            "parent": state.get("base_ref"),
            "allow": manifest.allow,
            "protected": manifest.protected,
            "deny": manifest.deny,
            "invariants": manifest.invariants,
            "steering": state.get("steering", ""),
            "prior_attempts": state.get("repair_memory", []),
            "backtrack": state.get("search_feedback", ""),
        }
        facts["benchmark"] = (
            manifest.paired_benchmark.model_dump() if manifest.paired_benchmark else None
        )
        assignment = state.get("lead_assignment") or {}
        origin = {
            "node": "lead:dispatch",
            "summary": state.get("goal", ""),
            "slot": assignment.get("from_slot"),
            "agent_id": assignment.get("from_agent_id"),
        }
        advice, sender = await software_call(
            "Advisor",
            research_round.Advice,
            "strategize",
            "Read the scoped evidence. Diagnose the failure, propose one falsifiable change and a cheap probe.",
            facts,
            sender=origin,
        )
        schema = CooperativePlan if manifest.builder_mode == "cooperative" else TaskSpec
        review = None
        for _ in range(2):
            spec, lead = await software_call(
                "Lead",
                schema,
                "lead:matrix",
                "Lock a single-factor work order against the pinned unchanged parent. Include a concrete "
                "acceptance check and guardrails. For cooperative work, assign exact non-overlapping files and dependencies.",
                {
                    **facts,
                    "diagnosis": advice.model_dump(),
                    "review": review.model_dump() if review else None,
                },
                sender=sender,
            )
            spec = spec.model_copy(update={"goal": state.get("goal", "")})
            review, sender = await software_call(
                "Reviewer",
                research_round.Review,
                "red_team:preflight",
                "Check scope, single-factor attribution, baseline and whether the proposed acceptance check proves the goal.",
                {**facts, "work_order": spec.model_dump()},
                sender=lead,
            )
            if review.approved:
                await handoff(
                    run_id,
                    sender["node"],
                    lead["node"],
                    "approved_specification",
                    review.reason,
                    from_slot=sender["slot"],
                    from_agent_id=sender["agent_id"],
                    to_slot=lead["slot"],
                    to_agent_id=lead["agent_id"],
                )
                return {
                    "task_spec": spec.model_dump(),
                    "plans": [{**lead, "spec": spec.model_dump()}],
                    "attempt": 0,
                }
        return {"status": "blocked", "error": review.reason}

    async def strategize(state: SwarmState):
        if manifest.workflow == "software":
            return await software_plan(state)
        history = await recent_runs(manifest.name)
        feedback = state.get("search_feedback", "")

        async def plan(alternative: bool):
            name = "strategize:challenger" if alternative else "strategize"
            model = "codex:gpt-6.2-sol(high)" if alternative else (
                f"codex:{settings.strategist_model}" if settings.strategist_backend == "codex"
                else f"deepseek:{settings.deepseek_model}"
            )
            slot = await pool.acquire("strategist", run_id, name, model=model)
            slot_name = slot.name
            nid = await begin(name, "strategist")
            outcome = "failed"
            try:
                assignment = state.get("lead_assignment") or {}
                if assignment:
                    await handoff(run_id, "lead:dispatch", name, "project_assignment",
                                  assignment["goal"] or "Plan the next project improvement.",
                                  from_slot=assignment["from_slot"], from_agent_id=assignment["from_agent_id"],
                                  to_slot=slot_name, to_agent_id=slot.agent_id)
                if feedback:
                    await handoff(run_id, f"{state['backtracked_from']}/prune", name,
                                  "backtrack_feedback", feedback, to_slot=slot_name,
                                  to_agent_id=slot.agent_id)
                spec = await strategist.strategize(
                    state.get("goal", ""), history, state.get("steering", ""), manifest,
                    search_feedback=feedback, alternative=alternative,
                    repair_brief=repair_memory.brief(state.get("repair_memory", [])),
                )
                if state.get("goal"):
                    spec = spec.model_copy(update={"goal": state["goal"]})
                await end(nid, name, "strategist", "done", detail=spec.summary)
                await emit(node=name, role="strategist", message=spec.summary or spec.goal,
                           data={**spec.model_dump(), "slot": slot_name, "model": model})
                outcome = "done"
                return {"spec": spec.model_dump(), "slot": slot_name, "node": name,
                        "agent_id": slot.agent_id}
            except Exception as exc:
                await end(nid, name, "strategist", "failed", detail=str(exc)[:1000])
                if not alternative:
                    raise
                return None
            finally:
                await pool.release(slot, outcome)

        decision = state.get("lead_assignment") or {}
        challenger = decision.get("challenger", manifest.second_strategist and manifest.builder_mode == "competitive")
        plans = await asyncio.gather(plan(False), plan(True)) if challenger else [await plan(False)]
        planned = [item for item in plans if item]
        return {"task_spec": planned[0]["spec"], "plans": planned, "attempt": 0}

    async def build(state: SwarmState):
        attempt = state.get("attempt", 0)
        plans = state.get("plans") or [{"spec": state.get("task_spec") or {}, "node": "strategize"}]
        n = max(1, settings.builder_slots)

        async def one(i: int):
            plan = plans[i % len(plans)]
            spec = TaskSpec(**plan["spec"])
            if memory := repair_memory.brief(state.get("repair_memory", [])):
                spec = spec.model_copy(update={"hints": [*spec.hints, memory]})
            name = f"build#{attempt}.{i}"
            slot = await pool.acquire("builder", run_id, name, model="codex:gpt-6.2-sol" if manifest.workflow == "software" else coding.builder_backend(i))
            nid = ""
            wt = None
            outcome = "failed"
            try:
                wt = await worktree.create(
                    manifest, run_id, suffix=f"-{attempt}-{i}", base_ref=state.get("base_ref")
                )
                nid = await begin(name, "builder", wt.path)
                before = guard.snapshot(wt.path)
                await handoff(
                    run_id, plan["node"], name, "task_spec", spec.summary or spec.goal,
                    from_slot=plan.get("slot"), to_slot=slot.name,
                    from_agent_id=plan.get("agent_id"), to_agent_id=slot.agent_id,
                )
                if state.get("error"):
                    await handoff(run_id, "verify:smoke", name, "retry_feedback",
                                  state["error"], to_slot=slot.name, to_agent_id=slot.agent_id)
                result = await coding.build(
                    manifest, wt, spec, state.get("error"), run_id, attempt, variant=i
                )
                after = guard.snapshot(wt.path)
                guard.check(
                    before,
                    after,
                    allow=manifest.allow,
                    deny=manifest.deny,
                    protected=manifest.protected,
                )
                if wt.base_ref and await worktree.resolve_commit(wt.path) != wt.base_ref:
                    raise guard.GuardError("Builder changed HEAD instead of submitting worktree changes")
                diff = await worktree.diff(wt)
                changed = await worktree.changed_files(wt)
                guard.check({}, dict.fromkeys(changed, "changed"),
                            allow=manifest.allow, deny=manifest.deny, protected=manifest.protected)
                if not changed or not diff.strip():
                    raise ValueError("Builder produced no substantive candidate")
                await end(nid, name, "builder", "done", diff=diff, detail=result.summary)
                await emit(
                    node=name,
                    role="builder",
                    kind="diff",
                    message=f"candidate {i}: {len(changed)} file(s)",
                    data={"candidate": i, "files": changed, "slot": slot.name},
                )
                outcome = "done"
                return {
                    "index": i,
                    "worktree": wt.path,
                    "diff": diff,
                    "changed": changed,
                    "slot": slot.name,
                    "agent_id": slot.agent_id,
                    "node_id": nid,
                    "summary": result.summary,
                }
            except guard.GuardError as exc:
                if not nid:
                    nid = await begin(name, "builder")
                await end(nid, name, "builder", "blocked", detail=str(exc))
                await emit(
                    node=name,
                    role="builder",
                    kind="error",
                    message=f"candidate {i} guard: {exc}",
                    data={"candidate": i, "slot": slot.name},
                )
                outcome = "blocked"
                return {
                    "index": i,
                    "worktree": "",
                    "error": str(exc),
                    "blocked": True,
                    "slot": slot.name,
                    "node_id": nid,
                }
            except Exception as exc:
                if not nid:
                    nid = await begin(name, "builder")
                await end(nid, name, "builder", "failed", detail=str(exc))
                await emit(
                    node=name,
                    role="builder",
                    kind="error",
                    message=f"candidate {i} failed: {exc}",
                    data={"candidate": i, "slot": slot.name},
                )
                return {
                    "index": i,
                    "worktree": "",
                    "error": str(exc),
                    "infrastructure": isinstance(exc, (coding.BuilderUnavailable, OSError)),
                    "slot": slot.name,
                    "node_id": nid,
                }
            finally:
                try:
                    if wt and outcome != "done":
                        await worktree.remove(wt)
                finally:
                    await pool.release(slot, outcome)

        candidates = await asyncio.gather(*(one(i) for i in range(n)))
        ok = [c for c in candidates if not c.get("error")]
        if not ok:
            await emit(node="build", role="builder", kind="status",
                       message="blocked: all builder candidates failed")
        return {
            "candidates": list(candidates),
            "status": ("built" if ok else "blocked" if all(c.get("blocked") for c in candidates)
                       else "builder_unavailable" if all(c.get("infrastructure") for c in candidates)
                       else "build_failed"),
            "failure_stage": "build",
            "error": None if ok else "; ".join(str(c.get("error") or "builder failed") for c in candidates)[:1000],
        }

    def route_build(state: SwarmState) -> str:
        if state.get("status") == "built":
            return "verify"
        if state.get("status") == "build_failed" and state.get("attempt", 0) < settings.max_attempts:
            return "retry"
        return "end"

    async def run_gate(tier: str, path: str, attempt: int, *, candidate=None, commit=None):
        if commit and not await cooperative.matches_commit(path, commit):
            return Metrics(passed=False, error="worktree differs from the candidate commit")
        if candidate is None:
            m = await verify.run(manifest, tier, run_id, path, attempt)
        else:
            m = await verify.run(manifest, tier, run_id, path, attempt, candidate=candidate)
        if commit and not await cooperative.matches_commit(path, commit):
            return Metrics(passed=False, error="worktree changed during verification")
        return m

    async def smoke_candidate(c: dict, attempt: int):
        if c.get("error"):
            return {**c, "passed": False, "score": None, "metrics": {}}
        name = f"verify:smoke#{attempt}.{c['index']}"
        nid = await begin(name, "verifier", c.get("worktree"))
        await handoff(run_id, c.get("source") or f"build#{attempt}.{c['index']}", name,
                      "candidate", c.get("summary", ""), from_slot=c.get("slot"),
                      from_agent_id=c.get("agent_id"), work_item=c.get("work_item"))
        try:
            m = await run_gate("smoke", c["worktree"], attempt,
                               candidate=c["index"], commit=c.get("commit"))
        except Exception as exc:
            if not c.get("work_item"):
                raise
            m = Metrics(passed=False, error=str(exc)[:1000])
        await end(
            nid,
            name,
            "verifier",
            "done" if m.passed else "failed",
            metrics=m.model_dump(),
            score=m.score,
            detail=m.error or "",
        )
        await emit(
            node=name,
            role="verifier",
            kind="metric",
            message=f"candidate {c['index']}: {'pass' if m.passed else 'fail'} score={m.score}",
            data={"candidate": c["index"], **m.model_dump(),
                  **({"item": c["work_item"]["id"], "commit": c["commit"],
                      "generation": c["work_item"]["generation"], "files": c["changed"]}
                     if c.get("work_item") else {})},
        )
        return {**c, "metrics": m.model_dump(), "score": m.score, "passed": m.passed}

    async def choose_tied(state: SwarmState, tied: list[dict]) -> tuple[dict, str, str | None]:
        """A host test may break a smoke tie, never take the place of normal gates."""
        if len(tied) == 1 or not settings.work_checks_dir:
            return tied[0], "smoke_ok", None
        fallback = tied[0], "smoke_ok", None
        try:
            contract = await selection_checks.contract_for(manifest, run_id, state.get("base_ref"))
        except selection_checks.Unavailable as exc:
            await emit(node="verify:selection", role="verifier", kind="error", message=str(exc))
            return {}, "selection_unavailable", str(exc)
        if contract is None:
            return fallback
        attempt = state.get("attempt", 0)
        contract_data = contract.summary()
        baseline = None
        parent_node = "verify:select-parent"
        nid = await begin(parent_node, "verifier")
        try:
            baseline = await worktree.create(
                manifest, run_id, suffix=f"-selection-base-{attempt}", base_ref=contract.base_ref,
            )
            parent = await selection_checks.probe(contract, baseline.path)
        except (OSError, RuntimeError, TimeoutError):
            parent = selection_checks.Probe("unavailable", "Could not construct the pinned comparator baseline")
        finally:
            if baseline:
                await worktree.remove(baseline)
        parent_valid = parent.state == "assertion_failed"
        await end(nid, parent_node, "verifier", "done" if parent_valid else "failed",
                  metrics={**contract_data, **parent.data()}, detail=parent.reason)
        await emit(node=parent_node, role="verifier", kind="metric",
                   message="Pinned parent failed comparator assertion as expected" if parent_valid
                   else "Operator comparator did not establish a failing pinned-parent assertion",
                   data={**contract_data, **parent.data()})
        if not parent_valid:
            return {}, "selection_unavailable", "Operator comparator did not establish a failing pinned-parent assertion"

        async def compare(candidate: dict):
            name = f"verify:select#{attempt}.{candidate['index']}"
            path = Path(candidate["worktree"]).resolve()
            allowed = Path(settings.runs_dir).resolve() / run_id
            nid = await begin(name, "verifier", candidate["worktree"])
            if path.parent != allowed:
                result = selection_checks.Probe("unavailable", "Candidate worktree is outside this run")
            else:
                result = await selection_checks.probe(contract, str(path))
            proof = {**contract_data, **result.data(), "candidate": candidate["index"]}
            await end(nid, name, "verifier", "done" if result.state == "passed" else "failed",
                      metrics=proof, detail=result.reason)
            await emit(node=name, role="verifier", kind="metric",
                       message=f"Candidate {candidate['index']} selection: {result.state}", data=proof)
            return candidate, result

        checks = await asyncio.gather(*(compare(c) for c in tied))
        if any(result.state == "unavailable" for _, result in checks):
            return {}, "selection_unavailable", "An operator candidate selection check was unavailable"
        winning = [candidate for candidate, result in checks if result.state == "passed"]
        if not winning:
            return {}, "selection_failed", "No smoke-tied candidate satisfied the scoped operator assertion"
        return winning[0], "smoke_ok", None

    async def verify_smoke(state: SwarmState):
        attempt = state.get("attempt", 0)
        candidates = state.get("candidates", [])

        results = await asyncio.gather(*(smoke_candidate(c, attempt) for c in candidates)) if candidates else []
        passed = [c for c in results if c.get("passed") and c.get("score") is not None]
        winner: dict = {}
        status, selection_error = "smoke_fail", None
        if passed:
            top = (max if manifest.score == "max" else min)(c["score"] for c in passed)
            tied = [c for c in passed if c["score"] == top]
            winner, status, selection_error = await choose_tied(state, tied)

        for c in results:
            keep = bool(winner) and c.get("index") == winner.get("index")
            if c.get("worktree") and not keep:
                try:
                    await worktree.remove(
                        worktree.Worktree(
                            path=c["worktree"],
                            repo=manifest.repo or "",
                            mode=manifest.worktree,
                        )
                    )
                except Exception:
                    pass

        await emit(
            node="verify:smoke",
            role="orchestrator",
            kind="status",
            message=(
                f"winner: candidate {winner.get('index')} score={winner.get('score')}"
                if winner
                else selection_error or "no candidate passed smoke"
            ),
            data={"winner": winner.get("index"), "candidates": len(results)},
        )
        return {
            "candidates": results,
            "winner": winner,
            "m_smoke": winner.get("metrics", {}),
            "status": status,
            "failure_stage": "selection" if selection_error else "smoke",
            "error": None if winner else selection_error or "; ".join(
                str((c.get("metrics") or {}).get("error") or c.get("error") or "smoke gate failed")
                for c in results
            )[:1000],
        }

    def route_smoke(state: SwarmState) -> str:
        if state.get("winner"):
            return "medium"
        if state.get("status") == "selection_unavailable":
            return "end"
        if state.get("attempt", 0) < settings.max_attempts:
            return "retry"
        return "giveup"

    async def cooperate(state: SwarmState):
        result = await cooperative.run(
            manifest, run_id, state, begin=begin, end=end, smoke=smoke_candidate,
            resume=resume_desk,
        )
        if result.get("status") == "blocked":
            await emit(node="cooperate", role="builder", kind="status",
                       message=f"blocked: {result['error']}")
        return result

    async def debug(state: SwarmState):
        winner_path = (state.get("winner") or {}).get("worktree")
        if winner_path:
            await worktree.remove(worktree.Worktree(
                path=winner_path, repo=manifest.repo or "", mode=manifest.worktree
            ))
        attempt = state.get("attempt", 0) + 1
        await emit(
            node="debug",
            role="builder",
            kind="message",
            message=f"retry {attempt}/{settings.max_attempts}",
            data={"error": (state.get("error") or "")[:1000]},
        )
        return {"attempt": attempt, "winner": {}, "candidates": []}

    async def paired_check(state: SwarmState, tier: str, m: Metrics) -> tuple[Metrics, dict, Metrics | None]:
        software_parent = manifest.workflow == "software" and manifest.worktree == "git"
        if not (manifest.paired_benchmark or software_parent) or not m.passed:
            return m, {}, None
        base = state.get("base_ref")
        if not base:
            return m.model_copy(update={"passed": False, "error": "No pinned Git parent for comparison"}), {}, None
        name = f"baseline:{tier}"
        nid = await begin(name, "verifier")
        wt = None
        try:
            wt = await worktree.create(manifest, run_id, suffix=f"-baseline-{tier}-{state.get('attempt', 0)}", base_ref=base)
            reference = await verify.run(manifest, tier, run_id, wt.path, state.get("attempt", 0), role="parent")
            if manifest.paired_benchmark:
                result, error = benchmark.compare(manifest, reference, m)
            else:
                result = {"parent_revision": base, "parent_score": reference.score,
                          "candidate_score": m.score, "parent_checks": reference.verified_checks,
                          "candidate_checks": m.verified_checks}
                error = None if reference.passed else f"Parent gate unavailable or failed: {reference.error}"
                if any(not constraint.ok for constraint in m.hard_constraints):
                    error = "Candidate failed a declared hard constraint"
            await end(nid, name, "verifier", "done" if reference.passed else "failed",
                      metrics=reference.model_dump(), score=reference.score, detail=reference.error or "")
            await emit(node=name, role="verifier", kind="comparison", message=error or "Parent and candidate comparison recorded",
                       data={"base_ref": base, **result})
            return m.model_copy(update={"passed": not error, "error": error}), result, reference
        except Exception as exc:
            await end(nid, name, "verifier", "failed", detail=str(exc)[:1000])
            return m.model_copy(update={"passed": False, "error": "Parent benchmark could not run"}), {}, None
        finally:
            if wt:
                await worktree.remove(wt)

    async def verify_medium(state: SwarmState):
        w = state.get("winner") or {}
        if not w:
            return {"status": "medium_fail", "m_medium": {}}
        nid = await begin("verify:medium", "verifier", w.get("worktree"))
        await handoff(run_id, w.get("source") or f"verify:smoke#{state.get('attempt', 0)}.{w['index']}",
                      "verify:medium", "integrated_candidate" if w.get("integrated_commit") else "selected_candidate",
                      w["summary"] if w.get("integrated_commit") else f"smoke score={w.get('score')}")
        m = await run_gate("medium", w["worktree"], state.get("attempt", 0),
                           commit=w.get("integrated_commit"))
        m, comparison, parent_metric = await paired_check(state, "medium", m)
        await end(
            nid,
            "verify:medium",
            "verifier",
            "done" if m.passed else "failed",
            metrics=m.model_dump(),
            score=m.score,
            detail=m.error or "",
        )
        await emit(
            node="verify:medium",
            role="verifier",
            kind="metric",
            message=f"medium: {'pass' if m.passed else 'fail'} score={m.score}",
            data={**m.model_dump(), "commit": w.get("integrated_commit")},
        )
        return {"m_medium": m.model_dump(), "parent_medium": parent_metric.model_dump() if parent_metric else {},
                "benchmark_medium": comparison, "error": m.error,
                "status": "medium_ok" if m.passed else "medium_fail", "failure_stage": "medium"}

    def route_medium(state: SwarmState) -> str:
        if _metric(state, "m_medium").passed:
            return "red"
        if state.get("benchmark_medium") and state.get("attempt", 0) < settings.max_attempts:
            return "retry"
        return "giveup"

    async def red_team_node(state: SwarmState):
        w = state.get("winner") or {}
        if not manifest.role_enabled("red_team") or not w:
            verdict = RedVerdict(
                decision="approve", reasons=["red team disabled"], confidence=1.0
            )
            await emit(
                node="red_team",
                role="red_team",
                kind="verdict",
                message="red team: approve (disabled)",
                data=verdict.model_dump(),
            )
            return {
                "red": verdict.model_dump(),
                "red_verdicts": [],
                "status": "red_approve",
            }

        m = _metric(state, "m_medium")
        available_lenses = (red_team.SOFTWARE_LENSES if manifest.workflow == "software" or manifest.name == self_review.PROJECT
                            else RED_LENSES)
        lenses = available_lenses[: max(1, settings.red_team_slots)]
        backends = [
            b.strip() for b in settings.red_team_backends.split(",") if b.strip()
        ] or ["deepseek"]

        if manifest.workflow == "software":
            backends = ["codex"]

        async def one(j: int, lens: str):
            backend = backends[j % len(backends)]
            label = f"{lens}/{backend}"
            name = f"red_team#{j}"
            model = f"codex:{settings.red_team_codex_model}" if backend == "codex" else f"{backend}:{settings.deepseek_model}"
            if manifest.workflow == "software":
                model = "codex:gpt-6.2-astra"
            slot = await pool.acquire("red_team", run_id, name, model=model)
            nid = await begin(name, "red_team")
            outcome = "failed"
            try:
                await handoff(run_id, "verify:medium", name, "metrics",
                              f"medium score={m.score}", to_slot=slot.name,
                              to_agent_id=slot.agent_id)
                await handoff(run_id, w.get("source") or f"build#{state.get('attempt', 0)}.{w['index']}", name,
                              "candidate_diff", w.get("summary", ""),
                              from_slot=w.get("slot"), to_slot=slot.name,
                              from_agent_id=w.get("agent_id"), to_agent_id=slot.agent_id)
                verdict = await red_team.review(
                    manifest,
                    w.get("diff", ""),
                    m,
                    parent_score=(state.get("parent_medium") or {}).get("score"),
                    worktree=w.get("worktree", ""),
                    lens=lens,
                    backend=backend,
                    goal=state.get("goal", ""),
                    work_items=state.get("work_items", []),
                )
                await add_verdict(
                    run_id,
                    verdict.decision,
                    verdict.reasons,
                    verdict.risks,
                    verdict.confidence,
                    lens=label,
                )
                await end(
                    nid,
                    name,
                    "red_team",
                    verdict.decision,
                    detail="; ".join(verdict.reasons)[:4000],
                )
                await emit(
                    node=name,
                    role="red_team",
                    kind="verdict",
                    message=f"{label}: {verdict.decision}",
                    data={**verdict.model_dump(), "lens": label, "slot": slot.name},
                )
                await handoff(run_id, name, "red_team", "review_verdict",
                              verdict.decision, from_slot=slot.name, from_agent_id=slot.agent_id)
                outcome = "done"
                return {
                    **verdict.model_dump(),
                    "lens": label,
                    "backend": backend,
                    "slot": slot.name,
                }
            except Exception as exc:
                await end(nid, name, "red_team", "failed", detail=str(exc)[:4000])
                await emit(
                    node=name,
                    role="red_team",
                    kind="error",
                    message=f"{label}: reviewer failed: {exc}",
                    data={"lens": label, "slot": slot.name},
                )
                return {
                    "decision": "unavailable",
                    "reasons": [f"{label}: reviewer failed: {exc}"],
                    "risks": [],
                    "confidence": 0.5,
                    "lens": label,
                    "backend": backend,
                    "slot": slot.name,
                }
            finally:
                await pool.release(slot, outcome)

        verdicts = await asyncio.gather(*(one(j, lens) for j, lens in enumerate(lenses)))
        await rsi_strategy.record_red_findings(run_id, verdicts)
        blocks = sum(1 for v in verdicts if v.get("decision") == "block")
        unavailable = sum(1 for v in verdicts if v.get("decision") == "unavailable")
        if unavailable:
            reason = f"{unavailable}/{len(verdicts)} required red-team reviewers were unavailable"
            await emit(node="red_team", role="red_team", kind="error", message=reason)
            return {"red_verdicts": verdicts, "status": "review_unavailable",
                    "failure_stage": "review infrastructure", "error": reason}
        if settings.red_team_policy == "any":
            blocked = blocks > 0
        else:
            blocked = blocks >= (len(verdicts) // 2 + 1)

        decision = "block" if blocked else "approve"
        reasons: list[str] = []
        risks: list[str] = []
        for v in verdicts:
            reasons.append(f"[{v['lens']}] " + "; ".join(v.get("reasons", [])[:2]))
            risks.extend(v.get("risks", []))
        confidence = sum(v.get("confidence", 0.5) for v in verdicts) / max(1, len(verdicts))
        aggregate = RedVerdict(
            decision=decision,
            reasons=reasons[:10],
            risks=risks[:10],
            confidence=confidence,
        )
        await add_verdict(
            run_id,
            aggregate.decision,
            aggregate.reasons,
            aggregate.risks,
            aggregate.confidence,
            lens="aggregate",
        )
        await emit(
            node="red_team",
            role="red_team",
            kind="verdict",
            message=f"aggregate: {decision} ({blocks}/{len(verdicts)} block)",
            data={**aggregate.model_dump(), "lens": "aggregate", "blocks": blocks},
        )
        return {
            "red": aggregate.model_dump(),
            "red_verdicts": verdicts,
            "status": f"red_{decision}",
            "failure_stage": "red-team review",
        }

    async def review_failure(state: SwarmState):
        await prune(state)
        return {"status": "review_unavailable"}

    def route_red(state: SwarmState) -> str:
        if state.get("status") == "review_unavailable":
            return "unavailable"
        return "full" if (state.get("red") or {}).get("decision") == "approve" else "giveup"

    async def verify_full(state: SwarmState):
        w = state.get("winner") or {}
        if not w:
            return {"status": "full_fail", "m_full": {}}
        nid = await begin("verify:full", "verifier", w.get("worktree"))
        await handoff(run_id, "red_team", "verify:full", "review_gate", "approved")
        m = await run_gate("full", w["worktree"], state.get("attempt", 0),
                           commit=w.get("integrated_commit"))
        m, comparison, _ = await paired_check(state, "full", m)
        await end(
            nid,
            "verify:full",
            "verifier",
            "done" if m.passed else "failed",
            metrics=m.model_dump(),
            score=m.score,
            detail=m.error or "",
        )
        await emit(
            node="verify:full",
            role="verifier",
            kind="metric",
            message=f"full: {'pass' if m.passed else 'fail'} score={m.score}",
            data={**m.model_dump(), "commit": w.get("integrated_commit")},
        )
        return {"m_full": m.model_dump(), "benchmark_full": comparison, "error": m.error,
                "status": "full_ok" if m.passed else "full_fail", "failure_stage": "full"}

    def route_full(state: SwarmState) -> str:
        if _metric(state, "m_full").passed:
            return "publish"
        if state.get("benchmark_full") and state.get("attempt", 0) < settings.max_attempts:
            return "retry"
        return "giveup"

    def route_publish(state: SwarmState) -> str:
        status = state.get("status")
        if status == "learned_evidence_block":
            return "prune"
        return "writer" if status == "merged" else "end"

    async def lead_select(state: SwarmState):
        winner = state.get("winner") or {}
        full = _metric(state, "m_full")
        comparison = state.get("benchmark_full") or {}
        if not full.verified_checks and not comparison.get("paired_improvements"):
            reason = "Full verification supplied neither executed acceptance checks nor a paired benchmark improvement."
            await emit("lead:decision", "verifier", "decision", reason)
            return {"status": "pruned", "error": reason}
        evidence = {
            "work_order": state["task_spec"],
            "full_gate": state["m_full"],
            "parent_comparison": state.get("benchmark_full"),
            "review": state.get("red"),
            "changed": winner.get("changed", []),
            "diff": winner.get("diff", "")[:12000],
        }
        decision, _ = await software_call(
            "Lead",
            research_round.Review,
            "lead:decision",
            "Decide whether the work order was demonstrated by the external evidence. Reject a generic "
            "green gate without a focused acceptance check or independently measured improvement. "
            "Explain the specific evidence and the comparison to the parent.",
            evidence,
            sender={"node": "verify:full", "summary": "Full gate and parent comparison recorded"},
        )
        return {
            "status": "selected" if decision.approved else "pruned",
            "error": None if decision.approved else decision.reason,
        }

    async def publish_node(state: SwarmState):
        w = state.get("winner") or {}
        from .evolution import red_guard

        full = _metric(state, "m_full")
        policy = await red_guard(run_id, manifest.name, full.verified_checks)
        if policy:
            reason = "Learned Red team check: no focused acceptance case executed for this milestone."
            await emit(node="evolution", role="red_team", kind="decision", message=reason,
                       data={"policy": policy, "stage": "before_publication"})
            return {"status": "learned_evidence_block", "failure_stage": "learned evidence check", "error": reason}

        if not settings.auto_approve:
            decision = interrupt(
                {
                    "kind": "approval",
                    "run_id": run_id,
                    "score": (state.get("m_full") or {}).get("score"),
                    "diff": w.get("diff", "")[:8000],
                }
            )
            if not (decision or {}).get("approved"):
                await emit(
                    node="publish", role="publisher", kind="status", message="approval denied"
                )
                return {"status": "rejected"}

        nid = await begin("publish", "publisher", w.get("worktree"))
        merged = {
            **state,
            "worktree": w.get("worktree"),
            "diff": w.get("diff", ""),
            "changed": w.get("changed", []),
            "integrated_commit": w.get("integrated_commit"),
        }
        await handoff(run_id, "verify:full", "publish", "verified_candidate",
                      f"full score={(state.get('m_full') or {}).get('score')}")
        record = await publisher.publish(run_id, merged, manifest)
        if record.get("commit"):
            await self_review.record_publication(run_id, record)
        await end(nid, "publish", "publisher", "done", detail=str(record)[:5000])
        return {"status": "merged"}

    async def write_report_node(state: SwarmState):
        if not settings.report_enabled or not manifest.role_enabled("writer"):
            return {"report": {"skipped": True}}
        slot = await pool.acquire("writer", run_id, "writer")
        nid = await begin("writer", "writer")
        outcome = "failed"
        try:
            await handoff(run_id, "publish", "writer", "published_run",
                          "Verified result for report", to_slot=slot.name,
                          to_agent_id=slot.agent_id)
            info = await writer.write_report(run_id, dict(state), manifest)
            await end(nid, "writer", "writer", "done", detail=json.dumps(info)[:2000])
            await emit(
                node="writer",
                role="writer",
                kind="message",
                message=f"report: {info.get('pdf') or info.get('tex')}",
                data=info,
            )
            outcome = "done"
            return {"report": info}
        except Exception as exc:
            await end(nid, "writer", "writer", "failed", detail=str(exc)[:2000])
            await emit(node="writer", role="writer", kind="error", message=str(exc)[:1000])
            return {"report": {"error": str(exc)}}
        finally:
            await pool.release(slot, outcome)

    async def prune(state: SwarmState):
        paths = {c.get("worktree") for c in state.get("candidates", []) if c.get("worktree")}
        w = state.get("winner") or {}
        if w.get("worktree"):
            paths.add(w["worktree"])
        for path in paths:
            try:
                await worktree.remove(
                    worktree.Worktree(
                        path=path, repo=manifest.repo or "", mode=manifest.worktree
                    )
                )
            except Exception:
                pass
        await emit(
            node="prune",
            role="orchestrator",
            kind="status",
            message=f"pruned: {state.get('error') or state.get('failure_stage') or 'no improvement'}",
        )
        return {"status": "pruned"}

    g.add_node("lead_dispatch", dispatch)
    g.add_node("strategize", strategize)
    g.add_node("build", build)
    g.add_node("cooperate", cooperate)
    g.add_node("verify_smoke", verify_smoke)
    g.add_node("debug", debug)
    g.add_node("verify_medium", verify_medium)
    g.add_node("red_team", red_team_node)
    g.add_node("verify_full", verify_full)
    if manifest.workflow == "software":
        g.add_node("lead_select", lead_select)
    g.add_node("publish", publish_node)
    g.add_node("writer", write_report_node)
    g.add_node("prune", prune)
    g.add_node("review_failure", review_failure)

    if manifest.workflow == "software":
        g.add_conditional_edges("lead_select", lambda s: "publish" if s.get("status") == "selected" else "prune",
                                ["publish", "prune"])
    g.add_edge(START, "lead_dispatch")
    g.add_conditional_edges("lead_dispatch", lambda s: "stop" if s.get("status") == "blocked" else "go",
                            {"stop": END, "go": "strategize"})
    if manifest.builder_mode == "cooperative":
        g.add_conditional_edges("strategize", lambda s: END if s.get("status") == "blocked" else "cooperate", [END, "cooperate"])
        g.add_conditional_edges(
            "cooperate", lambda state: "gate" if state.get("winner") else "end",
            {"gate": "verify_medium", "end": END},
        )
    else:
        g.add_conditional_edges("strategize", lambda s: END if s.get("status") == "blocked" else "build", [END, "build"])
    g.add_conditional_edges("build", route_build, {"verify": "verify_smoke", "retry": "debug", "end": END})
    g.add_conditional_edges(
        "verify_smoke",
        route_smoke,
        {"medium": "verify_medium", "retry": "debug", "giveup": "prune", "end": END},
    )
    g.add_edge("debug", "build")
    g.add_conditional_edges(
        "verify_medium", route_medium, {"red": "red_team", "giveup": "prune", "retry": "debug"}
    )
    g.add_conditional_edges(
        "red_team", route_red, {"full": "verify_full", "giveup": "prune", "unavailable": "review_failure"}
    )
    g.add_conditional_edges(
        "verify_full", route_full, {"publish": "lead_select" if manifest.workflow == "software" else "publish", "giveup": "prune", "retry": "debug"}
    )
    g.add_conditional_edges("publish", route_publish, {"writer": "writer", "prune": "prune", "end": END})
    g.add_edge("writer", END)
    g.add_edge("review_failure", END)
    g.add_edge("prune", END)

    return g.compile(checkpointer=saver)


async def _execute_one(run_id: str) -> tuple[str, str | None]:
    run = await get_run(run_id)
    if run is None:
        return "missing", None
    manifest = load_manifest(run.project)
    if manifest.workflow == "paired-research":
        from .project_research import execute
        return await execute(manifest, run), None
    graph = build_graph(manifest, run_id)
    await update_run(run_id, status="running")
    await bus.publish(
        run_id,
        role="orchestrator",
        kind="status",
        message=f"run started: {run.project}",
        data={"goal": run.goal},
    )
    try:
        base_ref = await starting_ref(manifest, run)
        if base_ref:
            await update_run(run_id, cost={**run.cost, "base_ref": base_ref})
        memory = []
        if run.cost.get("rsi_work"):
            async with Session() as session:
                memory = await repair_memory.recall(session, run)
        final = await graph.ainvoke(
            {
                "run_id": run_id,
                "project": run.project,
                "goal": run.goal,
                "steering": run.steering or "",
                "repair_memory": memory,
                "search_feedback": run.cost.get("search_feedback", ""),
                "backtracked_from": run.cost.get("backtracked_from", ""),
                "base_ref": base_ref,
                "attempt": 0,
            },
            {"configurable": {"thread_id": run_id}},
        )
    except desk.Interrupted as exc:
        await update_run(run_id, status="interrupted")
        await bus.publish(run_id, role="orchestrator", kind="status", message=str(exc))
        return "interrupted", None
    except Exception as exc:
        log.exception("run %s failed", run_id)
        await update_run(run_id, status="failed")
        await bus.publish(run_id, role="orchestrator", kind="error", message=str(exc)[:2000])
        return "failed", None

    status = final.get("status", "failed")
    if "__interrupt__" in final:
        status = "waiting_approval"
    if run.cost.get("rsi_work") and (observation := repair_memory.terminal_observation(final)):
        await bus.publish(run_id, node="repair_memory", role="orchestrator", kind="observation",
                          message="Recorded milestone repair evidence.", data=observation)
    await update_run(run_id, status=status)
    await bus.publish(
        run_id, role="orchestrator", kind="status", message=f"run finished: {status}"
    )
    child = None
    if status == "pruned":
        try:
            current = await get_run(run_id)
            if current:
                child = await backtrack(manifest, current, final)
        except Exception:
            log.exception("could not schedule backtrack for %s", run_id)
    return status, child.id if child else None


async def execute_run(run_id: str) -> str:
    status, child = await _execute_one(run_id)
    while child:
        _, child = await _execute_one(child)
    return status


async def approve_run(run_id: str, approved: bool = True) -> str:
    run = await get_run(run_id)
    if run is None:
        return "missing"
    if run.status != "waiting_approval":
        raise ValueError("Run is not waiting for checkpointed approval")
    manifest = load_manifest(run.project)
    graph = build_graph(manifest, run_id)
    checkpoint = await graph.aget_state({"configurable": {"thread_id": run_id}})
    if not checkpoint.next:
        raise ValueError("Approval checkpoint is unavailable. Re-run from the pinned base.")
    # The checkpoint only supplies evidence to resume. The database claim is
    # shared by direct and queue approvals so neither caller can approve twice.
    async with Session.begin() as session:
        await admit(session)
        result = await session.execute(update(Run).where(
            Run.id == run_id, Run.status == "waiting_approval",
        ).values(status="running"))
        if not result.rowcount:
            raise ValueError("Approval was already handled")
    try:
        final = await graph.ainvoke(
            Command(resume={"approved": approved}),
            {"configurable": {"thread_id": run_id}},
        )
    except Exception:
        await update_run(run_id, status="failed")
        raise
    status = final.get("status", "failed")
    if "__interrupt__" in final:
        status = "waiting_approval"
    await update_run(run_id, status=status)
    return status


async def resume_desk_run(run_id: str) -> str:
    run = await get_run(run_id)
    if run is None:
        raise ValueError("Run not found")
    manifest = load_manifest(run.project)
    if manifest.builder_mode != "cooperative" or run.status not in {"interrupted", "failed"}:
        raise ValueError("Run is not an interrupted cooperative build")
    graph = build_graph(manifest, run_id, resume_desk=True)
    config = {"configurable": {"thread_id": run_id}}
    checkpoint = await graph.aget_state(config)
    if checkpoint.next != ("cooperate",):
        raise ValueError("No resumable cooperative checkpoint")
    async with Session.begin() as session:
        await admit(session)
        result = await session.execute(update(Run).where(
            Run.id == run_id, Run.status == run.status,
        ).values(status="running"))
        if not result.rowcount:
            raise ValueError("Run status changed before resume")
    try:
        final = await graph.ainvoke(None, config)
        status = "waiting_approval" if "__interrupt__" in final else final.get("status", "failed")
    except desk.Interrupted as exc:
        status = "interrupted"
        await bus.publish(run_id, role="orchestrator", kind="status", message=str(exc))
    except Exception as exc:
        status = "failed"
        log.exception("Desk resume failed for %s", run_id)
        await bus.publish(run_id, role="orchestrator", kind="error", message=str(exc)[:2000])
    await update_run(run_id, status=status)
    return status
