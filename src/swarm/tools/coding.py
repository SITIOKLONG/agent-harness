from __future__ import annotations

import asyncio
import json
import os
import re
import shlex
from dataclasses import dataclass
from pathlib import Path

from ..config import Settings, settings
from ..schemas import Manifest, TaskSpec
from .process import communicate
from .worktree import Worktree


@dataclass
class BuildResult:
    summary: str
    backend: str
    stdout: str = ""


class BuilderUnavailable(RuntimeError):
    """A timeout, tool startup failure, or unsuccessful model subprocess."""


async def _communicate(proc, backend: str, timeout: float, input_data: bytes | None = None):
    try:
        return await communicate(proc, timeout, input_data)
    except TimeoutError as exc:
        raise BuilderUnavailable(f"{backend} builder timed out after {timeout:g}s") from exc


async def _spawn(backend: str, args: list[str], **options) -> asyncio.subprocess.Process:
    try:
        return await asyncio.create_subprocess_exec(
            *args, start_new_session=True, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, **options,
        )
    except OSError as exc:
        raise BuilderUnavailable(f"{backend} could not start: {exc}") from exc


def _builder_env() -> dict[str, str]:
    # Model subprocesses are builders, not nested harness control planes.
    control = {name.upper() for name in Settings.model_fields} - {"DEEPSEEK_API_KEY"}
    control.update({"CODEX_SESSION_ID", "CODEX_THREAD_ID", "CODEX_TOOL_CALL_ID", "CODEX_PERMISSION_PROFILE"})
    return {key: value for key, value in os.environ.items()
            if key.upper() not in control and not key.startswith(("SWARM_", "FLEET_"))}


def _backends() -> list[str]:
    items = [b.strip() for b in settings.builder_backends.split(",") if b.strip()]
    return items or [settings.builder_backend]


def builder_backend(variant: int) -> str:
    backends = _backends()
    return backends[variant % len(backends)]


def _reported_failure(stdout: str, backend: str) -> str | None:
    """Do not treat a provider's terminal error event as a successful CLI run."""
    terminal = None
    failed, finished = (
        ({"turn.failed"}, {"turn.completed"}) if backend == "codex" else ({"error"}, {"step_finish"})
    )
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        kind = event.get("type")
        if not isinstance(kind, str):
            continue
        if kind in failed:
            terminal = f"{backend} reported a terminal {kind} event"
        elif kind in finished:
            terminal = None
    return terminal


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
- Leave changes in the worktree. Do not commit or change Git branches.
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
    last.unlink(missing_ok=True)
    prompt = _prompt(manifest, spec, error, variant)

    args = [
        settings.codex_bin,
        "-a",
        "never",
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
        "-",
    ]
    if manifest.workflow == "software":
        args[-1:-1] = ["-m", "gpt-6.2-sol"]
    if settings.codex_extra_args:
        args[1:1] = shlex.split(settings.codex_extra_args)

    env = _builder_env()
    if settings.codex_home:
        env["CODEX_HOME"] = settings.codex_home

    proc = await _spawn(
        "codex", args,
        cwd=wt.path,
        env=env,
        stdin=asyncio.subprocess.PIPE,
    )
    out, err = await _communicate(proc, "codex", settings.builder_timeout_s, prompt.encode())

    stdout = out.decode(errors="replace")
    stderr = err.decode(errors="replace")
    summary = last.read_text(errors="replace") if last.exists() else stdout[-4000:]
    if proc.returncode != 0:
        raise BuilderUnavailable(f"codex failed ({proc.returncode}): {stderr[-900:] or stdout[-900:]}")
    if failure := _reported_failure(stdout, "codex"):
        raise BuilderUnavailable(failure)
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

    deadline = asyncio.get_running_loop().time() + settings.builder_timeout_s
    for extra in (["--standalone"], []):
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            raise BuilderUnavailable("opencode exhausted the total builder budget")
        args = [base[0], *extra, *base[1:]]
        proc = await _spawn(
            "opencode", args, cwd=wt.path, env=env, stdin=asyncio.subprocess.DEVNULL,
        )
        out, err = await _communicate(proc, "opencode", remaining)
        stdout = out.decode(errors="replace")
        stderr = err.decode(errors="replace")
        if proc.returncode == 0:
            if failure := _reported_failure(stdout, "opencode"):
                raise BuilderUnavailable(failure)
            return BuildResult(summary=stdout[-6000:] or "opencode builder finished",
                               backend="opencode", stdout=stdout[-4000:])
        diagnostic = (stderr or stdout)[-1400:]
        unsupported = re.search(r"(?:unknown|unrecognized) (?:option|argument)[^\n]*standalone",
                                diagnostic, re.IGNORECASE)
        if extra and unsupported:
            continue  # Compatibility fallback only, not another full attempt after an outage.
        raise BuilderUnavailable(f"opencode failed ({proc.returncode}): {diagnostic}")
    raise BuilderUnavailable("opencode builder failed")


async def build(
    manifest: Manifest,
    wt: Worktree,
    spec: TaskSpec,
    error: str | None,
    run_id: str,
    attempt: int,
    variant: int = 0,
) -> BuildResult:
    backend = "codex" if manifest.workflow == "software" else builder_backend(variant)
    if backend == "mock":
        if manifest.paired_benchmark:
            raise BuilderUnavailable("A research benchmark requires a real builder, not mock")
        return _mock(wt, attempt, variant)
    if backend == "codex":
        return await _codex(manifest, wt, spec, error, run_id, attempt, variant)
    if backend in {"opencode", "deepseek"}:
        return await _opencode(manifest, wt, spec, error, run_id, attempt, variant)
    raise BuilderUnavailable(f"unknown builder backend: {backend}")
