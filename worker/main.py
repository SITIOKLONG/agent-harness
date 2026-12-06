from __future__ import annotations

import asyncio
import hmac
import json
import os
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

from swarm.schemas import Metrics
from swarm.tools.process import communicate
from swarm.tools.verify import _metrics_from_text, _passed_junit, verifier_env

TOKEN = os.environ.get("WORKER_TOKEN", "change-me")
SLOTS = int(os.environ.get("WORKER_SLOTS", "3"))
OUT = Path(os.environ.get("WORKER_OUT", "/tmp/agent-harness-worker"))
OUT.mkdir(parents=True, exist_ok=True)

GPU_SLOTS: asyncio.Queue[int] | None = None
TASKS: set[asyncio.Task] = set()


class Job(BaseModel):
    project: str
    tier: str
    run_id: str
    cwd: str
    cmd: str
    timeout_s: int = Field(default=300, ge=1)
    attempt: int = Field(default=0, ge=0)
    benchmark_role: Literal["parent", "candidate"] = "candidate"
    benchmark_seeds: list[int] = Field(default_factory=list, max_length=24)


class JobState(BaseModel):
    id: str
    status: str = "queued"
    metrics: dict | None = None
    error: str | None = None
    log: str = ""


JOBS: dict[str, JobState] = {}


@asynccontextmanager
async def lifespan(app: FastAPI):
    global GPU_SLOTS
    GPU_SLOTS = asyncio.Queue()
    for i in range(SLOTS):
        GPU_SLOTS.put_nowait(i)
    try:
        yield
    finally:
        tasks = tuple(TASKS)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


app = FastAPI(title="agent-harness worker", lifespan=lifespan)


def auth(x_worker_token: str = Header(default="")) -> None:
    if not TOKEN or TOKEN == "change-me":
        raise HTTPException(503, "worker token is not configured")
    if not hmac.compare_digest(x_worker_token.encode(), TOKEN.encode()):
        raise HTTPException(401, "bad worker token")


async def _run(job_id: str, job: Job) -> None:
    assert GPU_SLOTS is not None
    state = JOBS[job_id]
    try:
        slot = await asyncio.wait_for(GPU_SLOTS.get(), timeout=60)
    except TimeoutError:
        state.status = "error"
        state.error = "no GPU slot available within worker queue budget"
        return
    except asyncio.CancelledError:
        state.status, state.error = "error", "worker stopped while waiting for a slot"
        raise
    state.status = "running"

    try:
        metrics_path = OUT / f"{job_id}.json"
        junit_path = OUT / f"{job_id}.xml"
        metrics_path.unlink(missing_ok=True)
        junit_path.unlink(missing_ok=True)
        env = verifier_env()
        env.update(
            {
                "CUDA_VISIBLE_DEVICES": str(slot),
                "SWARM_RUN_ID": job.run_id,
                "SWARM_TIER": job.tier,
                "SWARM_ATTEMPT": str(job.attempt),
                "SWARM_BENCHMARK_ROLE": job.benchmark_role,
                "SWARM_BENCHMARK_SEEDS": json.dumps(job.benchmark_seeds),
                "SWARM_METRICS": str(metrics_path),
                "SWARM_JUNIT_XML": str(junit_path),
                "SWARM_WORKTREE": job.cwd,
                "PYTHONUNBUFFERED": "1",
            }
        )
        proc = await asyncio.create_subprocess_shell(
            job.cmd,
            cwd=job.cwd,
            env=env,
            start_new_session=True,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            out, err = await communicate(proc, job.timeout_s)
        except TimeoutError:
            state.status = "error"
            state.error = f"timeout after {job.timeout_s}s"
            return

        state.log = (out + err).decode(errors="replace")[-20000:]
        if proc.returncode != 0:
            state.status = "error"
            state.error = f"verifier exited {proc.returncode}"
        else:
            metrics = (Metrics.model_validate_json(metrics_path.read_text()) if metrics_path.exists()
                       else _metrics_from_text(out.decode(errors="replace")))
            metrics.run_id, metrics.tier = job.run_id, job.tier
            metrics.verified_checks = _passed_junit(junit_path, job.cwd)
            state.metrics = metrics.model_dump()
            state.status = "done"
    except asyncio.CancelledError:
        state.status, state.error = "error", "worker stopped while running verifier"
        raise
    except Exception as exc:
        state.status = "error"
        state.error = str(exc)
    finally:
        GPU_SLOTS.put_nowait(slot)


@app.get("/health")
async def health():
    return {"ok": True, "slots": SLOTS, "jobs": len(JOBS)}


@app.post("/jobs", dependencies=[Depends(auth)])
async def submit(job: Job):
    job_id = uuid.uuid4().hex[:12]
    JOBS[job_id] = JobState(id=job_id)
    task = asyncio.create_task(_run(job_id, job))
    TASKS.add(task)
    task.add_done_callback(TASKS.discard)
    return {"id": job_id}


@app.get("/jobs/{job_id}", dependencies=[Depends(auth)])
async def get_job(job_id: str):
    state = JOBS.get(job_id)
    if not state:
        raise HTTPException(404, "job not found")
    return state.model_dump()


@app.get("/jobs", dependencies=[Depends(auth)])
async def list_jobs():
    return [s.model_dump() for s in JOBS.values()]
