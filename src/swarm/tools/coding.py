from __future__ import annotations

import asyncio
import os
import re
import shlex
from dataclasses import dataclass
from pathlib import Path

from ..config import Settings, settings
from ..schemas import Manifest, TaskSpec
from .worktree import Worktree


@dataclass
class BuildResult:
    summary: str
    backend: str
    stdout: str = ""


def _builder_env() -> dict[str, str]:
    # Model subprocesses are builders, not nested harness control planes.
    control = {name.upper() for name in Settings.model_fields} - {"DEEPSEEK_API_KEY"}
    return {key: value for key, value in os.environ.items()
            if key.upper() not in control and not key.startswith("SWARM_")}


def _backends() -> list[str]:
    items = [b.strip() for b in settings.builder_backends.split(",") if b.strip()]
    return items or [settings.builder_backend]


def _prompt(manifest: Manifest, spec: TaskSpec, error: str | None, variant: int) -> str:
    allow = ", ".join(manifest.allow) or "(anything not denied)"
    rules = manifest.invariants.strip() or "Make a minimal, explainable change."
    return f"""You are BUILDER VARIANT {variant} in an automated research harness.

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


def _mock(wt: Worktree, attempt: int, variant: int) -> BuildResult:
    notes = Path(wt.path) / "notes"
    notes.mkdir(parents=True, exist_ok=True)
    delta = 0.03 * (attempt + 1) + 0.02 * variant
    (notes / "improvement.txt").write_text(f"{delta:.4f}\n")
    (notes / f"attempt-{attempt}-v{variant}.md").write_text(
        f"# mock builder attempt {attempt} variant {variant}\n\ndelta={delta}\n",
        encoding="utf-8",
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
        summary=f"mock builder v{variant}: IMPROVEMENT -> {delta:.2f}",
        backend="mock",
    )


async def _codex(
    manifest: Manifest, wt: Worktree, spec: TaskSpec, error: str | None, run_id: str, attempt: int, variant: int
) -> BuildResult:
    out_dir = Path(settings.runs_dir).resolve() / run_id
    out_dir.mkdir(parents=True, exist_ok=True)
    last = out_dir / f"last-{attempt}-{variant}.txt"
    prompt = _prompt(manifest, spec, error, variant)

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

    env = _builder_env()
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
        return BuildResult(summary="codex builder timed out", backend="codex")

    stdout = out.decode(errors="replace")
    stderr = err.decode(errors="replace")
    summary = last.read_text(errors="replace") if last.exists() else stdout[-4000:]
    if proc.returncode != 0 and not summary:
        summary = f"codex failed ({proc.returncode}): {stderr[-2000:]}"
    return BuildResult(summary=summary[-8000:], backend="codex", stdout=stdout[-4000:])


async def _opencode(
    manifest: Manifest, wt: Worktree, spec: TaskSpec, error: str | None, run_id: str, attempt: int, variant: int
) -> BuildResult:
    prompt = _prompt(manifest, spec, error, variant)
    base = [
        settings.opencode_bin,
        "run",
        "--model",
        settings.opencode_model,
        "--auto",
        "--format",
        "json",
        prompt,
    ]
    env = _builder_env()
    env.setdefault("HOME", os.path.expanduser("~"))

    for extra in (["--standalone"], []):
        args = [base[0], *extra, *base[1:]]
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
            return BuildResult(summary="opencode builder timed out", backend="opencode")
        stdout = out.decode(errors="replace")
        stderr = err.decode(errors="replace")
        if proc.returncode == 0:
            return BuildResult(
                summary=stdout[-6000:] or "opencode builder finished",
                backend="opencode",
                stdout=stdout[-4000:],
            )
        if extra and proc.returncode != 0:
            continue
        return BuildResult(
            summary=f"opencode failed ({proc.returncode}): {stderr[-3000:]}",
            backend="opencode",
            stdout=stdout[-4000:],
        )
    return BuildResult(summary="opencode builder failed", backend="opencode")


async def build(
    manifest: Manifest,
    wt: Worktree,
    spec: TaskSpec,
    error: str | None,
    run_id: str,
    attempt: int,
    variant: int = 0,
) -> BuildResult:
    if settings.builder_backend == "mock":
        return _mock(wt, attempt, variant)

    backends = _backends()
    backend = backends[variant % len(backends)]
    if backend == "mock":
        return _mock(wt, attempt, variant)
    if backend == "codex":
        return await _codex(manifest, wt, spec, error, run_id, attempt, variant)
    if backend in {"opencode", "deepseek"}:
        return await _opencode(manifest, wt, spec, error, run_id, attempt, variant)
    raise ValueError(f"unknown builder backend: {backend}")
