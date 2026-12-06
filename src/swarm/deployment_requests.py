"""Operator review requests; production authority stays outside the app and its DB."""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime
import hashlib
import json
import os
from pathlib import Path
import re
import stat

from sqlalchemy import select

from .db import Session, lock_project
from .models import DeploymentRequest, NodeRun, RsiDecision, RsiWork, Run
from .profiles import ProfileError, load_manifest
from .schemas import Manifest, utcnow
from .tools.worktree import _run

STATUS_DIR = Path("/var/lib/agent-harness/deployments")
TRUSTED_RECEIPT_UID = 0
RECEIPT_STATES = {"approved", "staged", "activating", "active", "rolled_back", "failed"}
RUN_ID = re.compile(r"[0-9a-f]{12}\Z")
REVISION = re.compile(r"[0-9a-f]{40}\Z")
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_MAX_RECEIPT_BYTES = 10240


def canonical(request: dict) -> bytes:
    return json.dumps(request, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _timestamp(value: datetime) -> str:
    return (value if value.tzinfo is not None else value.replace(tzinfo=UTC)).isoformat()


async def _selection(session, run: Run) -> dict | None:
    cost = run.cost or {}
    revision, base = cost.get("published_ref"), cost.get("base_ref")
    campaign, work_key = cost.get("rsi_id"), cost.get("rsi_work")
    if (run.status != "merged" or not campaign or not work_key or not RUN_ID.fullmatch(run.id)
            or not isinstance(revision, str) or not REVISION.fullmatch(revision)
            or not isinstance(base, str) or not REVISION.fullmatch(base) or revision == base):
        return None
    work = await session.get(RsiWork, (campaign, work_key))
    if not work or work.status != "accepted" or work.run_id != run.id:
        return None
    review = work.evidence.get("acceptance_review") or {}
    checks, digest = review.get("checks"), review.get("patch_digest")
    if (review.get("verdict") != "accept" or review.get("reviewed_revision") != revision
            or review.get("reviewed_base_ref") != base or not isinstance(digest, str)
            or not _DIGEST.fullmatch(digest) or not isinstance(checks, list) or not 1 <= len(checks) <= 12
            or not all(isinstance(c, str) and 1 <= len(c) <= 1024 and not any(ord(ch) < 32 for ch in c) for c in checks)
            or work.evidence.get("full_gate_passed") is not True):
        return None
    gate = await session.scalar(select(NodeRun).where(
        NodeRun.run_id == run.id, NodeRun.name == "verify:full", NodeRun.role == "verifier",
    ).order_by(NodeRun.started_at.desc(), NodeRun.id.desc()).limit(1))
    decision = await session.scalar(select(RsiDecision).where(
        RsiDecision.campaign_id == campaign, RsiDecision.work_key == work_key,
        RsiDecision.action == "accepted", RsiDecision.data["run_id"].as_string() == run.id,
    ).order_by(RsiDecision.id.desc()).limit(1))
    if (not gate or gate.status != "done" or not gate.ended_at or gate.metrics.get("passed") is not True
            or not decision or set(checks) - set(gate.metrics.get("verified_checks") or [])
            or set(checks) - set(work.evidence.get("verified_checks") or [])
            or set(checks) != set(decision.data.get("checks") or [])):
        return None
    return {
        "version": 1, "project": run.project, "run_id": run.id, "revision": revision,
        "base_ref": base, "accepted_checks": sorted(set(checks)), "eligible": True,
        "accepted_evidence": {"campaign_id": campaign, "milestone_key": work_key,
                              "decision_id": decision.id, "full_node_id": gate.id,
                              "checked_at": _timestamp(gate.ended_at), "accepted_at": _timestamp(decision.created_at),
                              "patch_digest": digest},
    }


async def _unchanged_git_evidence(manifest: Manifest, item: dict) -> bool:
    if not manifest.repo:
        return False
    try:
        revision, base = item["revision"], item["base_ref"]
        prefix = ["git", "-C", manifest.repo]
        await _run([*prefix, "merge-base", "--is-ancestor", base, revision], timeout=8)
        patch = await _run([*prefix, "diff", "--no-ext-diff", "--no-textconv", base, revision, "--"], timeout=8)
    except (OSError, RuntimeError, TimeoutError):
        return False
    return bool(patch.strip() and hashlib.sha256(patch.encode()).hexdigest() == item["accepted_evidence"]["patch_digest"])


async def request_deployment(manifest: Manifest, run_id: str, revision: str, follow_up_goal: str | None) -> dict:
    if not manifest.enabled or manifest.worktree != "git":
        raise ValueError("Deployment requests require an enabled Git project")
    project = manifest.name
    async with Session.begin() as session:
        await lock_project(session, project)
        run = await session.get(Run, run_id)
        if not run or run.project != project:
            raise LookupError("Run not found for this project")
        existing = await session.get(DeploymentRequest, run_id)
        if existing:
            if (existing.project != project or existing.revision != revision
                    or existing.request.get("follow_up_goal") != follow_up_goal):
                raise ValueError("A deployment request for this run already exists with different exact evidence")
            return existing.request
        item = await _selection(session, run)
        if not item or item["revision"] != revision:
            raise ValueError("This exact revision has no independent acceptance bound to its full validation")
        if not await _unchanged_git_evidence(manifest, item):
            raise ValueError("The immutable Git revision no longer matches the accepted patch and pinned base")
        now = utcnow()
        result = {**item, "state": "awaiting_host_approval",
                  "follow_up_goal": follow_up_goal, "requested_at": _timestamp(now)}
        session.add(DeploymentRequest(run_id=run_id, project=project, revision=revision, request=result, created_at=now))
        return result


async def get_request(project: str, run_id: str) -> dict | None:
    async with Session() as session:
        row = await session.get(DeploymentRequest, run_id)
        return row.request if row and row.project == project else None


async def get_eligible_request(project: str, run_id: str) -> dict | None:
    """Return the same frozen bytes only while the live selection still backs them."""
    try:
        manifest = load_manifest(project)
    except ProfileError:
        return None
    if manifest.name != project or not manifest.enabled or manifest.worktree != "git":
        return None
    async with Session() as session:
        request = await session.get(DeploymentRequest, run_id)
        run = await session.get(Run, run_id)
        if not request or request.project != project or not run or run.project != project:
            return None
        current = await _selection(session, run)
        if not current or any(request.request.get(key) != value for key, value in current.items()):
            return None
        record = request.request
    return record if await _unchanged_git_evidence(manifest, current) else None


def _read_receipt(request: dict) -> dict | None:
    """Read only a root-owned regular file binding the exact immutable request bytes."""
    run_id = request.get("run_id")
    if not isinstance(run_id, str) or not RUN_ID.fullmatch(run_id):
        return None
    try:
        directory = os.open(STATUS_DIR, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            permissions = os.fstat(directory)
            if permissions.st_uid != TRUSTED_RECEIPT_UID or permissions.st_mode & 0o022:
                return None
            fd = os.open(f"{run_id}.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            with os.fdopen(fd, "rb") as source:
                info = os.fstat(source.fileno())
                if (not stat.S_ISREG(info.st_mode) or info.st_uid != TRUSTED_RECEIPT_UID
                        or info.st_mode & 0o022 or info.st_size > _MAX_RECEIPT_BYTES):
                    return None
                raw = source.read(_MAX_RECEIPT_BYTES + 1)
        finally:
            os.close(directory)
        if len(raw) > _MAX_RECEIPT_BYTES:
            return None
        receipt = json.loads(raw)
        if (not isinstance(receipt, dict) or type(receipt.get("version")) is not int or receipt["version"] != 1
                or receipt.get("state") not in RECEIPT_STATES
                or receipt.get("evidence_sha256") != hashlib.sha256(canonical(request)).hexdigest()
                or any(receipt.get(key) != request.get(key) for key in ("project", "run_id", "revision", "base_ref"))
                or datetime.fromisoformat(receipt["updated_at"]).tzinfo is None):
            return None
        return {key: receipt[key] for key in (
            "version", "project", "run_id", "revision", "base_ref", "state", "evidence_sha256", "updated_at",
        )}
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return None


async def activation_receipt(request: dict) -> dict | None:
    return await asyncio.to_thread(_read_receipt, request)


async def active_requests(project: str) -> list[dict]:
    async with Session() as session:
        requests = list(await session.scalars(select(DeploymentRequest.request).where(
            DeploymentRequest.project == project,
        ).order_by(DeploymentRequest.created_at.desc()).limit(30)))
    receipts = await asyncio.gather(*(activation_receipt(request) for request in requests))
    return [{**request, "activation": activation} for request, activation in zip(requests, receipts, strict=True)
            if activation and activation["state"] == "active"]


async def list_requests(project: str) -> dict:
    async with Session() as session:
        rows = await session.scalars(select(DeploymentRequest).where(
            DeploymentRequest.project == project,
        ).order_by(DeploymentRequest.created_at.desc(), DeploymentRequest.run_id.desc()).limit(30))
        requests = [row.request for row in rows]
        runs = await session.scalars(select(Run).where(
            Run.project == project, Run.status == "merged",
            Run.cost["rsi_id"].as_string().is_not(None),
        ).order_by(Run.updated_at.desc(), Run.id.desc()).limit(30))
        eligible = [item for run in runs if (item := await _selection(session, run))]
    receipts = await asyncio.gather(*(activation_receipt(request) for request in requests))
    return {"version": 1, "requests": [
        {**request, "activation": receipt} for request, receipt in zip(requests, receipts, strict=True)
    ], "eligible_runs": eligible}
