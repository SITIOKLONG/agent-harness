from __future__ import annotations

import asyncio
import re
import shlex
from dataclasses import dataclass
from pathlib import Path

from ..config import settings
from ..schemas import Manifest, TaskSpec
from .worktree import Worktree


@dataclass
class BuildResult:
    summary: str
    backend: str
    stdout: str = ""


def _prompt(manifest: Manifest, spec: TaskSpec, error: str | None) -> str:
    allow = ", ".join(manifest.allow) or "(anything not denied)"
    rules = manifest.invariants.strip() or "Make a minimal, explainable change."
    return f"""You are the BUILDER in an automated research harness.

GOAL: {spec.goal}
TASK: {spec.summary or manifest.description}
FOCUS: {", ".join(spec.focus_files) or "(your choice, inside the allow-list)"}
HINTS: {"; ".join(spec.hints) or "(none)"}

HARD RULES:
{rules}
- You may only modify: {allow}
- Never modify the verifier, evaluation code, protected files, or data.
- Make the smallest change that could improve the score.
- Do not run long training or full evaluations. A smoke check is enough.
- When done, print a 5-line summary of what you changed and why.

Previous failure to fix:
{error or "(none)"}
"""


async def build(
    manifest: Manifest,
    wt: Worktree,
    spec: TaskSpec,
    error: str | None,
    run_id: str,
    attempt: int,
) -> BuildResult:
    if settings.builder_backend == "mock":
        notes = Path(wt.path) / "notes"
        notes.mkdir(parents=True, exist_ok=True)
        delta = 0.04 * (attempt + 1)
        (notes / "improvement.txt").write_text(f"{delta:.4f}\n")
        (notes / f"attempt-{attempt}.md").write_text(
            f"# mock builder attempt {attempt}\n\ndelta={delta}\n", encoding="utf-8"
        )
        model = Path(wt.path) / "model.py"
        if model.exists():
            text = model.read_text(encoding="utf-8")
            text = re.sub(
                r"^IMPROVEMENT\s*=\s*[0-9.]+\s*$",
                f"IMPROVEMENT = {delta:.4f}",
                text,
                flags=re.MULTILINE,
            )
            model.write_text(text, encoding="utf-8")
        return BuildResult(
            summary=f"mock builder: IMPROVEMENT -> {delta:.2f} (real code delta)",
            backend="mock",
        )

    if settings.builder_backend != "codex":
        raise ValueError(f"unknown builder backend: {settings.builder_backend}")

    out_dir = Path(settings.runs_dir).resolve() / run_id
    out_dir.mkdir(parents=True, exist_ok=True)
    last = out_dir / f"last-{attempt}.txt"
    prompt = _prompt(manifest, spec, error)

    args = [
        settings.codex_bin,
        "exec",
        "--ephemeral",
        "--skip-git-repo-check",
        "-s",
        "workspace-write",
        "-C",
        wt.path,
        "-o",
        str(last),
        "--json",
        prompt,
    ]
    if settings.codex_extra_args:
        args[1:1] = shlex.split(settings.codex_extra_args)

    import os

    env = os.environ.copy()
    if settings.codex_home:
        env["CODEX_HOME"] = settings.codex_home

    proc = await asyncio.create_subprocess_exec(
        *args,
        cwd=wt.path,
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        out, err = await asyncio.wait_for(
            proc.communicate(), timeout=settings.builder_timeout_s
        )
    except TimeoutError:
        proc.kill()
        return BuildResult(summary="builder timed out", backend="codex", stdout="")

    stdout = out.decode(errors="replace")
    stderr = err.decode(errors="replace")
    summary = last.read_text(errors="replace") if last.exists() else stdout[-4000:]
    if proc.returncode != 0 and not summary:
        summary = f"codex failed ({proc.returncode}): {stderr[-2000:]}"
    return BuildResult(summary=summary[-8000:], backend="codex", stdout=stdout[-4000:])
