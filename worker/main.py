from __future__ import annotations

import asyncio
import json
import os
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel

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
    timeout_s: int = 300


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
    yield


app = FastAPI(title="agent-harness worker", lifespan=lifespan)


def auth(x_worker_token: str = Header(default="")) -> None:
    if x_worker_token != TOKEN:
        raise HTTPException(401, "bad worker token")


async def _run(job_id: str, job: Job) -> None:
    assert GPU_SLOTS is not None
    state = JOBS[job_id]
    state.status = "running"
    slot = await GPU_SLOTS.get()
    metrics_path = OUT / f"{job_id}.json"
    metrics_path.unlink(missing_ok=True)

    env = os.environ.copy()
    env.update(
        {
            "CUDA_VISIBLE_DEVICES": str(slot),
            "SWARM_RUN_ID": job.run_id,
            "SWARM_TIER": job.tier,
            "SWARM_METRICS": str(metrics_path),
            "SWARM_WORKTREE": job.cwd,
            "PYTHONUNBUFFERED": "1",
        }
    )

    try:
        proc = await asyncio.create_subprocess_shell(
            job.cmd,
            cwd=job.cwd,
            env=env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout=job.timeout_s)
        except TimeoutError:
            proc.kill()
            state.status = "error"
            state.error = f"timeout after {job.timeout_s}s"
            return

        state.log = (out + err).decode(errors="replace")[-20000:]
        if metrics_path.exists():
            state.metrics = json.loads(metrics_path.read_text())
            state.status = "done"
        else:
            state.status = "error"
            state.error = "verifier produced no metrics file"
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
