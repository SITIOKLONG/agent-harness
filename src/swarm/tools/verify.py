from __future__ import annotations

import asyncio
import json
import os
import xml.etree.ElementTree as ET
from pathlib import Path

import httpx

from ..config import Settings, settings
from ..schemas import Manifest, Metrics
from .process import communicate

_POLL_INTERVAL_S = 2


def verifier_env() -> dict[str, str]:
    """Verifiers run candidate code. They need CUDA/path settings, not control-plane credentials."""
    control = {name.upper() for name in Settings.model_fields}
    control.update({"OPENAI_API_KEY", "ANTHROPIC_API_KEY", "CODEX_SESSION_ID", "CODEX_THREAD_ID"})
    return {k: v for k, v in os.environ.items()
            if k.upper() not in control and not k.startswith("SWARM_")}


def _metrics_from_text(text: str) -> Metrics:
    text = text.strip()
    if not text:
        return Metrics(passed=False, error="verifier produced no output")
    for line in reversed(text.splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                return Metrics(**json.loads(line))
            except Exception:
                continue
    try:
        return Metrics(**json.loads(text))
    except Exception as exc:
        return Metrics(passed=False, error=f"cannot parse metrics: {exc}")


def _passed_junit(path: Path, worktree: str | Path | None = None) -> list[str]:
    try:
        if path.stat().st_size > 2_000_000:
            return []
        tree = ET.parse(path)
    except (OSError, ET.ParseError):
        return []
    root = Path(worktree).resolve() if worktree else None
    passed = set()
    for case in tree.iter("testcase"):
        name = case.get("name")
        if not name or any(child.tag in {"failure", "error", "skipped"} for child in case):
            continue
        owner = case.get("classname", "")
        check = f"{owner}::{name}"
        # xunit2 only provides a dotted classname. In xunit1 the runner also
        # records the Python source, distinguishing a module from a namesake class.
        file = case.get("file")
        if file and root:
            try:
                source = (root / file).resolve(strict=True)
                relative = source.relative_to(root)
            except (ValueError, OSError, RuntimeError):
                continue
            if source.suffix != ".py" or not source.is_file():
                continue
            module = "." + relative.with_suffix("").as_posix().replace("/", ".") + "."
            qualified = "." + owner + "."
            if qualified.count(module) == 1:
                classes = qualified.split(module, 1)[1].strip(".").replace(".", "::")
                check = "::".join(part for part in (relative.as_posix(), classes, name) if part)
            else:
                # Classname prefixes can vary between runners. Retain the full
                # name for identification but take the module only from the file.
                check = f"{relative.as_posix()}::{owner}::{name}"
        if len(check) <= 512:
            passed.add(check)
    return sorted(passed)[:250]


async def _run_worker(
    manifest: Manifest, tier: str, run_id: str, worktree: str, role: str, attempt: int,
) -> Metrics:
    url = (manifest.worker_url or settings.worker_url).rstrip("/")
    if not url:
        return Metrics(passed=False, error="worker_url is not configured")
    payload = {
        "project": manifest.name,
        "tier": tier,
        "run_id": run_id,
        "cwd": worktree,
        "attempt": attempt,
        "benchmark_role": role,
        "benchmark_seeds": manifest.paired_benchmark.seeds if manifest.paired_benchmark else [],
        "cmd": manifest.verify[tier],
        "timeout_s": manifest.tier_timeout(tier),
    }
    headers = {"X-Worker-Token": settings.worker_token}
    try:
        async with asyncio.timeout(manifest.tier_timeout(tier) + 65):
            async with httpx.AsyncClient(timeout=30, trust_env=False) as client:
                resp = await client.post(f"{url}/jobs", json=payload, headers=headers)
                resp.raise_for_status()
                job_id = resp.json()["id"]
                while True:
                    resp = await client.get(f"{url}/jobs/{job_id}", headers=headers)
                    resp.raise_for_status()
                    job = resp.json()
                    if job["status"] == "error":
                        return Metrics(passed=False, error=job.get("error") or "worker error")
                    if job["status"] == "done":
                        metrics = Metrics.model_validate(job["metrics"])
                        metrics.run_id, metrics.tier = run_id, tier
                        return metrics
                    if job["status"] not in {"queued", "running"}:
                        return Metrics(passed=False, error="worker reported an unknown job status")
                    await asyncio.sleep(_POLL_INTERVAL_S)
    except TimeoutError:
        return Metrics(passed=False, error="worker job timed out")
    except httpx.HTTPStatusError as exc:
        return Metrics(passed=False, error=f"worker HTTP failure ({exc.response.status_code})")
    except httpx.HTTPError as exc:
        return Metrics(passed=False, error=f"worker transport unavailable ({type(exc).__name__})")
    except (ValueError, KeyError, TypeError) as exc:
        return Metrics(passed=False, error=f"worker response invalid ({type(exc).__name__})")


async def run(
    manifest: Manifest,
    tier: str,
    run_id: str,
    worktree: str,
    attempt: int = 0,
    candidate: int | None = None,
    role: str = "candidate",
) -> Metrics:
    cmd = manifest.verify.get(tier)
    if not cmd:
        return Metrics(passed=False, error=f"no verify command for tier {tier}")

    if manifest.backend == "worker":
        return await _run_worker(manifest, tier, run_id, worktree, role, attempt)

    out_dir = Path(settings.runs_dir).resolve() / run_id
    out_dir.mkdir(parents=True, exist_ok=True)
    suffix = f"-{candidate}" if candidate is not None else ""
    if role == "parent":
        suffix += "-parent"
    metrics_path = out_dir / f"metrics-{tier}-{attempt}{suffix}.json"
    if metrics_path.exists():
        metrics_path.unlink()
    junit_path = out_dir / f"checks-{tier}-{attempt}{suffix}.xml"
    junit_path.unlink(missing_ok=True)

    env = verifier_env()
    env.update(
        {
            "SWARM_RUN_ID": run_id,
            "SWARM_TIER": tier,
            "SWARM_BENCHMARK_ROLE": role,
            "SWARM_BENCHMARK_SEEDS": json.dumps(manifest.paired_benchmark.seeds if manifest.paired_benchmark else []),
            "SWARM_ATTEMPT": str(attempt),
            "SWARM_METRICS": str(metrics_path),
            "SWARM_JUNIT_XML": str(junit_path),
            "SWARM_WORKTREE": worktree,
            "SWARM_REPO": str(Path(manifest.repo).resolve()) if manifest.repo else "",
            "SWARM_RUNS_DIR": str(Path(settings.runs_dir).resolve()),
            "PYTHONUNBUFFERED": "1",
        }
    )

    try:
        proc = await asyncio.create_subprocess_shell(
            cmd, cwd=worktree, env=env, start_new_session=True,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
    except OSError as exc:
        return Metrics(passed=False, error=f"verify {tier} could not start: {exc}")
    try:
        out, err = await communicate(proc, manifest.tier_timeout(tier))
    except TimeoutError:
        return Metrics(passed=False, error=f"verify {tier} timed out")

    stdout = out.decode(errors="replace")
    stderr = err.decode(errors="replace")

    if proc.returncode != 0:
        return Metrics(passed=False, error=f"verify {tier} exited {proc.returncode}: {(stderr or stdout)[-1600:]}")

    if metrics_path.exists():
        try:
            data = json.loads(metrics_path.read_text())
            data["run_id"], data["tier"] = run_id, tier
            data["verified_checks"] = _passed_junit(junit_path, worktree)
            return Metrics(**data)
        except Exception as exc:
            return Metrics(passed=False, error=f"bad metrics file: {exc}")

    metrics = _metrics_from_text(stdout)
    metrics.run_id, metrics.tier = run_id, tier
    metrics.verified_checks = _passed_junit(junit_path, worktree)
    if not metrics.passed and not metrics.error:
        metrics.error = stderr[-2000:] or stdout[-2000:]
    return metrics
