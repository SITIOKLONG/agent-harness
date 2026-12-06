"""Run-local DAG scheduler. Only the scheduler writes the integration worktree."""
from __future__ import annotations

import asyncio
from pathlib import PurePosixPath

from .agents import pool
from .messages import handoff
from .schemas import CooperativePlan, Manifest, TaskSpec, WorkItem
from .tools import coding, guard, worktree

_TERMINAL_FAILURES = {"failed", "blocked", "conflict"}


def _overlap(a: list[str], b: list[str]) -> bool:
    return any(x == y or x.startswith(y + "/") or y.startswith(x + "/") for x in a for y in b)


def _validate(plan: CooperativePlan) -> None:
    graph = {item.id: set(item.depends_on) for item in plan.items}
    if len(graph) != len(plan.items):
        raise ValueError("duplicate work item id")
    for item in plan.items:
        if graph[item.id] - graph.keys():
            raise ValueError(f"{item.id}: unknown prerequisite")
        for path in item.scope:
            p = PurePosixPath(path)
            if (not p.parts or p.is_absolute() or p.as_posix() != path or
                    {"..", ".git"}.intersection(p.parts) or any(c in path for c in "*?[]\\\0")):
                raise ValueError(f"{item.id}: invalid scope path {path!r}")
    remaining = graph.copy()
    while remaining:
        ready = {key for key, deps in remaining.items() if not deps}
        if not ready:
            raise ValueError("work item dependencies contain a cycle")
        remaining = {key: deps - ready for key, deps in remaining.items() if key not in ready}


async def _git(wt: worktree.Worktree, *args: str) -> str:
    return await worktree._run(["git", "-C", wt.path, *args])


async def matches_commit(path: str, commit: str) -> bool:
    return (
        await worktree.resolve_commit(path) == commit
        and not await worktree._run(["git", "-C", path, "status", "--porcelain", "-uno"])
    )


async def run(manifest: Manifest, run_id: str, state: dict, *, begin, end, emit, smoke) -> dict:
    if manifest.worktree != "git":
        raise ValueError("cooperative mode requires Git worktrees")
    plan = CooperativePlan.model_validate(state["task_spec"])
    _validate(plan)
    original = await worktree.resolve_commit(manifest.repo or "", state.get("base_ref") or "HEAD")
    integration = await worktree.create(manifest, run_id, "-integration", original)
    head = original
    source = state["plans"][0]
    items = {item.id: item for item in plan.items}
    indices = {item.id: i for i, item in enumerate(plan.items)}
    statuses: dict[str, dict] = {}

    async def status(item: WorkItem, value: str, detail: str = "", **fields) -> dict:
        row = {
            **item.model_dump(), **statuses.get(item.id, {}),
            **fields, "status": value, "detail": detail,
        }
        statuses[item.id] = row
        await emit(node=f"work:{item.id}", role="orchestrator", kind="work_item",
                   message=f"{item.id}: {value}" + (f" — {detail}" if detail else ""),
                   data={"work_item": row})
        return row

    async def produce(item: WorkItem, base: str) -> dict:
        name = f"build:{item.id}"
        index = indices[item.id]
        wt = None
        try:
            slot = await pool.acquire("builder", run_id, name)
            outcome = "failed"
            nid = None
            try:
                owner, agent_id = slot.name, slot.agent_id
                row = await status(item, "building", owner=owner)
                wt = await worktree.create(manifest, run_id, f"-item-{item.id}", base)
                nid = await begin(name, "builder", wt.path)
                before = guard.snapshot(wt.path)
                await handoff(run_id, source["node"], name, "work_item", item.summary,
                              from_slot=source.get("slot"), to_slot=owner,
                              from_agent_id=source.get("agent_id"), to_agent_id=agent_id,
                              work_item=row)
                for dependency in item.depends_on:
                    await handoff(run_id, f"integrate:{dependency}", name, "prerequisite",
                                  f"{dependency} integrated at {statuses[dependency]['commit']}",
                                  to_slot=owner, to_agent_id=agent_id, work_item=row)
                spec = TaskSpec(goal=item.summary, summary=item.summary, focus_files=item.scope,
                                hints=[f"Project goal: {plan.goal}", item.acceptance,
                                       "Modify only the exact paths in FOCUS. Do not commit."])
                result = await coding.build(manifest, wt, spec, None, run_id, 0, variant=index)
                scope = dict(allow=manifest.allow, deny=manifest.deny, protected=manifest.protected)
                guard.check(before, guard.snapshot(wt.path), **scope)
                branch = (await _git(wt, "symbolic-ref", "--short", "HEAD")).strip()
                if branch != wt.branch or await worktree.resolve_commit(wt.path) != base:
                    raise guard.GuardError("builder changed its assigned branch or base commit")
                await _git(wt, "add", "-A")
                changed = (await _git(wt, "diff", "--cached", "--no-renames",
                                      "--name-only", "-z", base)).split("\0")[:-1]
                # Git catches mode-only and symlink changes the content snapshot misses.
                guard.check({}, dict.fromkeys(changed, "changed"), **scope)
                outside = sorted(set(changed) - set(item.scope))
                if outside:
                    raise guard.GuardError(f"changed paths outside item scope: {outside}")
                if not changed:
                    raise ValueError("builder made no committable changes")
                await _git(wt, "commit", "-m", f"swarm: work item {item.id}")
                commit = await worktree.resolve_commit(wt.path)
                await end(nid, name, "builder", "done", detail=result.summary)
                outcome = "done"
            except Exception as exc:
                outcome = "blocked" if isinstance(exc, guard.GuardError) else "failed"
                if nid:
                    await end(nid, name, "builder", outcome, detail=str(exc)[:1000])
                return {"status": outcome, "detail": str(exc)[:1000]}
            finally:
                await pool.release(slot, outcome)

            # Verification is part of this item's pipeline, not a batch graph edge.
            row = await status(item, "verifying")
            candidate = await smoke({"worktree": wt.path, "index": index, "source": name,
                                     "slot": owner, "agent_id": agent_id,
                                     "summary": result.summary, "work_item": row, "commit": commit}, 0)
            if not candidate["passed"]:
                return {"status": "failed", "detail": (
                    candidate["metrics"].get("error") or "smoke gate failed")[:1000]}
            return {"status": "verified", "commit": commit}
        except Exception as exc:
            return {"status": "failed", "detail": str(exc)[:1000]}
        finally:
            if wt:
                await worktree.remove(wt)

    for item in plan.items:
        await status(item, "pending", "awaiting prerequisites" if item.depends_on else "")

    pending = dict(items)
    active: dict[asyncio.Task, WorkItem] = {}
    async with asyncio.TaskGroup() as group:
        while pending or active:
            for key, item in list(pending.items()):
                deps = [statuses[dep]["status"] for dep in item.depends_on]
                if any(s in _TERMINAL_FAILURES for s in deps):
                    await status(item, "blocked", "prerequisite did not integrate")
                    del pending[key]
                elif all(s == "integrated" for s in deps):
                    other = next((a.id for a in active.values() if _overlap(a.scope, item.scope)), None)
                    if other:
                        detail = f"overlapping scope with {other}; waiting for its outcome"
                        if statuses[key]["detail"] != detail:
                            await status(item, "pending", detail)
                        continue
                    active[group.create_task(produce(item, head))] = item
                    del pending[key]
            if not active:
                continue  # Propagate newly blocked prerequisites through the validated DAG.
            finished, _ = await asyncio.wait(active, return_when=asyncio.FIRST_COMPLETED)
            for task in sorted(finished, key=lambda t: indices[active[t].id]):
                item = active.pop(task)
                result = task.result()
                if result["status"] != "verified":
                    await status(item, result["status"], result["detail"])
                    continue
                row = await status(item, "integrating")
                node = f"integrate:{item.id}"
                await handoff(run_id, f"verify:smoke#0.{indices[item.id]}", node,
                              "verified_item", item.summary, work_item=row)
                try:
                    await _git(integration, "cherry-pick", result["commit"])
                except RuntimeError as exc:
                    conflicted = bool(await _git(integration, "ls-files", "--unmerged"))
                    try:
                        await worktree.resolve_commit(integration.path, "CHERRY_PICK_HEAD")
                    except RuntimeError:
                        if conflicted or not await matches_commit(integration.path, head):
                            raise
                    else:
                        await _git(integration, "cherry-pick", "--abort")
                    await status(item, "conflict" if conflicted else "failed", str(exc)[:1000])
                    continue
                head = await worktree.resolve_commit(integration.path)
                await status(item, "integrated", commit=head)

    if head == original:
        return {"status": "blocked", "error": "no cooperative work item integrated",
                "winner": {}, "work_items": list(statuses.values())}
    changed = (await _git(integration, "diff", "--no-renames", "--name-only", "-z",
                          original, head)).split("\0")[:-1]
    return {
        "status": "integrated",
        "work_items": list(statuses.values()),
        "winner": {
            "worktree": integration.path, "source": "cooperate",
            "integrated_commit": head, "changed": changed,
            "diff": await _git(integration, "diff", original, head),
            "summary": ", ".join(f"{key}: {row['status']}" for key, row in statuses.items()),
        },
    }
