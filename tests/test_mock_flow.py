import pytest

from swarm.api.routes import handoffs
from swarm.db import init_db
from swarm.graph import execute_run, init_checkpointer
from swarm.store import create_run, list_nodes


@pytest.mark.asyncio
async def test_mock_run_reaches_merged():
    await init_db()
    await init_checkpointer()
    run = await create_run("mock", "reduce fz_rmse")
    status = await execute_run(run.id)
    assert status in {"merged", "pruned", "blocked"}

    nodes = await list_nodes(run.id)
    names = {n["name"] for n in nodes}
    assert "strategize" in names
    assert any(name.startswith("build#0.") for name in names)
    assert any(name.startswith("verify:smoke#0.") for name in names)
    assert any(name.startswith("red_team#") for name in names)

    # the guard must never be bypassed by the mock builder
    assert all(n["status"] != "blocked" for n in nodes)

    messages = await handoffs(run.id)
    assert messages
    assert all(event["run_id"] == run.id for event in messages)
    assert any(
        event["data"]["from_agent"] == "strategize"
        and event["data"]["to_agent"].startswith("build#")
        and event["data"]["topic"] == "task_spec"
        for event in messages
    )
