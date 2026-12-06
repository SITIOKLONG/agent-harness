from __future__ import annotations

import asyncio
import json
import logging
from contextlib import AsyncExitStack

from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from sqlalchemy import update

from . import cooperative, desk, rsi_strategy, self_review
from .agents import pool
from .config import settings
from .db import Session
from .events import bus
from .messages import handoff
from .models import Run
from .search import backtrack, starting_ref
from .profiles import load_manifest
from .roles import publisher, red_team, strategist, writer
from .schemas import Manifest, Metrics, RedVerdict, TaskSpec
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
    global _saver
    if _saver is not None:
        return _saver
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
        log.warning("checkpointer init failed, using memory: %s", exc)
        _saver = None

    if _saver is None:
        from langgraph.checkpoint.memory import MemorySaver

        _saver = MemorySaver()
    return _saver


async def close_checkpointer() -> None:
    await _exit.aclose()


def _metric(state: dict, key: str) -> Metrics:
    return Metrics(**(state.get(key) or {}))


def build_graph(manifest: Manifest, run_id: str, *, resume_desk=False):
    saver = _saver
    if saver is None:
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

    async def strategize(state: SwarmState):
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
                if feedback:
                    await handoff(run_id, f"{state['backtracked_from']}/prune", name,
                                  "backtrack_feedback", feedback, to_slot=slot_name,
                                  to_agent_id=slot.agent_id)
                spec = await strategist.strategize(
                    state.get("goal", ""), history, state.get("steering", ""), manifest,
                    search_feedback=feedback, alternative=alternative,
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

        plans = await asyncio.gather(plan(False), plan(True)) if manifest.second_strategist and manifest.builder_mode == "competitive" else [await plan(False)]
        planned = [item for item in plans if item]
        return {"task_spec": planned[0]["spec"], "plans": planned, "attempt": 0}

    async def build(state: SwarmState):
        attempt = state.get("attempt", 0)
        plans = state.get("plans") or [{"spec": state.get("task_spec") or {}, "node": "strategize"}]
        n = max(1, settings.builder_slots)

        async def one(i: int):
            plan = plans[i % len(plans)]
            spec = TaskSpec(**plan["spec"])
            name = f"build#{attempt}.{i}"
            slot = await pool.acquire("builder", run_id, name)
            nid = ""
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
                diff = await worktree.diff(wt)
                changed = await worktree.changed_files(wt)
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
                    "slot": slot.name,
                    "node_id": nid,
                }
            finally:
                await pool.release(slot, outcome)

        candidates = await asyncio.gather(*(one(i) for i in range(n)))
        ok = [c for c in candidates if not c.get("error")]
        if not ok:
            await emit(node="build", role="builder", kind="status",
                       message="blocked: all builder candidates failed")
        return {
            "candidates": list(candidates),
            "status": "built" if ok else "blocked",
            "error": None if ok else "all builder candidates failed",
        }

    def route_build(state: SwarmState) -> str:
        return "end" if state.get("status") == "blocked" else "verify"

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

    async def verify_smoke(state: SwarmState):
        attempt = state.get("attempt", 0)
        candidates = state.get("candidates", [])

        results = await asyncio.gather(*(smoke_candidate(c, attempt) for c in candidates)) if candidates else []
        passed = [c for c in results if c.get("passed") and c.get("score") is not None]
        winner: dict = {}
        if passed:
            if manifest.score == "max":
                winner = max(passed, key=lambda c: c["score"])
            else:
                winner = min(passed, key=lambda c: c["score"])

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
                else "no candidate passed smoke"
            ),
            data={"winner": winner.get("index"), "candidates": len(results)},
        )
        return {
            "candidates": results,
            "winner": winner,
            "m_smoke": winner.get("metrics", {}),
            "status": "smoke_ok" if winner else "smoke_fail",
            "failure_stage": "smoke",
            "error": None if winner else "; ".join(
                str((c.get("metrics") or {}).get("error") or c.get("error") or "smoke gate failed")
                for c in results
            )[:1000],
        }

    def route_smoke(state: SwarmState) -> str:
        if state.get("winner"):
            return "medium"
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
        attempt = state.get("attempt", 0) + 1
        await emit(
            node="debug",
            role="builder",
            kind="message",
            message=f"retry {attempt}/{settings.max_attempts}",
            data={"error": (state.get("error") or "")[:1000]},
        )
        return {"attempt": attempt, "winner": {}, "candidates": []}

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
        return {"m_medium": m.model_dump(), "status": "medium_ok" if m.passed else "medium_fail", "failure_stage": "medium"}

    def route_medium(state: SwarmState) -> str:
        return "red" if _metric(state, "m_medium").passed else "giveup"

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
        available_lenses = (red_team.SOFTWARE_LENSES if manifest.name == self_review.PROJECT
                            else RED_LENSES)
        lenses = available_lenses[: max(1, settings.red_team_slots)]
        backends = [
            b.strip() for b in settings.red_team_backends.split(",") if b.strip()
        ] or ["deepseek"]

        async def one(j: int, lens: str):
            backend = backends[j % len(backends)]
            label = f"{lens}/{backend}"
            name = f"red_team#{j}"
            slot = await pool.acquire("red_team", run_id, name)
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
                    parent_score=None,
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
                    "decision": "block",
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

    def route_red(state: SwarmState) -> str:
        return "full" if (state.get("red") or {}).get("decision") == "approve" else "giveup"

    async def verify_full(state: SwarmState):
        w = state.get("winner") or {}
        if not w:
            return {"status": "full_fail", "m_full": {}}
        nid = await begin("verify:full", "verifier", w.get("worktree"))
        await handoff(run_id, "red_team", "verify:full", "review_gate", "approved")
        m = await run_gate("full", w["worktree"], state.get("attempt", 0),
                           commit=w.get("integrated_commit"))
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
        return {"m_full": m.model_dump(), "status": "full_ok" if m.passed else "full_fail", "failure_stage": "full"}

    def route_full(state: SwarmState) -> str:
        return "publish" if _metric(state, "m_full").passed else "giveup"

    def route_publish(state: SwarmState) -> str:
        return "writer" if state.get("status") == "merged" else "end"

    async def publish_node(state: SwarmState):
        w = state.get("winner") or {}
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

    g.add_node("strategize", strategize)
    g.add_node("build", build)
    g.add_node("cooperate", cooperate)
    g.add_node("verify_smoke", verify_smoke)
    g.add_node("debug", debug)
    g.add_node("verify_medium", verify_medium)
    g.add_node("red_team", red_team_node)
    g.add_node("verify_full", verify_full)
    g.add_node("publish", publish_node)
    g.add_node("writer", write_report_node)
    g.add_node("prune", prune)

    g.add_edge(START, "strategize")
    if manifest.builder_mode == "cooperative":
        g.add_edge("strategize", "cooperate")
        g.add_conditional_edges(
            "cooperate", lambda state: "gate" if state.get("winner") else "end",
            {"gate": "verify_medium", "end": END},
        )
    else:
        g.add_edge("strategize", "build")
    g.add_conditional_edges("build", route_build, {"verify": "verify_smoke", "end": END})
    g.add_conditional_edges(
        "verify_smoke",
        route_smoke,
        {"medium": "verify_medium", "retry": "debug", "giveup": "prune"},
    )
    g.add_edge("debug", "build")
    g.add_conditional_edges(
        "verify_medium", route_medium, {"red": "red_team", "giveup": "prune"}
    )
    g.add_conditional_edges(
        "red_team", route_red, {"full": "verify_full", "giveup": "prune"}
    )
    g.add_conditional_edges(
        "verify_full", route_full, {"publish": "publish", "giveup": "prune"}
    )
    g.add_conditional_edges("publish", route_publish, {"writer": "writer", "end": END})
    g.add_edge("writer", END)
    g.add_edge("prune", END)

    return g.compile(checkpointer=saver)


async def _execute_one(run_id: str) -> tuple[str, str | None]:
    run = await get_run(run_id)
    if run is None:
        return "missing", None
    manifest = load_manifest(run.project)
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
        final = await graph.ainvoke(
            {
                "run_id": run_id,
                "project": run.project,
                "goal": run.goal,
                "steering": run.steering or "",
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
    manifest = load_manifest(run.project)
    graph = build_graph(manifest, run_id)
    final = await graph.ainvoke(
        Command(resume={"approved": approved}),
        {"configurable": {"thread_id": run_id}},
    )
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
