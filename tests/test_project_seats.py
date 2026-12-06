import asyncio

import httpx
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from swarm import agents, events, messages, portfolio, store
from swarm.api import routes
from swarm.api.main import app
from swarm.config import settings
from swarm.models import Base, Run

A, B, C = "lab", "lab-east", "lab-standby"
A_RUN, B_RUN, C_RUN = "01abcd000001", "01abcd000010", "01abcd000011"


@pytest.fixture
async def seat_lab(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'seats.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    for component in (store, events, messages, portfolio, routes):
        monkeypatch.setattr(component, "Session", factory)
    for name in (A, B, C):
        folder = tmp_path / "profiles" / name
        folder.mkdir(parents=True)
        (folder / "manifest.yaml").write_text(f"name: {name}\n")
    monkeypatch.setattr(settings, "profiles_dir", str(tmp_path / "profiles"))
    monkeypatch.setattr(settings, "lead_slots", 2)
    monkeypatch.setattr(settings, "builder_slots", 2)
    monkeypatch.setattr(settings, "dashboard_password", "")
    monkeypatch.setattr(settings, "instance_id", "isolated-seat-host")
    monkeypatch.setattr(settings, "fleet_read_token", "isolated-fleet-token")
    pool = agents.AgentPool()
    monkeypatch.setattr(portfolio, "pool", pool)
    monkeypatch.setattr(routes, "pool", pool)
    async with factory.begin() as session:
        session.add_all([Run(id=rid, project=name, status="running")
                         for rid, name in [(A_RUN,A),(B_RUN,B),(C_RUN,C)]])
    try:
        yield pool
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_two_projects_get_distinct_leads_builders_and_handoffs_under_host_cap(seat_lab):
    pool = seat_lab
    assert pool.capacities()["lead"] == 2
    assert pool.capacities(A)["lead"] == pool.capacities(B)["lead"] == 1
    both = []
    workers = []
    try:
        alpha_lead = await pool.acquire("lead", A_RUN, "lead:dispatch")
        both.append(alpha_lead)
        alpha_second_lead = asyncio.create_task(pool.acquire("lead", A_RUN, "lead:acceptance"))
        workers.append(alpha_second_lead)
        beta_lead = await asyncio.wait_for(pool.acquire("lead", B_RUN, "lead:dispatch"), 4)
        both.append(beta_lead)
        assert not alpha_second_lead.done()
        assert alpha_lead.name == beta_lead.name == "lead-1"
        assert alpha_lead.seat_id != beta_lead.seat_id
        alpha_builder, beta_builder = await asyncio.gather(
            pool.acquire("builder", A_RUN, "build#0.0"),
            pool.acquire("builder", B_RUN, "build#0.0"),
        )
        both.extend((alpha_builder, beta_builder))
        assert alpha_builder.name == beta_builder.name == "builder-1"
        assert alpha_builder.agent_id != beta_builder.agent_id
        standby_builder = asyncio.create_task(pool.acquire("builder", C_RUN, "build#0.0"))
        workers.append(standby_builder)
        await asyncio.sleep(0)
        assert not standby_builder.done()
        assert all(slot["status"] == "resting" for slot in pool.snapshot(C))
        await asyncio.gather(*(
            messages.handoff(builder.run_id, "build#0.0", "lead:dispatch", "ready", builder.project,
                             from_slot=builder.name, to_slot=lead.name,
                             from_agent_id=builder.agent_id, to_agent_id=lead.agent_id)
            for builder, lead in ((alpha_builder, alpha_lead), (beta_builder, beta_lead))
        ))
        await messages.handoff(A_RUN, "build#0.0", "lead:dispatch", "cross-project-attempt", "untrusted invocation",
                               from_slot=beta_builder.name, from_agent_id=beta_builder.agent_id)
        await events.bus.publish(A_RUN, kind="message", message="not a provenance source", data={"project": B})
        await events.bus.publish("unknown-run", kind="message", message="orphan", data={"project": C})

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as api:
            first = (await api.get(f"/api/projects/{A}/agents")).raise_for_status().json()
            other = (await api.get("/api/agents", params={"project":B})).raise_for_status().json()
            assert first["project"] == A and other["project"] == B
            assert first["project_capacities"]["lead"] == 1 and first["capacities"]["lead"] == 2
            assert {s["project"] for s in first["slots"]} == {A}
            assert {s["project"] for s in other["slots"]} == {B}
            assert all(s["run_id"] in {None,A_RUN} for s in first["slots"])
            assert {row["project"] for row in first["recent"]} == {A}
            assert {row["seat_id"] for row in other["recent"]} == {beta_lead.seat_id, beta_builder.seat_id}
            snapshot = (await api.get("/api/fleet/snapshot",headers={
                "Authorization":"Bearer isolated-fleet-token",
            })).raise_for_status().json()
            assert {row["id"]:row["project"] for row in snapshot["active_runs"]} == {A_RUN:A,B_RUN:B,C_RUN:C}
            assert next(row for row in snapshot["activity"] if row["message"] == "orphan").get("project") is None
            assert next(row for row in snapshot["activity"] if row["message"] == "not a provenance source")["project"] == A
            handoffs = {(ev["project"],ev["data"]["topic"]):ev["data"] for ev in snapshot["handoffs"]}
            assert handoffs[A,"ready"]["from_seat_id"] == alpha_builder.seat_id
            assert handoffs[B,"ready"]["from_seat_id"] == beta_builder.seat_id
            assert handoffs[A,"ready"]["to_seat_id"] == alpha_lead.seat_id
            assert handoffs[B,"ready"]["to_seat_id"] == beta_lead.seat_id
            assert handoffs[A,"cross-project-attempt"]["from_agent_id"] is None
            assert handoffs[A,"cross-project-attempt"]["from_seat_id"] is None
            owners = {p["name"]:p["working_seats"] for p in snapshot["projects"]}
            assert owners == {A:2,B:2,C:0}

        await pool.release(alpha_builder)
        acquired = await asyncio.wait_for(standby_builder, 4)
        both.append(acquired)
        assert acquired.project == C and acquired.name == "builder-1"
        assert not alpha_second_lead.done()
    finally:
        for task in workers:
            if not task.done():
                task.cancel()
        await asyncio.gather(*workers, return_exceptions=True)
        await asyncio.gather(*(pool.release(lease) for lease in both))


@pytest.mark.asyncio
async def test_recovery_keeps_seat_identity_and_rejects_stale_release(seat_lab):
    pool = seat_lab
    with pytest.raises(ValueError, match="owning run"):
        await pool.acquire("builder", A_RUN, "build", project=B)
    old = await pool.acquire("builder", A_RUN, "build")
    first_id = old.agent_id
    await pool.release(old)
    again = await pool.acquire("builder", A_RUN, "build")
    crashed_id = again.agent_id
    await pool.release(old)
    assert first_id != crashed_id and old.seat_id == again.seat_id
    assert any(s["seat_id"] == again.seat_id and s["status"] == "working" for s in pool.snapshot(A))
    # Simulate process loss without releasing its in-memory lease.
    assert await store.recover_agents() == 1
    restored = agents.AgentPool()
    assert all(s["status"] == "resting" for s in restored.snapshot(A))
    recent = {row["id"]:row for row in await store.list_agent_runs(project=A)}
    assert recent[crashed_id]["status"] == "interrupted" and recent[crashed_id]["seat_id"] == again.seat_id
    new = await restored.acquire("builder", A_RUN, "another-build")
    try:
        assert new.seat_id == old.seat_id and new.agent_id not in recent
    finally:
        await restored.release(new)


@pytest.mark.asyncio
async def test_planning_event_uses_confirmed_project_even_if_campaign_id_matches_other_run(seat_lab):
    # A planning job has a campaign ID, but there happens to be another
    # project's real run with the same ID. Its event must stay on its own team.
    pool = seat_lab
    lead = await pool.acquire("lead", B_RUN, "lead:plan", project=A)
    try:
        snapshot = await routes.fleet_snapshot()
        [planning] = [row for row in snapshot["activity"] if row["node"] == "lead:plan"]
        assert planning["project"] == A and planning["data"]["seat_id"] == lead.seat_id
        first = await store.list_agent_runs(project=A)
        other = await store.list_agent_runs(project=B)
        assert len(first) == 1 and first[0]["seat_id"] == lead.seat_id and not other
    finally:
        await pool.release(lead)
