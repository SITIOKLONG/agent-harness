import json
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from swarm import benchmark, graph
from swarm.db import init_db
from swarm.schemas import Manifest, Metrics, RedVerdict, TaskSpec
from swarm.store import create_run, get_run, list_nodes
from swarm.tools import coding


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()


async def fixture(tmp_path, monkeypatch, *, unavailable=False):
    repo = tmp_path / "robotics"
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "config", "user.email", "fixture@localhost")
    git(repo, "config", "user.name", "Fixture")
    (repo / "gain.txt").write_text("0.2")
    (repo / "simulate.py").write_text("""
import json, os, random
from pathlib import Path
gain = float(Path("gain.txt").read_text())
scores = {}
for seed in json.loads(os.environ["SWARM_BENCHMARK_SEEDS"]):
    rng = random.Random(seed)
    position, velocity = rng.choice((-1, 1)) * rng.uniform(0.4, 1), 0.
    loss = 0.
    for _ in range(80):
        velocity += 0.1 * (-gain * position - 0.8 * velocity)
        position += 0.1 * velocity
        loss += position ** 2
    scores[seed] = loss
print(json.dumps(dict(passed=True, score=sum(scores.values())/len(scores),
                      benchmark_id="servo-v1", seed_scores=scores)))
""")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "Pinned controller and immutable simulation")
    manifest = Manifest(
        name="robotics-test", repo=str(repo), worktree="git", allow=["gain.txt"], protected=["simulate.py"],
        paired_benchmark={"benchmark_id": "servo-v1", "seeds": [1, 5, 9], "min_improvement": 0.3},
        verify=dict.fromkeys(("smoke", "medium", "full"), shlex.quote(sys.executable) + " simulate.py"),
    )
    parent_scores = []
    seen = []

    async def plan(*args, **kwargs):
        return TaskSpec(goal="Reduce position loss", summary="Tune the controller gain")

    async def builder(_manifest, wt, _task, error, _run_id, attempt, **kwargs):
        seen.append(error)
        # First attempt deliberately fails to produce a candidate. The repair is real.
        if attempt:
            # Second attempt provides a real but worse candidate; third adjusts from its feedback.
            (Path(wt.path) / "gain.txt").write_text("0.05" if attempt == 1 else "1.0")
        return coding.BuildResult("Fixture tuning agent", "fixture")

    async def reviewer(*args, **kwargs):
        parent_scores.append(kwargs["parent_score"])
        if unavailable:
            raise RuntimeError("simulated provider outage")
        return RedVerdict(decision="approve", reasons=["Checked immutable simulation and paired seeds"])

    monkeypatch.setattr(graph, "load_manifest", lambda _: manifest)
    monkeypatch.setattr(graph.strategist, "strategize", plan)
    monkeypatch.setattr(graph.coding, "build", builder)
    monkeypatch.setattr(graph.red_team, "review", reviewer)
    monkeypatch.setattr(graph.settings, "builder_slots", 1)
    monkeypatch.setattr(graph.settings, "red_team_slots", 1)
    monkeypatch.setattr(graph.settings, "report_enabled", False)
    monkeypatch.setattr(graph.settings, "max_attempts", 2)
    monkeypatch.setattr(graph.settings, "runs_dir", str(tmp_path / "runs"))
    monkeypatch.setattr(graph.settings, "checkpointer", "sqlite")
    monkeypatch.setattr(graph.settings, "checkpointer_url", str(tmp_path / "checkpoint.db"))
    monkeypatch.setattr(graph.settings, "auto_approve", False)
    return repo, manifest, parent_scores, seen


@pytest.mark.asyncio
async def test_paired_simulation_retry_and_checkpointed_publish(tmp_path, monkeypatch):
    repo, manifest, parent_scores, seen = await fixture(tmp_path, monkeypatch)
    base = git(repo, "rev-parse", "HEAD")
    await init_db()
    await graph.init_checkpointer()
    try:
        run = await create_run(manifest.name, "Reduce position error in paired simulation")
        assert await graph.execute_run(run.id) == "waiting_approval"
        assert seen[0] is None and "no substantive candidate" in seen[1]
        assert "noise margin" in seen[2]
        assert parent_scores[0] is not None
        assert git(repo, "rev-parse", "HEAD") == base

        # Reopen a real persistent checkpoint, instead of retaining a Python graph/saver.
        await graph.close_checkpointer()
        await graph.init_checkpointer()
        assert await graph.approve_run(run.id) == "merged"
        published = await get_run(run.id)
        result = json.loads((tmp_path / "runs" / run.id / "publish.json").read_text())
        assert result["benchmark"]["benchmark_id"] == "servo-v1"
        assert min(result["benchmark"]["paired_improvements"].values()) > 0.3
        assert git(repo, "rev-parse", f"{published.cost['published_ref']}^") == base
        assert git(repo, "rev-parse", "HEAD") == base
        nodes = await list_nodes(run.id)
        assert not any(n["name"] == "verify:smoke#0.0" for n in nodes)
    finally:
        await graph.close_checkpointer()


@pytest.mark.asyncio
async def test_peer_service_failure_is_not_research_rejection(tmp_path, monkeypatch):
    _, manifest, _, _ = await fixture(tmp_path, monkeypatch, unavailable=True)
    await init_db()
    await graph.init_checkpointer()
    try:
        run = await create_run(manifest.name, "Compare real candidate")
        assert await graph.execute_run(run.id) == "review_unavailable"
        assert not (tmp_path / "runs" / run.id / "publish.json").exists()
    finally:
        await graph.close_checkpointer()


def test_paired_benchmark_requires_exact_seeds_direction_and_margin(tmp_path):
    manifest = Manifest(name="m", repo=str(tmp_path), worktree="git", score="max",
                        paired_benchmark={"benchmark_id": "v", "seeds": [1, 2, 3], "min_improvement": 0.5},
                        verify={"medium": "check", "full": "check"})
    p = Metrics(passed=True, score=1, benchmark_id="v", seed_scores={1: 1, 2: 1, 3: 1})
    c = Metrics(passed=True, score=2, benchmark_id="v", seed_scores={1: 2, 2: 2, 3: 1.1})
    assert "noise margin" in benchmark.compare(manifest, p, c)[1]
    assert "exact" in benchmark.compare(manifest, p, c.model_copy(update={"seed_scores": {1: 2}}))[1]
    assert benchmark.compare(manifest, p, c.model_copy(update={"seed_scores": {1: 2, 2: 2, 3: 2}}))[1] is None


@pytest.mark.asyncio
async def test_broken_persistent_backend_never_falls_back(monkeypatch, tmp_path):
    await graph.close_checkpointer()
    monkeypatch.setattr(graph.settings, "checkpointer", "sqlite")
    monkeypatch.setattr(graph.settings, "checkpointer_url", str(tmp_path / "missing" / "db"))
    with pytest.raises(RuntimeError, match="Configured sqlite"):
        await graph.init_checkpointer()
    assert graph._saver is None


@pytest.mark.asyncio
async def test_software_lead_cannot_publish_before_full_parent_gate_or_repeat_on_resume(tmp_path, monkeypatch):
    from swarm import research_round as roles

    _, manifest, _, _ = await fixture(tmp_path, monkeypatch)
    manifest.workflow = "software"
    calls = []

    async def role(actor, schema, prompt, payload):
        calls.append((actor, schema))
        if schema is roles.Advice:
            return schema(diagnosis="Gain is too low", hypothesis="Increase gain", falsification="No loss reduction")
        if schema is TaskSpec:
            return schema(summary="Raise gain in isolation", focus_files=["gain.txt"])
        if "work_order" in payload and "full_gate" not in payload:
            return schema(approved=True, reason="Controlled benchmark")
        assert payload["full_gate"]["passed"] and min(payload["parent_comparison"]["paired_improvements"].values()) > .3
        return schema(approved=True, reason="Verified reduced position error across the locked seeds")

    monkeypatch.setattr(roles, "model", role)
    await init_db()
    await graph.init_checkpointer()
    try:
        run = await create_run(manifest.name, "Reduce position loss")
        assert await graph.execute_run(run.id) == "waiting_approval"
        assert [actor for actor, _ in calls] == ["Astra", "Lead", "Astra", "Lead"]
        names = [n["name"] for n in await list_nodes(run.id)]
        assert names.index("baseline:full") < names.index("lead:decision")
        assert await graph.approve_run(run.id) == "merged"
        assert len(calls) == 4
    finally:
        await graph.close_checkpointer()
