"""The worker credential has no authority outside this router."""
from __future__ import annotations

import hmac
import re

from fastapi import APIRouter, HTTPException, Path, Request
from pydantic import ValidationError

from .. import external
from ..config import settings
from ..desk import Desk
from ..profiles import ProfileError, load_manifest
from ..store import get_run
from ..tools.guard import GuardError

PREFIX = "/api/external-workers"
router = APIRouter(prefix=PREFIX)
ITEM = "/{project}/runs/{run_id}/items/{item_id}"


async def _operate(request, project, run_id, item_id, action, generation=None):
    if not external.enabled():
        raise HTTPException(404)
    header = request.headers.get("authorization", "").encode()
    workers = [
        name for name, token in settings.external_worker_tokens.items()
        if re.fullmatch(r"[a-zA-Z0-9_-]{1,48}", name) and len(token) >= 32
        and hmac.compare_digest(header, f"Bearer {token}".encode())
    ]
    if len(workers) != 1:
        raise HTTPException(401, "worker authentication required")
    try:
        manifest = load_manifest(project)
    except ProfileError as exc:
        raise HTTPException(404) from exc
    if not (manifest.enabled and manifest.external_workers
            and manifest.builder_mode == "cooperative" and manifest.worktree == "git"
            and manifest.backend == "local"):
        raise HTTPException(404)
    run = await get_run(run_id)
    if not run or run.project != project:
        raise HTTPException(404)

    files = None
    if action == "submit":
        data = bytearray()
        async for chunk in request.stream():
            if len(data) + len(chunk) > 7 * external.MAX_BYTES:
                raise HTTPException(413, "candidate request exceeds the size limit")
            data.extend(chunk)
        try:
            files = external.Candidate.model_validate_json(data).files
        except ValidationError as exc:
            raise HTTPException(422, "expected a files map of UTF-8 text or null") from exc
    try:
        result = await external.operate(
            Desk(run_id), manifest, item_id, f"external:{workers[0]}", action, generation, files,
        )
    except (external.Rejected, GuardError, UnicodeError) as exc:
        raise HTTPException(422, str(exc)) from exc
    if result is None:
        raise HTTPException(409, "work item or claim is not available")
    return dict(result, instance_id=settings.instance_id)


@router.post(ITEM + "/claim")
async def claim(request: Request, project: str, run_id: str, item_id: str):
    return await _operate(request, project, run_id, item_id, "claim")


@router.post(ITEM + "/claims/{generation}/renew")
async def renew(request: Request, project: str, run_id: str, item_id: str,
                generation: int = Path(ge=1, le=2147483647)):
    return await _operate(request, project, run_id, item_id, "renew", generation)


@router.post(ITEM + "/claims/{generation}/submit", status_code=202)
async def submit(request: Request, project: str, run_id: str, item_id: str,
                 generation: int = Path(ge=1, le=2147483647)):
    return await _operate(request, project, run_id, item_id, "submit", generation)
