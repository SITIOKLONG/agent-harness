from __future__ import annotations

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator

from .. import deployment_requests
from ..config import settings
from ..profiles import ProfileError, load_manifest
from ..schemas import Manifest

router = APIRouter(prefix="/projects/{project}/deployment-requests")


class NewDeploymentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str = Field(pattern=r"^[0-9a-f]{12}$")
    revision: str = Field(pattern=r"^[0-9a-f]{40}$")
    follow_up_goal: str | None = Field(default=None, min_length=1, max_length=1000)

    @field_validator("follow_up_goal")
    @classmethod
    def trim_goal(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not value:
            raise ValueError("An explicit follow-up goal cannot be blank")
        return value


def _deployment_project(project: str) -> Manifest:
    # The global dashboard middleware enforces configured credentials. Without
    # credentials this interface is unavailable, never anonymously writable.
    if not settings.dashboard_password:
        raise HTTPException(503, "Set dashboard authentication to enable deployment requests")
    if project != settings.rsi_project:
        raise HTTPException(404, "No deployment request interface for this project")
    try:
        manifest = load_manifest(project)
    except ProfileError as exc:
        raise HTTPException(404, "Project not found") from exc
    if not manifest.enabled or manifest.worktree != "git":
        raise HTTPException(404, "Deployment requests require an enabled Git project")
    return manifest


@router.get("")
async def requests(project: str):
    _deployment_project(project)
    from .. import release_followup

    payload = await deployment_requests.list_requests(project)
    if deployment_requests.REVISION.fullmatch(settings.host_release_ref):
        payload["live_revision"] = settings.host_release_ref
    for item in payload["requests"]:
        item["followup"] = await release_followup.status(item["run_id"])
    return payload


@router.post("", status_code=201)
async def request(project: str, body: NewDeploymentRequest):
    manifest = _deployment_project(project)
    try:
        return await deployment_requests.request_deployment(manifest, body.run_id, body.revision, body.follow_up_goal)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("/{run_id}")
async def download_request(project: str, run_id: str):
    _deployment_project(project)
    if not deployment_requests.RUN_ID.fullmatch(run_id):
        raise HTTPException(404, "Deployment request not found")
    item = await deployment_requests.get_request(project, run_id)
    if not item:
        raise HTTPException(404, "Deployment request not found")
    return Response(deployment_requests.canonical(item), media_type="application/json",
                    headers={"Cache-Control": "no-store"})
