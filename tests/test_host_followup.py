import asyncio
from hashlib import sha256

import pytest
from fastapi.testclient import TestClient

from swarm import deployment_control as control
from swarm import release_followup, rsi
from swarm.api.main import app
from swarm.config import settings
from swarm.models import Base, RsiCampaign, RsiRoadmap, RsiWork, Run
from swarm.store import create_run


@pytest.fixture
async def database(tmp_path, monkeypatch):
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    import swarm.task_queue as queue
    from swarm import db, store

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'host.sqlite'}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    for module in (db, control, rsi, release_followup, queue, store):
        monkeypatch.setattr(module, "Session", sessions)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    monkeypatch.setattr(settings, "host_deployment_token_sha256", sha256(b"host-only").hexdigest())
    yield sessions
    await engine.dispose()


async def test_idle_lease_survives_calls_and_prevents_new_runs(database):
    from swarm.store import update_run

    lease = "a" * 32
    assert (await control.maintenance(lease, "acquire"))["lease"] == lease
    with pytest.raises(control.MaintenanceBusy):
        await create_run("other-project", "new task")
    with pytest.raises(control.MaintenanceBusy):
        await control.maintenance("b" * 32, "release")
    await control.maintenance(lease, "release")
    run = await create_run("other-project", "existing task")
    with pytest.raises(control.MaintenanceBusy):
        await control.maintenance(lease, "acquire")
    await update_run(run.id, status="merged")
    assert (await control.maintenance(lease, "acquire"))["active_runs"] == []


async def test_host_token_is_separate_from_dashboard(database, monkeypatch):
    monkeypatch.setattr(settings, "dashboard_password", "operator-login")
    client = TestClient(app)
    url = "/api/host/deployments/maintenance"
    assert client.get(url, auth=("admin", "operator-login")).status_code == 403
    assert client.get(url).status_code == 403
    assert client.get(url, headers={"Authorization": "Bearer host-only"}).status_code == 200


async def test_followup_requires_serving_sha_and_receipt_then_starts_once(database, monkeypatch):
    from swarm import deployment_requests as requests
    from swarm.schemas import Manifest

    run_id, revision = "a" * 12, "b" * 40
    async with database.begin() as s:
        s.add(
            Run(
                id=run_id,
                project=rsi.PROJECT,
                status="merged",
                cost={"published_ref": revision, "rsi_id": "prior"},
            )
        )
        s.add(RsiCampaign(id="prior", status="completed"))
        await s.flush()
        s.add(RsiRoadmap(campaign_id="prior", accepted_run=run_id))
        await s.flush()
        s.add(
            RsiWork(
                campaign_id="prior",
                key="work",
                title="prior",
                acceptance="prior",
                priority=1,
                depends_on=[],
                status="accepted",
                run_id=run_id,
                evidence={},
            )
        )

    async def request(*args):
        return {
            "run_id": run_id,
            "revision": revision,
            "follow_up_goal": "Prove corrected error reporting on a bounded case.",
        }

    state = {"state": "staged"}

    async def receipt(_):
        return state

    launches = []
    monkeypatch.setattr(requests, "get_request", request)
    monkeypatch.setattr(requests, "activation_receipt", receipt)
    monkeypatch.setattr(settings, "host_release_ref", revision)
    monkeypatch.setattr(
        rsi,
        "load_manifest",
        lambda _: Manifest(name=rsi.PROJECT, enabled=True, worktree="git", repo="."),
    )
    monkeypatch.setattr(rsi, "_launch", lambda *args, **kwargs: launches.append(args))
    with pytest.raises(ValueError):
        await release_followup.launch(run_id, "c" * 40)
    with pytest.raises(ValueError):
        await release_followup.launch(run_id, revision)
    state["state"] = "active"
    a, b = await asyncio.gather(
        release_followup.launch(run_id, revision), release_followup.launch(run_id, revision)
    )
    assert a == b and a["revision"] == revision and a["checks"] == []
    assert len(launches) == 1 and launches[0][2] == run_id
    async with database() as s:
        assert (await s.get(RsiRoadmap, a["campaign_id"])).accepted_run == run_id
