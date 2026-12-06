from __future__ import annotations

import asyncio
import base64
import hmac
import logging
import mimetypes
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles

from .. import self_review, task_queue
from ..config import settings
from ..evolution_audit import watch as watch_evolution
from ..db import init_db
from ..desk import recover_orphans
from ..graph import close_checkpointer, init_checkpointer
from ..rsi import recover_campaigns
from ..store import recover_agents, recover_runs
from ..deployment_control import MaintenanceBusy, wake_after_expiry
from . import host_deployments
from .routes import router
from .workers import PREFIX as WORKER_PREFIX
from .workers import router as worker_router

logging.basicConfig(level=settings.log_level.upper())


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    await recover_runs()
    await recover_orphans()
    await recover_campaigns()
    await recover_agents()
    await init_checkpointer()
    await task_queue.recover()
    configured = (Path(settings.profiles_dir) / self_review.PROJECT).is_dir()
    watchers = [
        asyncio.create_task(task)
        for task in (
            self_review.tick() if configured else None,
            wake_after_expiry() if settings.host_deployment_token_sha256 else None,
            watch_evolution() if configured and settings.rsi_policy_evolution else None,
        ) if task is not None
    ]
    try:
        yield
    finally:
        for watcher in watchers:
            watcher.cancel()
        await asyncio.gather(*watchers, return_exceptions=True)
        await task_queue.shutdown()
        await close_checkpointer()


app = FastAPI(title=settings.app_name, version="0.1.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_list,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(router)
app.include_router(worker_router)
app.include_router(host_deployments.router)


@app.exception_handler(MaintenanceBusy)
async def deployment_busy(_request, exc):
    from fastapi.responses import JSONResponse
    return JSONResponse({"detail": str(exc)}, status_code=409)


@app.middleware("http")
async def dashboard_auth(request: Request, call_next):
    """Optional HTTP Basic auth for the dashboard and API.

    Enable by setting DASHBOARD_PASSWORD. /api/health stays open so the worker
    and uptime checks can probe it. Browsers cache Basic credentials for the
    origin, so EventSource (SSE) keeps working after the first login.
    """
    if request.url.path.startswith(host_deployments.PREFIX + "/"):
        return await call_next(request)  # Dedicated host authentication on the router.
    if request.url.path.startswith(WORKER_PREFIX + "/"):
        return await call_next(request)  # The worker router checks its own scoped credential.
    if request.url.path == "/api/fleet/snapshot":
        if not settings.instance_id or not settings.fleet_read_token:
            return Response(status_code=404)
        expected = f"Bearer {settings.fleet_read_token}".encode()
        if not hmac.compare_digest(request.headers.get("authorization", "").encode(), expected):
            return Response(status_code=401)
        return await call_next(request)
    if not settings.dashboard_password or request.url.path == "/api/health":
        return await call_next(request)

    header = request.headers.get("authorization", "")
    if header.startswith("Basic "):
        try:
            user, _, password = base64.b64decode(header[6:]).decode().partition(":")
            if user == settings.dashboard_user and password == settings.dashboard_password:
                return await call_next(request)
        except Exception:
            pass
    return Response(
        "authentication required",
        status_code=401,
        headers={"WWW-Authenticate": 'Basic realm="agent-harness"'},
    )

mimetypes.add_type("image/webp", ".webp")
if settings.learning_replay_dir and settings.learning_replay_dir.is_dir():
    app.mount("/assets/learning-replay", StaticFiles(directory=settings.learning_replay_dir), name="learning-replay")

_dist = Path("web/dist")
if _dist.exists():
    app.mount("/assets", StaticFiles(directory=str(_dist / "assets")), name="assets")

    @app.get("/rsi-architecture.html", include_in_schema=False)
    async def architecture():
        return FileResponse(_dist / "rsi-architecture.html")

    @app.get("/{full_path:path}")
    async def spa(full_path: str):
        if full_path.startswith("api"):
            return FileResponse(str(_dist / "index.html"), status_code=404)
        return FileResponse(str(_dist / "index.html"))
