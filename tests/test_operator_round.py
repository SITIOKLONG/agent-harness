import json
import runpy
from pathlib import Path

import pytest

from swarm import research_round as run

EXAMPLE = Path(__file__).resolve().parents[1] / "docs/examples/paired-round"


@pytest.fixture(autouse=True)
def isolated_locks(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))


def sample(tmp_path):
    prepare = runpy.run_path(str(EXAMPLE / "prepare.py"))["prepare"]
    import os

    if len(os.sched_getaffinity(0)) < 3:
        pytest.skip("CPU adapter needs two training and one evaluation slot")
    path = prepare(tmp_path / "external")
    spec = run.Round.model_validate_json(path.read_text())
    for name in ("repo", "checkpoint", "reference", "oracle", "train_split", "eval_split"):
        setattr(spec, name, path.parent / getattr(spec, name))
    return spec


@pytest.mark.asyncio
async def test_one_round_preserves_ctrl_proof_and_only_promotes_a_qualified_candidate(
    tmp_path, monkeypatch
):
    spec = sample(tmp_path)
    roles = []

    async def roles_call(role, schema, prompt, payload):
        roles.append((role, schema))
        if schema == run.Advice:
            return schema(
                diagnosis="Slow convergence",
                hypothesis="Increase rate",
                falsification="No paired improvement",
            )
        if schema == run.Matrix:
            return schema(
                reason="One factor",
                arms=[run.Arm(factor="learning-rate", specification="Increase rate")],
            )
        if schema == run.Review:
            return schema(approved=True, reason="Matched compute")
        if schema == run.Edit:
            return schema(summary="Test larger rate", original="0.01", replacement="0.2")
        assert payload["allowed"] == ["learning-rate"]
        return schema(selection="learning-rate", reason="Higher paired external scores")

    monkeypatch.setattr(run, "model", roles_call)
    state = await run.execute(spec, tmp_path / "trial")
    assert [r for r, _ in roles] == ["Astra", "Lead", "Astra", "Sol", "Lead"]
    assert state["status"] == "completed" and state["handoff"]["revision"] != spec.revision
    assert set(state["arms"]["CTRL"]) == {"2", "8"}
    assert (spec.repo / "learning_rate.txt").read_text() == "0.01\n"
    assert run.digest(Path(state["handoff"]["checkpoint"])) == state["handoff"]["sha256"]
    assert set(state["arms"]) == {"CTRL", "reference", "oracle", "parent", "learning-rate"}


@pytest.mark.asyncio
async def test_gate_rejects_ineligible_lead_choice_and_keeps_all_rows(tmp_path, monkeypatch):
    spec = sample(tmp_path)

    async def dispatch(role, schema, prompt, data):
        if schema == run.Advice:
            return schema(diagnosis="d", hypothesis="h", falsification="f")
        if schema == run.Matrix:
            return schema(reason="r", arms=[run.Arm(factor="learning-rate", specification="test")])
        if schema == run.Review:
            return schema(approved=True, reason="r")
        if schema == run.Edit:
            return schema(summary="slower", original="0.01", replacement="0.001")
        assert "learning-rate" not in data["allowed"]
        return schema(selection="learning-rate", reason="invalid")

    monkeypatch.setattr(run, "model", dispatch)
    out = tmp_path / "trial"
    with pytest.raises(ValueError, match="ineligible"):
        await run.execute(spec, out)
    state = json.loads((out / "round.json").read_text())
    assert state["status"] == "blocked" and "handoff" not in state
    assert len(state["arms"]["learning-rate"]["8"]["cases"]) == len(spec.cases)
    pre = {
        "cases": [
            {"id": c.id, "completed": False, "cause": "timeout", "metrics": {}} for c in spec.cases
        ]
    }
    metrics, violations = run.scores(spec, pre)
    assert metrics["stress"]["worst"] == spec.failure_score and violations
    pre["cases"].pop()
    with pytest.raises(ValueError, match="every case"):
        run.scores(spec, pre)


@pytest.mark.asyncio
async def test_lead_uses_deepseek_and_rejected_preflight_dispatches_no_workers(
    tmp_path, monkeypatch
):
    from swarm import rsi_strategy

    async def api(schema, system, goal, *, model):
        assert model == "deepseek-flash"
        return schema(
            milestones=[{"key": "check", "title": "Check", "acceptance": "Compare measurements"}]
        )

    monkeypatch.setattr(run.llm, "structured", api)
    monkeypatch.setattr(run.llm, "llm_available", lambda: True)
    assert (await rsi_strategy.propose("Measure"))[0].key == "check"
    spec = sample(tmp_path)

    async def reject(role, schema, prompt, body):
        if schema == run.Advice:
            return schema(diagnosis="d", hypothesis="h", falsification="f")
        if schema == run.Matrix:
            return schema(
                reason="one factor", arms=[run.Arm(factor="learning-rate", specification="e")]
            )
        assert role == "Astra" and schema == run.Review
        return schema(approved=False, reason="Overlapping sources")

    monkeypatch.setattr(run, "model", reject)
    out = tmp_path / "trial"
    with pytest.raises(ValueError, match="Preflight review blocked"):
        await run.execute(spec, out)
    assert not (out / "CTRL").exists()
    spec.eval_split.write_text(spec.train_split.read_text())
    with pytest.raises(ValueError, match="share source groups"):
        await run.execute(spec, tmp_path / "other")


@pytest.mark.asyncio
async def test_project_run_api_records_fleet_handoffs_and_scoped_measurements(tmp_path, monkeypatch):
    import asyncio

    import httpx
    import yaml

    from swarm.api.main import app
    from swarm.config import settings
    from swarm.db import init_db

    await init_db()
    spec = sample(tmp_path)
    profiles = tmp_path / "profiles"
    project = profiles / "trial"
    project.mkdir(parents=True)
    monkeypatch.setattr(settings, "profiles_dir", str(profiles))
    monkeypatch.setattr(settings, "runs_dir", str(tmp_path / "results"))
    (project / "manifest.yaml").write_text(yaml.safe_dump({
        "name": "trial", "repo": str(spec.repo), "worktree": "git",
        "workflow": "paired-research", "allow": ["learning_rate.txt"],
    }))
    calls = []

    async def dispatch(actor, schema, prompt, payload):
        calls.append((actor, schema))
        if schema is run.Advice:
            return schema(diagnosis="Slow convergence", hypothesis="Increase rate", falsification="No gain")
        if schema is run.Matrix:
            return schema(reason="One factor", arms=[run.Arm(factor="learning-rate", specification="Increase rate")])
        if schema is run.Review:
            return schema(approved=True, reason="Paired samples")
        if schema is run.Edit:
            return schema(summary="Increase rate", original="0.01", replacement="0.2")
        assert payload["allowed"] == ["learning-rate"]
        return schema(selection="learning-rate", reason="Higher paired performance")

    monkeypatch.setattr(run, "model", dispatch)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        request = {"project":"trial", "goal":""}
        assert (await client.post("/api/runs", json=request)).status_code == 409
        (project / "research-round.json").write_text(spec.model_dump_json())
        response = await client.post("/api/runs", json=request)
        assert response.status_code == 200, response.text
        rid = response.json()["id"]
        path = f"/api/projects/trial/research/{rid}"
        async with asyncio.timeout(40):
            while True:
                result = (await client.get(f"/api/runs/{rid}")).json()["run"]
                if result["status"] not in {"running", "queued"}:
                    break
                await asyncio.sleep(.05)
        assert result["status"] == "completed", result
        assert result["goal"] == spec.goal
        report = (await client.get(path)).json()
        assert report["decision"]["selection"] == "learning-rate"
        assert len(report["arms"]["CTRL"]["8"]["cases"]) == len(spec.cases)
        assert (await client.get(f"/api/projects/unrelated/research/{rid}")).status_code == 404
        messages = (await client.get(f"/api/runs/{rid}/handoffs")).json()
        assert len(messages) >= 4
        assert all(event["data"]["to_agent_id"] for event in messages)
        assert all(event["data"]["from_agent_id"] for event in messages if event["data"]["topic"] == "research_assignment")
        assert [actor for actor, _ in calls] == ["Astra", "Lead", "Astra", "Sol", "Lead"]


@pytest.mark.asyncio
async def test_duplicated_control_returns_to_lead_before_preflight(tmp_path, monkeypatch):
    spec = sample(tmp_path)
    spec.interim_evaluation = "training-only"
    matrices = 0
    reviews = 0

    async def dispatch(actor, schema, prompt, data):
        nonlocal matrices, reviews
        if schema is run.Advice:
            return schema(diagnosis="d", hypothesis="h", falsification="f")
        if schema is run.Matrix:
            matrices += 1
            arm = run.Arm(factor="learning-rate", specification="Increase the rate")
            if matrices == 1:
                return schema(reason="Repeated CTRL", arms=[arm, arm])
            assert "CTRL is added automatically" in data["previous_review"]["reason"]
            return schema(reason="One candidate", arms=[arm])
        if schema is run.Review:
            reviews += 1
            assert len(data["matrix"]["arms"]) == 1
            return schema(approved=True, reason="Matched")
        if schema is run.Edit:
            return schema(summary="Increase rate", original="0.01", replacement="0.2")
        return schema(selection="learning-rate", reason="Paired gain")

    monkeypatch.setattr(run, "model", dispatch)
    result = await run.execute(spec, tmp_path / "trial")
    assert (matrices, reviews, result["status"]) == (2, 1, "completed")
    assert set(result["arms"]["CTRL"]) == set(result["arms"]["learning-rate"]) == {"8"}
