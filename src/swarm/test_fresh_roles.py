"""Regression for the competitive follow-up path at the CLI invocation boundary."""

import json
from pathlib import Path

import pytest
from langgraph.checkpoint.memory import MemorySaver
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from swarm import events, graph, store
from swarm.agents import AgentPool
from swarm.api import routes
from swarm.models import Base
from swarm.schemas import Manifest


@pytest.mark.asyncio
async def test_followup_uses_fresh_provider_calls_and_project_scoped_context(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'roles.db'}")
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        session = async_sessionmaker(engine, expire_on_commit=False)
        for module in (events, routes, store):
            monkeypatch.setattr(module, "Session", session)

        repo = tmp_path / "repo"
        repo.mkdir()
        (repo / "candidate.txt").write_text("baseline\n")
        runs_dir = tmp_path / "runs"
        manifest = Manifest(name="research", repo=str(repo), allow=["candidate.txt"])
        monkeypatch.setattr(graph, "load_manifest", lambda _: manifest)
        monkeypatch.setattr(graph, "_saver", MemorySaver())
        for name, value in {
            "runs_dir": str(runs_dir),
            "builder_backend": "codex",
            "builder_backends": "codex,opencode",
            "builder_slots": 2,
            "strategist_backend": "codex",
            "codex_bin": "fake-codex",
            "opencode_bin": "fake-opencode",
            "codex_home": None,
            "codex_extra_args": "",
            "max_attempts": 0,
        }.items():
            monkeypatch.setattr(graph.settings, name, value)
        monkeypatch.setattr(graph, "pool", AgentPool())

        oldest = await store.create_run(manifest.name, "Improve the candidate")
        fillers = [
            await store.create_run(manifest.name, "Improve the candidate") for _ in range(6)
        ]
        prior = await store.create_run(manifest.name, "Improve the candidate (old goal)")
        prior_chat = "PRIVATE_PRIOR_CHAT_TRANSCRIPT"
        foreign_event = "FOREIGN_PROJECT_EVENT_PAYLOAD"
        session_ids = ("prior-codex-thread-712", "prior-opencode-session-914")
        await store.update_run(prior.id, status="merged", cost={"provider_sessions": session_ids})
        node = await store.add_node(prior.id, "build#0.0", "builder")
        await store.finish_node(node, "done", score=0.125, detail=prior_chat)
        await events.bus.publish(
            prior.id, role="builder", message=prior_chat, data={"provider_sessions": session_ids},
        )
        foreign = await store.create_run("research-shadow", "Improve the candidate (old goal)")
        await events.bus.publish(foreign.id, message=foreign_event, data={"raw": foreign_event})
        feedback = "Previous branch was pruned at smoke. Try a different approach."
        followup = await store.create_run(
            manifest.name, "Improve the candidate (follow-up)", parent_id=prior.id,
            metadata={"search_feedback": feedback, "backtracked_from": prior.id},
        )
        steering = "HUMAN_STEERING_FOR_THIS_RUN"
        await store.update_run(followup.id, steering=steering)

        calls = []
        task = "FRESH_STRUCTURED_TASK"
        hint = "FRESH_STRUCTURED_HINT"

        async def fake_spawn(*argv, cwd, **_kwargs):
            class Process:
                returncode = 0

                async def communicate(self, stdin=None):
                    calls.append((argv, Path(cwd), stdin))
                    if "read-only" in argv:
                        return json.dumps({
                            "goal": "ignored model goal", "summary": task,
                            "focus_files": ["candidate.txt"], "hints": [hint],
                        }).encode(), b""
                    if "--standalone" in argv:
                        self.returncode = 1  # Exercise the compatibility fallback too.
                        return b"", b"unknown option --standalone"
                    (Path(cwd) / "candidate.txt").write_text("synthetic edit\n")
                    return b"synthetic builder result", b""

            return Process()

        monkeypatch.setattr(graph.asyncio, "create_subprocess_exec", fake_spawn)
        # No verify command is configured, so the real graph prunes without running a gate.
        assert await graph.execute_run(followup.id) == "pruned"

        (strategist,) = [call for call in calls if "read-only" in call[0]]
        args, _, stdin = strategist
        assert args[:5] == ("fake-codex", "-a", "never", "exec", "--ephemeral")
        prompt = stdin.decode()
        assert f"PROJECT: {manifest.name}\nGOAL: {followup.goal}\n" in prompt
        assert f"HUMAN STEERING: {steering}\n" in prompt
        assert f"STRUCTURED SEARCH FEEDBACK: {feedback}\n" in prompt
        history = prompt.split("RECENT RUNS:\n", 1)[1].split("ALLOWED PATHS:", 1)[0].splitlines()
        assert history == [
            f"- {followup.id} status=running best_score=None",
            f"- {prior.id} status=merged best_score=0.125",
            *(f"- {run.id} status=queued best_score=None" for run in reversed(fillers)),
        ]

        (codex_call,) = [call for call in calls if "workspace-write" in call[0]]
        codex, _, codex_stdin = codex_call
        assert codex[:5] == ("fake-codex", "-a", "never", "exec", "--ephemeral")
        assert codex[-1] == "-" and codex_stdin is not None
        opencode = [args for args, _, _ in calls if args[0] == "fake-opencode"]
        fresh_run = ("run", "--model", graph.settings.opencode_model, "--auto", "--format", "json")
        assert [args[1:-1] for args in opencode] == [("--standalone", *fresh_run), fresh_run]
        for builder_prompt in (codex_stdin.decode(), *(arg[-1] for arg in opencode)):
            assert all(item in builder_prompt for item in (followup.goal, task, hint, "candidate.txt"))

        for argv, cwd, stdin in calls:
            assert not {"resume", "--resume", "--session", "--continue"}.intersection(argv)
            if "read-only" not in argv:
                assert cwd.parent == runs_dir / followup.id
            outgoing = "\n".join((*argv, (stdin or b"").decode()))
            for forbidden in (
                prior_chat, foreign_event, *session_ids, foreign.id, oldest.id, prior.goal,
            ):
                assert forbidden not in outgoing

        foreign_events = await routes.events(run_id=foreign.id)
        assert [event["message"] for event in foreign_events] == [foreign_event]
        followup_events = await routes.events(run_id=followup.id)
        assert followup_events and {event["run_id"] for event in followup_events} == {followup.id}
        assert any(event["data"].get("topic") == "task_spec" for event in followup_events)
        assert all(marker not in json.dumps(followup_events) for marker in (prior_chat, foreign_event))
    finally:
        await engine.dispose()
