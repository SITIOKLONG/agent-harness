from datetime import UTC, datetime
import hashlib
import json
import os
import subprocess

import httpx
import pytest

from swarm import deployment_requests, rsi_acceptance, rsi_strategy
from swarm.api import project_deployments
from swarm.api.main import app
from swarm.config import settings
from swarm.db import Session, init_db
from swarm.models import RsiCampaign, RsiDecision, RsiWork
from swarm.schemas import Manifest
from swarm.store import add_node, create_run, finish_node, update_run


@pytest.mark.asyncio
async def test_only_exact_independent_acceptance_can_be_requested(tmp_path, monkeypatch):
    await init_db()
    project = rsi_strategy.PROJECT
    campaign_id = "deploy-request-campaign"
    work_key = "positive-proof"
    check = "test_acceptance_title::test_preserves_unicode"
    repo = tmp_path / "project"
    repo.mkdir()

    def git(*args):
        return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()

    git("init", "-q")
    git("config", "user.name", "Deployment evidence fixture")
    git("config", "user.email", "fixture@localhost")
    file = repo / "title.py"
    file.write_text("def title(x):\n    return x\n")
    git("add", ".")
    git("commit", "-qm", "Pinned parent")
    base = git("rev-parse", "HEAD")
    file.write_text("def title(x):\n    return x.strip()\n")
    git("add", ".")
    git("commit", "-qm", "Candidate")
    commit = git("rev-parse", "HEAD")
    git("commit", "--allow-empty", "-qm", "Unreviewed new commit with identical patch")
    other_commit = git("rev-parse", "HEAD")
    manifest = Manifest(name=project, repo=str(repo), worktree="git")
    monkeypatch.setattr(project_deployments, "load_manifest", lambda _: manifest)
    monkeypatch.setattr(deployment_requests, "load_manifest", lambda _: manifest)
    monkeypatch.setattr(rsi_acceptance, "load_manifest", lambda _: manifest)
    async with Session.begin() as session:
        session.add(RsiCampaign(id=campaign_id, goal="Improve title cleanup"))
        await session.flush()
        await rsi_strategy.seed(session, campaign_id, "Improve title cleanup", None, base, [
            rsi_strategy.WorkDraft(key=work_key, title="Normalize titles", acceptance="Preserve Unicode"),
        ])
    run = await create_run(project, "Verified title cleanup", metadata={
        "base_ref": base, "rsi_id": campaign_id, "rsi_work": work_key,
    })
    await update_run(run.id, status="merged", cost={**run.cost, "published_ref": commit})
    gate_id = await add_node(run.id, "verify:full", "verifier")
    await finish_node(gate_id, "done", metrics={"passed": True, "verified_checks": [check]})

    async def independent_review(payload):
        assert payload["revision"] == commit and "x.strip()" in payload["patch"]
        return rsi_acceptance.IndependentFinding(verdict="accept", reason="Verified Unicode", checks=[check])

    monkeypatch.setattr(rsi_acceptance, "_judge", independent_review)
    async with Session.begin() as session:
        work = await session.get(RsiWork, (campaign_id, work_key))
        work.run_id = run.id
        work.status = "review"
        work.evidence = {"full_gate_passed": True, "verified_checks": [check]}
    assessment = await rsi_acceptance.evaluate({"title": "Normalize titles", "acceptance": "Preserve Unicode"}, run.id)
    assert assessment.reviewed_revision == commit and assessment.reviewed_base_ref == base
    await rsi_strategy.resolve_evidence(campaign_id, work_key, run.id, assessment)
    endpoint = f"/api/projects/{project}/deployment-requests"
    body = {"run_id": run.id, "revision": commit, "follow_up_goal": "  Check deployed title output  "}

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        monkeypatch.setattr(settings, "dashboard_password", "")
        assert (await client.post(endpoint, json=body)).status_code == 503
        monkeypatch.setattr(settings, "dashboard_password", "test-dashboard-password")
        auth = (settings.dashboard_user, settings.dashboard_password)
        assert (await client.post(endpoint, json=body)).status_code == 401
        assert (await client.post(endpoint, auth=auth, json={**body, "approved": True})).status_code == 422
        assert (await client.post(endpoint, auth=auth, json={**body, "revision": other_commit})).status_code == 409

        # Changing stored publication to a different commit with the same tree does not inherit review.
        await update_run(run.id, cost={**run.cost, "published_ref": other_commit})
        assert (await client.post(endpoint, auth=auth, json={**body, "revision": other_commit})).status_code == 409
        await update_run(run.id, cost={**run.cost, "published_ref": commit})

        # A manual milestone acceptance is not independently reviewed.
        async with Session.begin() as session:
            work = await session.get(RsiWork, (campaign_id, work_key))
            evidence = work.evidence
            work.evidence = {**evidence, "acceptance_review": {}}
        assert (await client.post(endpoint, auth=auth, json=body)).status_code == 409
        async with Session.begin() as session:
            work = await session.get(RsiWork, (campaign_id, work_key))
            work.evidence = {**evidence, "acceptance_review": {**evidence["acceptance_review"], "patch_digest": "0" * 64}}
        assert (await client.post(endpoint, auth=auth, json=body)).status_code == 409
        async with Session.begin() as session:
            work = await session.get(RsiWork, (campaign_id, work_key))
            work.evidence = evidence
        offered = await deployment_requests.list_requests(project)
        assert [item["run_id"] for item in offered["eligible_runs"]] == [run.id]
        response = await client.post(endpoint, auth=auth, json=body)
        assert response.status_code == 201, response.text
        item = response.json()
        assert item["state"] == "awaiting_host_approval" and item["eligible"] is True
        assert item["follow_up_goal"] == "Check deployed title output"
        assert item["accepted_checks"] == [check] and item["base_ref"] == base
        assert item["accepted_evidence"]["full_node_id"] == gate_id
        assert (await client.post(endpoint, auth=auth, json=body)).json() == item
        assert (await client.post(endpoint, auth=auth, json={**body, "follow_up_goal": "substitute"})).status_code == 409

        downloaded = await client.get(f"{endpoint}/{run.id}", auth=auth)
        assert downloaded.content == deployment_requests.canonical(item)
        assert await deployment_requests.get_eligible_request(project, run.id) == item
        assert await deployment_requests.get_request("foreign", run.id) is None
        assert (await client.get(f"/api/projects/foreign/deployment-requests/{run.id}", auth=auth)).status_code == 404
        await update_run(run.id, cost={**run.cost, "published_ref": other_commit})
        assert await deployment_requests.get_eligible_request(project, run.id) is None
        assert (await client.get(f"{endpoint}/{run.id}", auth=auth)).content == downloaded.content
        await update_run(run.id, cost={**run.cost, "published_ref": commit})

    # Production only trusts UID 0. This fixture simulates the writer with its
    # test UID and demonstrates immutable matching, unsafe modes, and symlinks.
    directory = tmp_path / "host-status"
    directory.mkdir(mode=0o755)
    monkeypatch.setattr(deployment_requests, "STATUS_DIR", directory)
    monkeypatch.setattr(deployment_requests, "TRUSTED_RECEIPT_UID", os.getuid())
    receipt_path = directory / f"{run.id}.json"
    receipt = {"version": 1, "project": project, "run_id": run.id, "revision": commit, "base_ref": base,
               "evidence_sha256": hashlib.sha256(downloaded.content).hexdigest(), "state": "active",
               "updated_at": datetime.now(UTC).isoformat()}
    receipt_path.write_text(json.dumps({**receipt, "revision": other_commit}))
    assert await deployment_requests.activation_receipt(item) is None
    receipt_path.write_text(json.dumps({**receipt, "evidence_sha256": "0" * 64}))
    assert await deployment_requests.activation_receipt(item) is None
    receipt_path.write_text(json.dumps(receipt))
    receipt_path.chmod(0o666)
    assert await deployment_requests.activation_receipt(item) is None
    receipt_path.chmod(0o644)
    assert (await deployment_requests.active_requests(project)) == [{**item, "activation": receipt}]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test", auth=auth) as client:
        dashboard = await client.get(endpoint)
        assert dashboard.status_code == 200 and dashboard.json()["requests"][0]["activation"] == receipt
        assert (await client.get(f"{endpoint}/{run.id}")).content == downloaded.content
    directory.chmod(0o777)
    assert await deployment_requests.activation_receipt(item) is None
    directory.chmod(0o755)
    moved = directory / "old.json"
    receipt_path.rename(moved)
    receipt_path.symlink_to(moved)
    assert await deployment_requests.activation_receipt(item) is None
