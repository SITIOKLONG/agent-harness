from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

import httpx

from ..config import settings
from ..schemas import Manifest, Metrics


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


async def _run_worker(manifest: Manifest, tier: str, run_id: str, worktree: str) -> Metrics:
    url = (manifest.worker_url or settings.worker_url).rstrip("/")
    if not url:
        return Metrics(passed=False, error="worker_url is not configured")
    payload = {
        "project": manifest.name,
        "tier": tier,
        "run_id": run_id,
        "cwd": worktree,
        "cmd": manifest.verify[tier],
        "timeout_s": manifest.tier_timeout(tier),
    }
    headers = {"X-Worker-Token": settings.worker_token}
    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.post(f"{url}/jobs", json=payload, headers=headers)
        resp.raise_for_status()
        job_id = resp.json()["id"]
        deadline = asyncio.get_event_loop().time() + manifest.tier_timeout(tier) + 60
        while True:
            if asyncio.get_event_loop().time() > deadline:
                return Metrics(passed=False, error="worker job timed out")
            await asyncio.sleep(2)
            job = (await client.get(f"{url}/jobs/{job_id}", headers=headers)).json()
            if job["status"] in {"done", "error"}:
                if job["status"] == "error":
                    return Metrics(passed=False, error=job.get("error", "worker error"))
                return Metrics(**job["metrics"])


async def run(
    manifest: Manifest,
    tier: str,
    run_id: str,
    worktree: str,
    attempt: int = 0,
    candidate: int | None = None,
) -> Metrics:
    cmd = manifest.verify.get(tier)
    if not cmd:
        return Metrics(passed=False, error=f"no verify command for tier {tier}")

    if manifest.backend == "worker":
        return await _run_worker(manifest, tier, run_id, worktree)

    out_dir = Path(settings.runs_dir).resolve() / run_id
    out_dir.mkdir(parents=True, exist_ok=True)
    suffix = f"-{candidate}" if candidate is not None else ""
    metrics_path = out_dir / f"metrics-{tier}-{attempt}{suffix}.json"
    if metrics_path.exists():
        metrics_path.unlink()

    env = os.environ.copy()
    env.update(
        {
            "SWARM_RUN_ID": run_id,
            "SWARM_TIER": tier,
            "SWARM_ATTEMPT": str(attempt),
            "SWARM_METRICS": str(metrics_path),
            "SWARM_WORKTREE": worktree,
            "SWARM_REPO": str(Path(manifest.repo).resolve()) if manifest.repo else "",
            "SWARM_RUNS_DIR": str(Path(settings.runs_dir).resolve()),
            "PYTHONUNBUFFERED": "1",
        }
    )

    proc = await asyncio.create_subprocess_shell(
        cmd,
        cwd=worktree,
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        out, err = await asyncio.wait_for(
            proc.communicate(), timeout=manifest.tier_timeout(tier)
        )
    except TimeoutError:
        proc.kill()
        return Metrics(passed=False, error=f"verify {tier} timed out")

    stdout = out.decode(errors="replace")
    stderr = err.decode(errors="replace")

    if metrics_path.exists():
        try:
            data = json.loads(metrics_path.read_text())
            data.setdefault("run_id", run_id)
            data.setdefault("tier", tier)
            return Metrics(**data)
        except Exception as exc:
            return Metrics(passed=False, error=f"bad metrics file: {exc}")

    metrics = _metrics_from_text(stdout)
    if not metrics.passed and not metrics.error:
        metrics.error = stderr[-2000:] or stdout[-2000:]
    return metrics
