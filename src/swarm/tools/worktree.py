from __future__ import annotations

import asyncio
import difflib
import shutil
from dataclasses import dataclass
from pathlib import Path

from ..config import settings
from ..schemas import Manifest
from .guard import snapshot

IGNORE = shutil.ignore_patterns(".git", "__pycache__", ".venv", "venv", "node_modules", "runs")


@dataclass
class Worktree:
    path: str
    repo: str
    mode: str
    branch: str | None = None
    base_ref: str | None = None


async def _run(cmd: list[str], cwd: str | None = None, timeout: int = 180) -> str:
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        cwd=cwd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    if proc.returncode != 0:
        raise RuntimeError(f"{' '.join(cmd)} failed: {err.decode()[-2000:]}")
    return out.decode(errors="replace")


async def resolve_commit(repo: str, ref: str = "HEAD") -> str:
    return (await _run(["git", "-C", repo, "rev-parse", "--verify", f"{ref}^{{commit}}"])).strip()


async def create(
    manifest: Manifest, run_id: str, suffix: str = "", base_ref: str | None = None
) -> Worktree:
    if not manifest.repo:
        raise ValueError(f"profile {manifest.name} has no repo")
    repo = Path(manifest.repo).resolve()
    path = Path(settings.runs_dir).resolve() / run_id / f"work{suffix}"
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        shutil.rmtree(path)

    if manifest.worktree == "git":
        base_ref = await resolve_commit(str(repo), base_ref or "HEAD")
        branch = f"swarm/{run_id}{suffix}"
        await _run(["git", "-C", str(repo), "worktree", "add", "-b", branch, str(path), base_ref or "HEAD"])
        return Worktree(path=str(path), repo=str(repo), mode="git", branch=branch, base_ref=base_ref)

    shutil.copytree(repo, path, ignore=IGNORE)
    return Worktree(path=str(path), repo=str(repo), mode="copy")


async def remove(wt: Worktree) -> None:
    if wt.mode == "git":
        try:
            await _run(["git", "-C", wt.repo, "worktree", "remove", "--force", wt.path])
        except Exception:
            shutil.rmtree(wt.path, ignore_errors=True)
    else:
        shutil.rmtree(wt.path, ignore_errors=True)


async def diff(wt: Worktree) -> str:
    if wt.mode == "git":
        await _run(["git", "-C", wt.path, "add", "-N", "."])
        return await _run(["git", "-C", wt.path, "diff", wt.base_ref or "HEAD"])

    before = snapshot(wt.repo)
    after = snapshot(wt.path)
    chunks: list[str] = []
    for rel in sorted(set(before) | set(after)):
        if before.get(rel) == after.get(rel):
            continue
        old_path = Path(wt.repo) / rel
        new_path = Path(wt.path) / rel
        try:
            old = old_path.read_text().splitlines(keepends=True) if old_path.exists() else []
            new = new_path.read_text().splitlines(keepends=True) if new_path.exists() else []
        except UnicodeDecodeError:
            chunks.append(f"binary file changed: {rel}\n")
            continue
        chunks.extend(
            difflib.unified_diff(old, new, fromfile=f"a/{rel}", tofile=f"b/{rel}", n=3)
        )
    text = "".join(chunks)
    return text[:200_000]


async def changed_files(wt: Worktree) -> list[str]:
    if wt.mode == "git":
        await _run(["git", "-C", wt.path, "add", "-N", "."])
        out = await _run(["git", "-C", wt.path, "diff", "--name-only", "-z",
                          "--no-renames", wt.base_ref or "HEAD"])
        return [path for path in out.split("\0") if path]
    before = snapshot(wt.repo)
    after = snapshot(wt.path)
    return sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))
