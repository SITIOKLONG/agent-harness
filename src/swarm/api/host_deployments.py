from hashlib import sha256
from hmac import compare_digest
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from .. import deployment_control, deployment_requests, release_followup, rsi, task_queue
from ..config import settings

PREFIX = "/api/host/deployments"


def authorize(request: Request):
    expected = settings.host_deployment_token_sha256
    if not expected:
        raise HTTPException(404)
    credential = request.headers.get("authorization", "").split(" ", 1)
    if (
        len(credential) != 2
        or credential[0].lower() != "bearer"
        or not credential[1]
        or not compare_digest(sha256(credential[1].encode()).hexdigest(), expected)
    ):
        raise HTTPException(403, "Host deployment credential required")


router = APIRouter(prefix=PREFIX, dependencies=[Depends(authorize)])


class Lease(BaseModel):
    action: Literal["acquire", "release"]
    lease: str = Field(pattern=r"^[0-9a-f]{32}$")


class Revision(BaseModel):
    revision: str = Field(pattern=r"^[0-9a-f]{40}$")


@router.get("/maintenance")
async def state():
    return await deployment_control.maintenance()


@router.post("/maintenance")
async def set_lease(request: Lease):
    result = await deployment_control.maintenance(request.lease, request.action)
    if request.action == "release":
        await task_queue.resume_pending()
    return result


@router.get("/{run_id}/request")
async def evidence_request(run_id: str):
    record = await deployment_requests.get_eligible_request(rsi.PROJECT, run_id)
    if not record:
        raise HTTPException(404)
    return Response(
        deployment_requests.canonical(record),
        media_type="application/json",
        headers={"Cache-Control": "no-store"},
    )


@router.get("/{run_id}/followup")
async def followup_status(run_id: str):
    return await release_followup.status(run_id)


@router.post("/{run_id}/followup")
async def start_followup(run_id: str, body: Revision):
    try:
        return await release_followup.launch(run_id, body.revision)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
