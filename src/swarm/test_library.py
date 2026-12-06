"""Library regression for passing but ineligible branches."""
from contextlib import asynccontextmanager

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from swarm import library
from swarm.api.routes import router
from swarm.models import Base, DeskItem, DeskRun, EventRow, NodeRun, Run, utcnow


class LibraryReadSession(Session):
    async def execute(self, statement):
        return super().execute(statement)


@pytest.mark.asyncio
async def test_passing_pruned_child_is_only_a_failed_approach(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'library.db'}")

    @asynccontextmanager
    async def read_session():
        with LibraryReadSession(engine) as db:
            yield db
    try:
        Base.metadata.create_all(engine)
        monkeypatch.setattr(library, "Session", read_session)
        monkeypatch.setattr(library.settings, "runs_dir", str(tmp_path))
        report = tmp_path / "pruned" / "report.json"
        report.parent.mkdir()
        report.write_text("{}")
        base, child, sibling = "a" * 40, "b" * 40, "c" * 40
        with Session(engine) as db, db.begin():
            db.add_all([
                Run(id="parent", project="a", status="merged", cost={"published_ref": base}),
                Run(id="pruned", project="a", status="pruned", parent_id="parent",
                    cost={"base_ref": base, "published_ref": "d" * 40}),
                Run(id="sibling", project="a", status="merged", parent_id="parent",
                    cost={"base_ref": base, "published_ref": sibling}),
                Run(id="foreign", project="b", status="blocked", parent_id="parent"),
                Run(id="blocked", project="a", status="blocked"),
                Run(id="rejected", project="a", status="rejected"),
                Run(id="pending", project="a", status="waiting_approval",
                    cost={"published_ref": "e" * 40}),
            ])
            db.flush()
            db.add_all([
                DeskRun(run_id="pruned", base=base, head=child),
                DeskRun(run_id="pending", base=base, head=sibling),
                NodeRun(id="gate", run_id="pruned", role="verifier", name="verify:full",
                        status="done", ended_at=utcnow(), metrics={"passed": True}, score=1.0),
                EventRow(run_id="pruned", node="prune", kind="status",
                         message="pruned: acceptance evidence missing"),
                EventRow(run_id="rejected", node="publish", kind="status",
                         message="approval denied"),
                NodeRun(id="builder", run_id="blocked", name="build#0", role="builder",
                        status="blocked", detail="dependency unavailable"),
            ])
            db.flush()
            db.add(DeskItem(run_id="pruned", item_id="item-1", spec={}))

        app = FastAPI()
        app.include_router(router)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            async def get(project="a", **params):
                response = await client.get(f"/api/projects/{project}/library", params=params)
                assert response.status_code == 200, response.text
                return response.json()

            failures = await get(q="ACCEPTANCE EVIDENCE")
            [entry] = failures["entries"]
            assert entry["run_id"] == "pruned"
            assert entry["revision"] == child and entry["parent_revision"] == base
            assert entry["publication"] == "not published"
            assert entry["validation"] == {"stage": "verify:full", "passed": True, "score": 1.0}
            assert entry["reason"] == "pruned: acceptance evidence missing"
            assert entry["links"] == {
                "run": "/r/pruned", "parent": "/r/parent", "evidence": "/r/pruned#library-evidence",
                "work_items": "/api/runs/pruned/work-items", "report": "/api/runs/pruned/report",
            }
            assert (await get(q="dependency unavailable"))["entries"][0]["run_id"] == "blocked"
            assert (await get(q="approval denied"))["entries"][0]["run_id"] == "rejected"
            assert (await get("b", q="pruned"))["entries"] == []
            [foreign] = (await get("b"))["entries"]
            assert foreign["run_id"] == "foreign" and foreign["links"]["parent"] is None
            assert foreign["parent_revision"] is None

            approved = await get(view="approved-bases", limit=1)
            assert approved["next_offset"] == 1
            rest = await get(view="approved-bases", limit=1, offset=1)
            assert rest["next_offset"] is None
            assert {x["run_id"] for x in approved["entries"] + rest["entries"]} == {
                "parent", "sibling",
            }
            assert [x["run_id"] for x in (await get(view="verified"))["entries"]] == ["pending"]
    finally:
        engine.dispose()
