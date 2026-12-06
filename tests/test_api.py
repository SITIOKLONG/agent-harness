import httpx
import pytest

from swarm.api.main import app


@pytest.mark.asyncio
async def test_health_and_projects():
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        health = await client.get("/api/health")
        assert health.status_code == 200
        assert health.json()["ok"] is True

        projects = await client.get("/api/projects")
        assert projects.status_code == 200
        names = {p["name"] for p in projects.json()}
        assert "mock" in names
