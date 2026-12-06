"""Run-local DAG scheduler. Only the scheduler writes the integration worktree."""
from __future__ import annotations

import asyncio
import subprocess
from contextlib import suppress
from functools import partial
from pathlib import Path, PurePosixPath

from . import desk, external, repair_memory
from .agents import pool
from .config import settings
from .messages import handoff
from .schemas import CooperativePlan, Manifest, TaskSpec, WorkItem
from .tools import coding, guard, worktree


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


def _pick(wt, lock_fd, head, commit):
    # Keep the local scheduler lock inherited by Git if this process dies
    # during a write. No detached Git writer may race crash recovery.
    def git(*args):
        result = subprocess.run(["git", "-C", wt.path, *args], capture_output=True,
                                text=True, timeout=10, pass_fds=(lock_fd,))
        if result.returncode:
            raise RuntimeError(result.stderr[-1000:])
        return result.stdout.strip()

    def marker(name):
        return Path(git("rev-parse", "--path-format=absolute", "--git-path", name)).exists()

    def clean_at(expected):
        return (git("symbolic-ref", "--short", "HEAD") == wt.branch
                and git("rev-parse", "HEAD") == expected
                and not git("status", "--porcelain")
                and not marker("CHERRY_PICK_HEAD") and not marker("sequencer"))

    if not clean_at(head):
        raise desk.Ambiguous("Integration worktree differs from durable Desk head")
    try:
        git("cherry-pick", commit)
    except RuntimeError as exc:
        conflicted = bool(git("ls-files", "--unmerged"))
        if marker("CHERRY_PICK_HEAD"):
            git("cherry-pick", "--abort")
        if not clean_at(head):
            raise desk.Ambiguous("Could not restore integration worktree after cherry-pick") from exc
        return ("conflict" if conflicted else "failed"), None, str(exc)
    return "integrated", git("rev-parse", "HEAD"), ""


async def run(manifest: Manifest, run_id: str, state: dict, *, begin, end, smoke,
              resume=False) -> dict:
    with desk.local_lock(run_id) as lock_fd:
        try:
            return await _run(manifest, run_id, state, begin, end, smoke, resume, lock_fd)
        finally:
            await desk.Desk(run_id).recover(orphaned=True)


async def _run(manifest, run_id, state, begin, end, smoke, resume, lock_fd):
    if manifest.worktree != "git":
        raise ValueError("cooperative mode requires Git worktrees")
    plan = CooperativePlan.model_validate(state["task_spec"])
    _validate(plan)
    original = await worktree.resolve_commit(manifest.repo or "", state.get("base_ref") or "HEAD")
    source = state["plans"][0]
    items = {item.id: item for item in plan.items}
    indices = {item.id: i for i, item in enumerate(plan.items)}
    board = desk.Desk(run_id)
    use_external = manifest.external_workers
    if use_external and (not external.enabled() or manifest.backend != "local"):
        raise ValueError("external workers require local verification and installation credentials")
    specs = {k: item.model_dump() for k, item in items.items()}
    if use_external:
        for spec in specs.values():
            spec["external_workers"] = True
        await board.recover(orphaned=True, retry=resume)
    head = await board.initialize(original, specs)
    integration_path = Path(settings.runs_dir).resolve() / run_id / "work-integration"
    branch = f"swarm/{run_id}-integration"
    if integration_path.exists():
        integration = worktree.Worktree(str(integration_path), manifest.repo, "git", branch)
    elif head == original:
        integration = await worktree.create(manifest, run_id, "-integration", original)
    else:
        raise desk.Ambiguous("Integrated worktree is missing")
    markers = [Path((await _git(integration, "rev-parse", "--path-format=absolute",
                                "--git-path", name)).strip())
               for name in ("CHERRY_PICK_HEAD", "sequencer")]
    if (any(marker.exists() for marker in markers)
            or not await matches_commit(integration.path, head)
            or (await _git(integration, "symbolic-ref", "--short", "HEAD")).strip() != branch
            or await _git(integration, "status", "--porcelain")):
        raise desk.Ambiguous("Integration worktree differs from durable Desk head")

    if not use_external:
        await board.recover(orphaned=True, retry=resume)

    async def heartbeat(key, generation):
        while True:
            await asyncio.sleep(desk.LEASE_SECONDS / 3)
            if not await board.change(key, generation, "renew"):
                return

    async def produce(item: WorkItem, submitted=None) -> None:
        name = f"build:{item.id}"
        index = indices[item.id]
        wt = pulse = None
        try:
            slot = None if submitted else await pool.acquire("builder", run_id, name, model="codex:gpt-6.2-sol" if manifest.workflow == "software" else coding.builder_backend(index))
            outcome = "done"
            nid = None
            try:
                if submitted:
                    row, owner, agent_id = submitted, submitted["owner"], None
                else:
                    owner, agent_id = slot.name, slot.agent_id
                    claim = await board.claim(item.id, owner)
                    if not claim:
                        return
                    row, base = claim
                generation = row["generation"]
                pulse = asyncio.create_task(heartbeat(item.id, generation))
                if submitted:
                    base, files = await external.candidate(board, item.id, generation)
                wt = await worktree.create(manifest, run_id, f"-item-{item.id}-{generation}", base)
                nid = await begin(name, "builder", wt.path)
                before = None if submitted else guard.snapshot(wt.path)
                await handoff(run_id, source["node"], name, "work_item", item.summary,
                              from_slot=source.get("slot"), to_slot=owner,
                              from_agent_id=source.get("agent_id"), to_agent_id=agent_id,
                              work_item=row)
                prerequisites = await board.items() if item.depends_on else {}
                for dependency in item.depends_on:
                    await handoff(run_id, f"integrate:{dependency}", name, "prerequisite",
                                  f"{dependency} integrated at {prerequisites[dependency]['commit']}",
                                  to_slot=owner, to_agent_id=agent_id, work_item=row)
                spec = TaskSpec(goal=item.summary, summary=item.summary, focus_files=item.scope,
                                hints=[f"Project goal: {plan.goal}", item.acceptance,
                                       "Modify only the exact paths in FOCUS. Do not commit."])
                if memory := repair_memory.brief(state.get("repair_memory", [])):
                    spec.hints.append(memory)
                scope = dict(allow=manifest.allow, deny=manifest.deny, protected=manifest.protected)
                if submitted:
                    external.materialize(wt.path, files)
                    summary = f"External candidate for {item.id}"
                else:
                    result = await coding.build(manifest, wt, spec, None, run_id, 0, variant=index)
                    summary = result.summary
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
                await end(nid, name, "builder", "done", detail=summary)
                outcome = "done"
            except Exception as exc:
                outcome = "blocked" if isinstance(exc, guard.GuardError) else "failed"
                if nid:
                    await end(nid, name, "builder", outcome, detail=str(exc)[:1000])
                if pulse is None:
                    raise
                await board.change(item.id, generation, "release", failure=(outcome, exc))
                return
            finally:
                if slot:
                    await pool.release(slot, outcome)

            # Verification is part of this item's pipeline, not a batch graph edge.
            row = await board.change(item.id, generation, "renew" if submitted else "verify")
            if not row:
                return
            try:
                candidate = await smoke({"worktree": wt.path, "index": index, "source": name,
                                         "slot": owner, "agent_id": agent_id,
                                         "summary": summary, "work_item": row,
                                         "commit": commit, "changed": changed}, 0)
            except Exception as exc:
                await board.change(item.id, generation, "release", failure=("failed", exc))
                return
            if not candidate["passed"]:
                reason = candidate["metrics"].get("error") or "smoke gate failed"
                await board.change(item.id, generation, "release", failure=("failed", reason))
                return
            row = await board.change(item.id, generation, "verified", commit=commit)
            if not row:
                return
            await handoff(run_id, f"verify:smoke#0.{index}", f"integrate:{item.id}",
                          "verified_item", item.summary, work_item=row)
            await board.change(item.id, generation, "integrate",
                               publish=partial(_pick, integration, lock_fd))
        finally:
            if pulse:
                pulse.cancel()
                with suppress(asyncio.CancelledError):
                    await pulse
            if wt:
                await worktree.remove(wt)

    active: dict[asyncio.Task, WorkItem] = {}
    deadline = asyncio.get_running_loop().time() + settings.run_budget_s
    timed_out = False
    async with asyncio.TaskGroup() as group:
        while True:
            statuses = await board.items()
            if use_external:
                for item in plan.items:
                    row = statuses[item.id]
                    if row["status"] == "verifying" and item not in active.values():
                        active[group.create_task(produce(item, row))] = item
            pending = [item for item in plan.items if statuses[item.id]["status"] == "pending"
                       and item not in active.values()]
            for item in pending:
                deps = [statuses[dep]["status"] for dep in item.depends_on]
                if any(s in desk.FAILED for s in deps):
                    await board.claim(item.id, "")  # Atomically records a blocked prerequisite.
                elif not use_external and all(s == "integrated" for s in deps) and not any(
                    _overlap(a.scope, item.scope) for a in active.values()
                ):
                    active[group.create_task(produce(item))] = item
            if not active:
                if any(any(statuses[d]["status"] in desk.FAILED for d in item.depends_on)
                       for item in pending):
                    continue
                if use_external and (pending or any(
                    row["status"] == "building" for row in statuses.values()
                )):
                    if asyncio.get_running_loop().time() >= deadline:
                        timed_out = True
                        break
                    await asyncio.sleep(0.25)
                    continue
                break
            finished, _ = await asyncio.wait(
                active, return_when=asyncio.FIRST_COMPLETED, timeout=0.25 if use_external else None,
            )
            for task in finished:
                del active[task]

    if timed_out:
        raise desk.Interrupted("external work did not finish before the run budget")
    await board.recover()
    statuses = await board.items()
    if any(row["status"] == "interrupted" or (
        use_external and row["status"] in {"pending", "building"}
    ) for row in statuses.values()):
        raise desk.Interrupted("Desk item interrupted. Explicit resume required")
    head = await board.head()
    if not await matches_commit(integration.path, head):
        raise desk.Ambiguous("Integration worktree differs from durable Desk head")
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
