import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import event
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from swarm import fleet, portfolio
from swarm.api import routes
from swarm.api.main import app
from swarm.config import settings
from swarm.models import (
    Base,
    NodeRun,
    ProjectQueue,
    QueueTask,
    RsiCampaign,
    RsiRoadmap,
    RsiWork,
    Run,
)

NOW = datetime(2024, 10, 2, 14, 30, tzinfo=UTC)


@pytest.fixture
async def portfolio_db(tmp_path, monkeypatch):
    profiles = tmp_path / "profiles"
    for name, body in (
        ("mesh", "description: Configured Mesh\nworktree: git\n"),
        ("mesh-lab", "description: Independent copy profile\n"),
        ("mesh-paused", "enabled: false\ndescription: Disabled but visible\n"),
        ("never-seen", "description: No work yet\n"),
    ):
        path = profiles / name
        path.mkdir(parents=True)
        (path / "manifest.yaml").write_text(body)
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'portfolio.db'}")
    async with engine.begin() as conn:
        if conn.dialect.name == "sqlite":
            await conn.exec_driver_sql("PRAGMA foreign_keys=ON")
        await conn.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(portfolio, "Session", sessions)
    monkeypatch.setattr(routes, "Session", sessions)
    monkeypatch.setattr(settings, "profiles_dir", str(profiles))
    monkeypatch.setattr(settings, "instance_id", "local-machine")
    monkeypatch.setattr(settings, "rsi_project", "mesh")
    monkeypatch.setattr(settings, "dashboard_password", "")
    monkeypatch.setattr(settings, "fleet_read_token", "portfolio-fleet-fixture-token")
    try:
        yield sessions, engine
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_portfolio_attribution_and_same_fleet_snapshot(portfolio_db, monkeypatch):
    sessions, engine = portfolio_db
    a_live, b_live = "01ab00000001", "01ab00000010"
    a_blocked, a_done = "01ab00000002", "01ab00000003"
    b_done, b_cross = "01ab00000011", "01ab00000012"
    async with sessions.begin() as session:
        session.add_all([
            Run(id=a_live, project="mesh", goal="Real Mesh job", status="running", updated_at=NOW + timedelta(hours=1)),
            Run(id=a_blocked, project="mesh", status="merged", updated_at=NOW - timedelta(minutes=1)),
            Run(id=a_done, project="mesh", status="merged", updated_at=NOW, cost={"published_ref": "c" * 40}),
            Run(id=b_live, project="mesh-lab", goal="Independent lab job", status="waiting_approval"),
            Run(id=b_done, project="mesh-lab", status="merged", updated_at=NOW),
            Run(id=b_cross, project="mesh-lab", status="merged", updated_at=NOW - timedelta(minutes=1)),
            Run(id="unconfigured", project="unknown", status="running"),
            ProjectQueue(project="mesh"), ProjectQueue(project="mesh-lab"),
            RsiCampaign(id=b_live, goal="Attributed campaign", status="running", iteration=2,
                        current_run=a_live, note="Checking acceptance", created_at=NOW),
            RsiCampaign(id="alien-record", goal="Not the displayed campaign", status="completed",
                        current_run=b_live, created_at=NOW+timedelta(days=1)),
        ])
        await session.flush()
        session.add_all([
            NodeRun(id="running-selected", run_id=a_live, name="build#0.1", status="running", started_at=NOW),
            NodeRun(id="later-finished", run_id=a_live, name="build#0.2", status="done", started_at=NOW+timedelta(seconds=1)),
            NodeRun(id="other-project-newer", run_id=b_live, name="verify:full", status="done", started_at=NOW+timedelta(seconds=2)),
            QueueTask(id=11, project="mesh", goal="Mesh pending"),
            QueueTask(id=12, project="mesh", goal="Mesh skipped", skipped=True),
            QueueTask(id=13, project="mesh", goal="Mesh running", run_id=a_live),
            QueueTask(id=14, project="mesh", goal="Missing Git revision", run_id=a_blocked),
            QueueTask(id=15, project="mesh", goal="Published result", run_id=a_done),
            QueueTask(id=16, project="mesh", goal="Invalid foreign pointer", run_id=b_cross),
            QueueTask(id=21, project="mesh-lab", goal="Lab pending"),
            QueueTask(id=22, project="mesh-lab", goal="Lab running", run_id=b_live),
            QueueTask(id=23, project="mesh-lab", goal="Copy mode completed", run_id=b_done),
            RsiRoadmap(campaign_id=b_live),
        ])
        await session.flush()
        session.add_all([
            RsiWork(campaign_id=b_live, key="A", title="First", acceptance="proof",
                    priority=0, depends_on=[], status="accepted"),
            RsiWork(campaign_id=b_live, key="B", title="Second", acceptance="proof", priority=0, depends_on=[]),
        ])

    def seat(name, run_id, *, role="builder", status="working", node="build#0.1"):
        return {"name": name, "role": role, "run_id": run_id, "status": status, "node": node}

    monkeypatch.setattr(portfolio.pool, "snapshot", lambda: [
        seat("builder-1", a_live), seat("builder-1", a_live),
        seat("builder-2", b_live), seat("builder-3", b_live, status="resting"),
        seat("builder-4", "unconfigured"), seat("builder-5", "01ab0000000"),
        seat("builder-6", a_live), seat("builder-6", b_live),  # Contradictory ownership.
        seat("lead-1", b_live, role="lead", node="lead:plan"),  # A campaign ID, not a run ID.
        seat("lead-2", a_done, role="lead", node="lead:acceptance"),
    ])
    sql = []

    def observe_sql(_conn, _cursor, statement, _params, _context, _many):
        sql.append(statement)

    event.listen(engine.sync_engine, "before_cursor_execute", observe_sql)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as api:
        response = await api.get("/api/portfolio")
        assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
        assert len(sql) == 5 and all(s.lstrip().upper().startswith(("SELECT", "WITH")) for s in sql)
        snapshot = response.json()
        assert snapshot["instance_id"] == "local-machine"
        project = {item["name"]: item for item in snapshot["projects"]}
        assert set(project) == {"mesh", "mesh-lab", "mesh-paused", "never-seen"}
        assert project["mesh"]["active_runs"] == [
            {"id": a_live, "goal": "Real Mesh job", "status": "running", "stage": "build#0.1"}
        ]
        assert project["mesh-lab"]["active_runs"] == [
            {"id": b_live, "goal": "Independent lab job", "status": "waiting_approval", "stage": "waiting_approval"}
        ]
        assert project["mesh"]["active_run_count"] == project["mesh-lab"]["active_run_count"] == 1
        assert project["mesh"]["working_seats"] == 2 and project["mesh-lab"]["working_seats"] == 1
        assert (project["mesh"]["pending_tasks"], project["mesh"]["blocked_tasks"]) == (1, 2)
        assert (project["mesh-lab"]["pending_tasks"], project["mesh-lab"]["blocked_tasks"]) == (1, 0)
        assert project["mesh"]["last_result"] == {"id": a_done, "status": "merged", "updated_at": NOW.isoformat()}
        assert project["mesh-lab"]["last_result"]["id"] == b_done
        assert project["mesh"]["campaign"] == {
            "status": "running", "goal": "Attributed campaign", "iteration": 2,
            "accepted": 1, "total": 2, "note": "Checking acceptance",
        }
        assert project["mesh-lab"]["campaign"] is None
        assert not project["mesh-paused"]["enabled"] and project["mesh-paused"]["working_seats"] == 0
        assert project["never-seen"]["last_result"] is None and project["never-seen"]["active_run_count"] == 0
        assert (await api.get("/api/fleet/snapshot")).status_code == 401
        snapshot_remote = (await api.get("/api/fleet/snapshot", headers={
            "Authorization": "Bearer portfolio-fleet-fixture-token",
        })).raise_for_status().json()
        assert snapshot_remote["projects"] == snapshot["projects"]
        assert {row["id"] for row in snapshot_remote["active_runs"]} == {a_live, b_live, "unconfigured"}
    event.remove(engine.sync_engine, "before_cursor_execute", observe_sql)


@pytest.mark.asyncio
async def test_active_list_is_bounded_without_losing_seat_attribution(portfolio_db):
    sessions, _ = portfolio_db
    async with sessions.begin() as session:
        session.add_all([
            Run(id=f"job-{index}", project="mesh", status="running",
                created_at=NOW + timedelta(seconds=index))
            for index in range(portfolio.ACTIVE_PER_PROJECT + 3)
        ])
    output = await portfolio.snapshot(slots=[
        {"role": "builder", "name": "builder-1", "status": "working", "run_id": "job-0"},
    ])
    mesh = next(item for item in output["projects"] if item["name"] == "mesh")
    assert len(mesh["active_runs"]) == portfolio.ACTIVE_PER_PROJECT
    assert mesh["active_run_count"] == portfolio.ACTIVE_PER_PROJECT + 3
    assert mesh["working_seats"] == 1
    assert all(item["id"] != "job-0" and item["stage"] == "starting" for item in mesh["active_runs"])


@pytest.mark.asyncio
async def test_fleet_registry_passes_portfolio_without_conflating_remote_instances(tmp_path, monkeypatch):
    ids = ("modern", "legacy", "invalid")
    registry = tmp_path / "fleet.json"
    registry.write_text(json.dumps([
        {"instance_id": key, "url": f"http://{key}.example", "token_env": f"TOKEN_{key}"}
        for key in ids
    ]))
    for key in ids:
        monkeypatch.setenv(f"TOKEN_{key}", f"token-{key}")

    def reply(request):
        key = request.url.host.split(".")[0]
        assert request.headers["Authorization"] == f"Bearer token-{key}"
        response = {"instance_id": key, "health": {"ok": True}, "activity": [], "handoffs": []}
        if key == "modern":
            response["projects"] = [{"name": "mesh", "active_runs": [{"id": "01ab00000001"}]}]
        elif key == "invalid":
            response["projects"] = {"name": "mesh"}
        return httpx.Response(200, json=response)

    client = httpx.AsyncClient
    monkeypatch.setattr(fleet.httpx, "AsyncClient", lambda **opts: client(transport=httpx.MockTransport(reply), **opts))
    rows = {row["instance_id"]: row for row in await fleet.read_fleet(registry)}
    assert rows["modern"]["projects"] == [{"name": "mesh", "active_runs": [{"id": "01ab00000001"}]}]
    assert all(rows[key]["status"] == "online" and "projects" not in rows[key] for key in ids[1:])
