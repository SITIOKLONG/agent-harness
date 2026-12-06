from __future__ import annotations

import json
import logging
from contextlib import AsyncExitStack

from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from .config import settings
from .events import bus
from .profiles import load_manifest
from .roles import publisher, red_team, strategist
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


def build_graph(manifest: Manifest, run_id: str):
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
        nid = await begin("strategize", "strategist")
        history = await recent_runs(manifest.name)
        spec = await strategist.strategize(
            state.get("goal", ""), history, state.get("steering", ""), manifest
        )
        await end(nid, "strategize", "strategist", "done", detail=spec.summary)
        await emit(
            node="strategize",
            role="strategist",
            kind="message",
            message=spec.summary or spec.goal,
            data=spec.model_dump(),
        )
        return {"task_spec": spec.model_dump(), "attempt": 0}

    async def build(state: SwarmState):
        attempt = state.get("attempt", 0)
        wt_path = state.get("worktree")
        if not wt_path:
            wt = await worktree.create(manifest, run_id)
            wt_path = wt.path
        else:
            wt = worktree.Worktree(
                path=wt_path, repo=manifest.repo or "", mode=manifest.worktree
            )

        name = f"build#{attempt}"
        nid = await begin(name, "builder", wt_path)
        before = guard.snapshot(wt_path)
        spec = TaskSpec(**(state.get("task_spec") or {}))
        try:
            result = await coding.build(
                manifest, wt, spec, state.get("error"), run_id, attempt
            )
            after = guard.snapshot(wt_path)
            guard.check(
                before,
                after,
                allow=manifest.allow,
                deny=manifest.deny,
                protected=manifest.protected,
            )
        except guard.GuardError as exc:
            await end(nid, name, "builder", "blocked", detail=str(exc))
            await emit(node=name, role="builder", kind="error", message=f"guard: {exc}")
            return {"status": "blocked", "error": str(exc), "worktree": wt_path}

        diff = await worktree.diff(wt)
        changed = await worktree.changed_files(wt)
        await end(nid, name, "builder", "done", diff=diff, detail=result.summary)
        await emit(
            node=name,
            role="builder",
            kind="diff",
            message=f"{len(changed)} file(s) changed",
            data={"files": changed, "summary": result.summary[:1000]},
        )
        return {
            "worktree": wt_path,
            "diff": diff,
            "changed": changed,
            "status": "built",
            "error": None,
        }

    def route_build(state: SwarmState) -> str:
        return "end" if state.get("status") == "blocked" else "verify"

    async def _verify(state: SwarmState, tier: str) -> Metrics:
        name = f"verify:{tier}"
        nid = await begin(name, "verifier")
        m = await verify.run(
            manifest, tier, run_id, state.get("worktree", ""), state.get("attempt", 0)
        )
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
            message=f"{tier}: {'pass' if m.passed else 'fail'} score={m.score}",
            data=m.model_dump(),
        )
        return m

    async def verify_smoke(state: SwarmState):
        m = await _verify(state, "smoke")
        return {
            "m_smoke": m.model_dump(),
            "status": "smoke_ok" if m.passed else "smoke_fail",
            "error": m.error,
        }

    def route_smoke(state: SwarmState) -> str:
        if _metric(state, "m_smoke").passed:
            return "medium"
        if state.get("attempt", 0) < settings.max_attempts:
            return "retry"
        return "giveup"

    async def debug(state: SwarmState):
        attempt = state.get("attempt", 0) + 1
        await emit(
            node="debug",
            role="builder",
            kind="message",
            message=f"retry {attempt}/{settings.max_attempts}",
            data={"error": (state.get("error") or "")[:1000]},
        )
        return {"attempt": attempt}

    async def verify_medium(state: SwarmState):
        m = await _verify(state, "medium")
        return {"m_medium": m.model_dump(), "status": "medium_ok" if m.passed else "medium_fail"}

    def route_medium(state: SwarmState) -> str:
        return "red" if _metric(state, "m_medium").passed else "giveup"

    async def red_team_node(state: SwarmState):
        if not manifest.role_enabled("red_team"):
            verdict = RedVerdict(
                decision="approve", reasons=["red team disabled"], confidence=1.0
            )
        else:
            nid = await begin("red_team", "red_team")
            m = _metric(state, "m_medium")
            verdict = await red_team.review(
                manifest,
                state.get("diff", ""),
                m,
                parent_score=None,
                worktree=state.get("worktree", ""),
            )
            await add_verdict(
                run_id, verdict.decision, verdict.reasons, verdict.risks, verdict.confidence
            )
            await end(
                nid, "red_team", "red_team", verdict.decision, detail="; ".join(verdict.reasons)
            )

        await emit(
            node="red_team",
            role="red_team",
            kind="verdict",
            message=f"red team: {verdict.decision}",
            data=verdict.model_dump(),
        )
        return {"red": verdict.model_dump(), "status": f"red_{verdict.decision}"}

    def route_red(state: SwarmState) -> str:
        return "full" if (state.get("red") or {}).get("decision") == "approve" else "giveup"

    async def verify_full(state: SwarmState):
        m = await _verify(state, "full")
        return {"m_full": m.model_dump(), "status": "full_ok" if m.passed else "full_fail"}

    def route_full(state: SwarmState) -> str:
        return "publish" if _metric(state, "m_full").passed else "giveup"

    async def publish_node(state: SwarmState):
        if not settings.auto_approve:
            decision = interrupt(
                {
                    "kind": "approval",
                    "run_id": run_id,
                    "score": (state.get("m_full") or {}).get("score"),
                    "diff": state.get("diff", "")[:8000],
                }
            )
            if not (decision or {}).get("approved"):
                await emit(node="publish", role="publisher", kind="status", message="approval denied")
                return {"status": "rejected"}

        nid = await begin("publish", "publisher")
        record = await publisher.publish(run_id, dict(state), manifest)
        await end(nid, "publish", "publisher", "done", detail=json.dumps(record)[:5000])
        return {"status": "merged"}

    async def prune(state: SwarmState):
        await emit(
            node="prune",
            role="orchestrator",
            kind="status",
            message=f"pruned: {state.get('error') or 'no improvement'}",
        )
        return {"status": "pruned"}

    g.add_node("strategize", strategize)
    g.add_node("build", build)
    g.add_node("verify_smoke", verify_smoke)
    g.add_node("debug", debug)
    g.add_node("verify_medium", verify_medium)
    g.add_node("red_team", red_team_node)
    g.add_node("verify_full", verify_full)
    g.add_node("publish", publish_node)
    g.add_node("prune", prune)

    g.add_edge(START, "strategize")
    g.add_edge("strategize", "build")
    g.add_conditional_edges("build", route_build, {"verify": "verify_smoke", "end": END})
    g.add_conditional_edges(
        "verify_smoke", route_smoke, {"medium": "verify_medium", "retry": "debug", "giveup": "prune"}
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
    g.add_edge("publish", END)
    g.add_edge("prune", END)

    return g.compile(checkpointer=saver)


async def execute_run(run_id: str) -> str:
    run = await get_run(run_id)
    if run is None:
        return "missing"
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
        final = await graph.ainvoke(
            {
                "run_id": run_id,
                "project": run.project,
                "goal": run.goal,
                "steering": run.steering or "",
                "attempt": 0,
            },
            {"configurable": {"thread_id": run_id}},
        )
    except Exception as exc:
        log.exception("run %s failed", run_id)
        await update_run(run_id, status="failed")
        await bus.publish(run_id, role="orchestrator", kind="error", message=str(exc)[:2000])
        return "failed"

    status = final.get("status", "failed")
    if "__interrupt__" in final:
        status = "waiting_approval"
    await update_run(run_id, status=status)
    await bus.publish(
        run_id, role="orchestrator", kind="status", message=f"run finished: {status}"
    )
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
