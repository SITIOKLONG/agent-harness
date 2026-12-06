import pytest

from swarm import rsi
from swarm.db import Session, init_db
from swarm.models import RsiCampaign
from swarm.store import get_run, update_run


@pytest.mark.asyncio
async def test_rsi_records_published_revision_and_stops(monkeypatch):
    await init_db()
    key = "rsi-stop-test"
    async with Session() as session:
        session.add(RsiCampaign(id=key, goal="improve accessibility"))
        await session.commit()

    async def publish(run_id):
        run = await get_run(run_id)
        assert run.cost["rsi_id"] == key
        assert run.cost["rsi_iteration"] == 1
        await update_run(run_id, status="merged")
        await rsi.stop(key)

    monkeypatch.setattr(rsi, "execute_run", publish)
    await rsi._loop(key, "improve accessibility", None, "test-base")
    result = await rsi.campaign(key)
    assert result["status"] == "stopped"
    assert result["iteration"] == 1
    assert result["last_published"] == result["current_run"]
