"""Installation-local cooperative worker orders. Only Desk owns the lease clock."""
from __future__ import annotations

import asyncio
import time
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from . import desk
from .config import settings
from .install import INSTALL_DIR
from .models import DeskItem, ExternalOrder, Run
from .tools import guard

MAX_BYTES = 512 * 1024


def enabled():
    return bool(settings.instance_id and settings.external_worker_tokens
                and Path(INSTALL_DIR).is_dir())


class Candidate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    files: dict[str, str | None] = Field(min_length=1, max_length=24)


class Rejected(ValueError):
    pass


async def _snapshot(repo, commit, paths):
    """Read exact tracked text inputs from Git, never from the live filesystem."""
    prefix = ["git", "-C", repo, "--literal-pathspecs"]

    async def git(*args):
        proc = await asyncio.create_subprocess_exec(
            *prefix, *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), 5)
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
        if proc.returncode:
            raise Rejected("could not read the assigned Git snapshot")
        return out

    # Look up ancestors too. A symlink or gitlink must never become a write path.
    parents = {p for path in paths for p in _parents(path)}
    files = dict.fromkeys(paths)
    remaining = MAX_BYTES
    groups: dict[int, list[str]] = {}
    for path in sorted(paths | parents):
        groups.setdefault(path.count("/"), []).append(path)
    entries = []
    for group in groups.values():
        listing = await git("ls-tree", "-l", "-z", commit, "--", *group)
        entries.extend(listing.split(b"\0")[:-1])
    for entry in entries:
        meta, name = entry.split(b"\t", 1)
        path = name.decode()
        mode, _, blob, size = meta.split()
        if path in parents and mode == b"040000" and path not in paths:
            continue
        if path not in files or path in parents or mode not in (b"100644", b"100755"):
            raise Rejected("work order inputs must be regular tracked files or absent paths")
        remaining -= int(size)
        if remaining < 0:
            raise Rejected("work order snapshot exceeds the size limit")
        try:
            files[path] = (await git("cat-file", "blob", blob.decode())).decode()
        except UnicodeDecodeError as exc:
            raise Rejected("work order inputs must be UTF-8 text") from exc
    return files


def _parents(path):
    while "/" in path:
        path = path.rsplit("/", 1)[0]
        yield path


async def operate(board, manifest, key, owner, action, generation=None, files=None):
    """Serialize authorization, expiry, ownership and candidate storage on Desk's fence."""
    async with board._transaction() as (session, journal, events):
        run = await session.get(Run, board.run_id)
        row = await session.get(DeskItem, (board.run_id, key)) if journal else None
        if (not run or run.project != manifest.name or run.status != "running"
                or not row or not row.spec.get("external_workers")):
            return None

        order = await session.get(ExternalOrder, (board.run_id, key))
        if action == "claim":
            now = time.time()
            if row.status != "pending" and not (
                row.status == "building" and row.expires_at <= now
            ):
                return None
            rows = await board._items(session)
            deps = {d: rows[d] for d in row.spec["depends_on"]}
            if any(dep.status != "integrated" for dep in deps.values()):
                return None
            scope = set(row.spec["scope"])
            guard.check({}, dict.fromkeys(scope, "changed"), allow=manifest.allow,
                        deny=manifest.deny, protected=manifest.protected)
            for other in rows.values():
                if (other is row or other.status not in desk.LIVE
                        or (other.status == "building" and other.expires_at <= now)):
                    continue
                if any(a == b or a.startswith(b + "/") or b.startswith(a + "/")
                       for a in scope for b in other.spec["scope"]):
                    return None
            inputs = scope.union(*(dep.spec["scope"] for dep in deps.values()))
            if any(part.casefold() == ".git" for path in inputs for part in Path(path).parts):
                raise Rejected("Git metadata is outside the work order")
            snapshot = await _snapshot(manifest.repo, journal.head, inputs)
            if row.status == "building":
                board._interrupt(session, events, row, "expire", "lease expired")
            row.status, row.owner, row.detail = "building", owner, ""
            row.generation += 1
            row.expires_at = time.time() + desk.LEASE_SECONDS
            if order is None:
                order = ExternalOrder(run_id=board.run_id, item_id=key)
                session.add(order)
            order.generation, order.base, order.snapshot = row.generation, journal.head, snapshot
            order.candidate = None
            board._event(session, events, row, "claim")
            return dict(desk.view(row), run_id=board.run_id, project=run.project,
                        base_commit=order.base, input_snapshot=snapshot,
                        dependencies={d: dep.commit for d, dep in deps.items()})

        now = time.time()
        if (row.status != "building" or row.owner != owner or row.generation != generation
                or row.expires_at <= now or order is None or order.generation != generation):
            return None
        if action == "submit":
            if set(files) - set(row.spec["scope"]):
                raise Rejected("candidate changes paths outside the assigned scope")
            guard.check({}, dict.fromkeys(files, "changed"), allow=manifest.allow,
                        deny=manifest.deny, protected=manifest.protected)
            if sum(len(value.encode("utf-8")) for value in files.values()
                   if value is not None) > MAX_BYTES:
                raise Rejected("candidate exceeds the size limit")
            changes = {path: value for path, value in files.items() if order.snapshot[path] != value}
            if not changes:
                raise Rejected("candidate makes no changes to the assigned snapshot")
            order.candidate = changes
            row.status = "verifying"
            board._event(session, events, row, "submit")
        row.expires_at = now + desk.LEASE_SECONDS
        return desk.view(row)


async def candidate(board, key, generation):
    async with desk.Session() as session:
        order = await session.get(ExternalOrder, (board.run_id, key))
        if order is None or order.generation != generation or not order.candidate:
            raise Rejected("missing candidate for the assigned generation")
        return order.base, order.candidate


def materialize(root, files):
    for relative, contents in files.items():
        path = Path(root, relative)
        if any(Path(root, parent).is_symlink() for parent in _parents(relative)):
            raise Rejected("candidate path traverses a symlink")
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise Rejected("candidate must change only regular files")
        if contents is None:
            path.unlink()
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(contents.encode("utf-8"))
