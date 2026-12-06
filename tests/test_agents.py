import pytest

from swarm.agents import pool
from swarm.db import init_db


@pytest.mark.asyncio
async def test_pool_tracks_working_and_resting():
    await init_db()
    slot = await pool.acquire("builder", "test-run", "build#0.0")
    assert slot.status == "working"
    assert any(s["name"] == slot.name and s["status"] == "working" for s in pool.snapshot())

    await pool.release(slot, "done")
    assert slot.status == "resting"
    assert any(s["name"] == slot.name and s["status"] == "resting" for s in pool.snapshot())


@pytest.mark.asyncio
async def test_pool_respects_capacity():
    await init_db()
    slots = []
    for i in range(pool.capacities()["builder"]):
        slots.append(await pool.acquire("builder", "test-cap", f"build#0.{i}"))
    assert len([s for s in pool.snapshot() if s["role"] == "builder" and s["status"] == "working"]) >= 1
    for s in slots:
        await pool.release(s, "done")
