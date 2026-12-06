"""Targeted integration smoke check with a disposable SQLite DB and Node 22+."""
import json
import subprocess
from pathlib import Path

import pytest
from sqlalchemy import select

from swarm.api.routes import handoffs, lineage
from swarm.db import Session, init_db
from swarm.events import bus
from swarm.messages import handoff
from swarm.models import AgentRow, EventRow, Run


def test_web_graph_keeps_recorded_seats_and_project_buckets():
    web = Path(__file__).resolve().parents[2] / "web"
    result = subprocess.run(
        ["node", "--experimental-strip-types", "src/tests/fleet-seats.mjs"],
        cwd=web, text=True, capture_output=True, timeout=15,
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.asyncio
async def test_fleet_handoff_attribution():
    await init_db()
    projects = ("fleet-alpha", "fleet-beta")
    async with Session() as session:
        for project in projects:
            session.add(Run(id=project, project=project))
            for slot in ("builder-1", "red-1"):
                session.add(AgentRow(id=f"{project}-{slot}", run_id=project, name=slot))
        await session.commit()

    urls, expected = {}, {}
    for project in projects:
        body = f"{project} review\n" + "Verify the measured result. " * 24 + "\nEnd of message."
        await handoff(
            project, "build#0.0", "red_team#0", "review", body,
            from_slot="builder-1", to_slot="red-1",
            from_agent_id=f"{project}-builder-1", to_agent_id=f"{project}-red-1",
        )
        await bus.publish(
            project, kind="message", message="arbitrary chat",
            data={"from_agent": "build#0.0", "to_agent": "red_team#0"},
        )
        urls[f"/api/projects/{project}/lineage"] = await lineage(project)
        urls[f"/api/runs/{project}/handoffs"] = await handoffs(project)

        async with Session() as session:
            event, = (await session.scalars(
                select(EventRow).where(EventRow.run_id == project, EventRow.kind == "handoff")
            )).all()
            assert event.message == body
            run = await session.get(Run, event.run_id)
            expected[project] = {
                "id": event.id, "project": run.project, "run": event.run_id,
                "message": event.message,
            }
            for side, role, slot in (
                ("from", "build#0.0", "builder-1"), ("to", "red_team#0", "red-1"),
            ):
                agent = await session.get(AgentRow, event.data[f"{side}_agent_id"])
                assert agent.run_id == event.run_id and agent.name == slot
                assert event.data[f"{side}_agent"] == role
                assert event.data[f"{side}_slot"] == slot
                expected[project].update({
                    f"{side}_agent": role, f"{side}_slot": slot,
                    f"{side}_agent_id": agent.id,
                })

    web = Path(__file__).resolve().parents[2] / "web"
    result = subprocess.run(
        ["node", "--experimental-strip-types", "src/tests/fleet-attribution.mjs"],
        cwd=web, input=json.dumps({"urls": urls, "expected": expected}, default=str),
        text=True, capture_output=True, timeout=15,
    )
    assert result.returncode == 0, result.stdout + result.stderr
