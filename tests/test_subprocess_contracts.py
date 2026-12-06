import asyncio
import json
import shlex
import sys
from pathlib import Path

import httpx
import pytest
from pydantic import BaseModel

from swarm import codex_llm
from swarm.schemas import Manifest, TaskSpec
from swarm.tools import coding, verify
from swarm.tools.worktree import Worktree
from worker import main as worker


def executable(tmp_path, name, body):
    path = tmp_path / name
    path.write_text(f"#!{sys.executable}\n" + body)
    path.chmod(0o755)
    return str(path)


def worktree(tmp_path):
    directory = tmp_path / "work"
    directory.mkdir()
    return Worktree(path=str(directory), repo=str(directory), mode="copy")


def use_settings(monkeypatch, tmp_path, **updates):
    for k, v in {"runs_dir": str(tmp_path / "runs"), "codex_home": None, "codex_extra_args": "", **updates}.items():
        monkeypatch.setattr(coding.settings, k, v)


class Decision(BaseModel):
    accepted: bool


async def test_codex_reviewer_falls_back_only_on_schema_rejection(monkeypatch, tmp_path):
    calls = tmp_path / "calls"
    reviewer = executable(tmp_path, "reviewer", f"""
import os, sys
from pathlib import Path
args = sys.argv[1:]
assert args[:3] == ['-a', 'never', 'exec'] and args[-1] == '-'
assert '--ephemeral' in args and args[args.index('-s') + 1] == 'read-only'
assert not os.environ.get('CODEX_THREAD_ID') and not os.environ.get('DATABASE_URL')
prompt = sys.stdin.read()
assert 'test-system' in prompt and 'test-user' in prompt
with Path({str(calls)!r}).open('a') as stream:
    stream.write('checked\\n')
if '--output-schema' in args:
    print('invalid schema for response format', file=sys.stderr)
    sys.exit(1)
assert 'JSON SCHEMA:' in prompt
Path(args[args.index('-o') + 1]).write_text('{{"accepted":true}}')
""")
    use_settings(monkeypatch, tmp_path, codex_bin=reviewer)
    monkeypatch.setenv("CODEX_THREAD_ID", "wrong-thread")
    result = await codex_llm.structured(Decision, "test-system", "test-user", timeout=3)
    assert result.accepted
    assert calls.read_text().splitlines() == ["checked", "checked"]


async def test_codex_reviewer_rejects_nonzero_even_with_valid_looking_response(monkeypatch, tmp_path):
    calls = tmp_path / "calls"
    reviewer = executable(tmp_path, "reviewer", f"""
import sys
from pathlib import Path
args = sys.argv[1:]
with Path({str(calls)!r}).open('a') as stream:
    stream.write('checked\\n')
Path(args[args.index('-o') + 1]).write_text('{{"accepted":true}}')
print("provider unavailable", file=sys.stderr)
sys.exit(3)
""")
    use_settings(monkeypatch, tmp_path, codex_bin=reviewer)
    with pytest.raises(codex_llm.CodexError, match="provider unavailable"):
        await codex_llm.structured(Decision, "system", "user", timeout=3)
    assert calls.read_text().splitlines() == ["checked"]


async def test_builder_round_robin_uses_ephemeral_codex_stdin_and_fresh_opencode(monkeypatch, tmp_path):
    wt = worktree(tmp_path)
    codex = executable(tmp_path, "codex", """
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
Path("codex-call.json").write_text(json.dumps(args))
assert args[:3] == ['-a', 'never', 'exec']
assert args[-1] == '-' and '--ephemeral' in args
assert os.environ.get('CODEX_THREAD_ID') is None
assert os.environ.get('DATABASE_URL') is None
assert 'GOAL: reduce paired loss' in sys.stdin.read()
Path(args[args.index('-o') + 1]).write_text('candidate completed')
print(json.dumps({'type':'turn.completed'}))
""")
    opencode = executable(tmp_path, "opencode", """
import json, sys
from pathlib import Path
args = sys.argv[1:]
Path("opencode-call.json").write_text(json.dumps(args))
assert args[:2] == ['--standalone', 'run']
assert not {'--continue', '--session', '--fork'} & set(args)
assert 'GOAL: reduce paired loss' in args[-1]
print(json.dumps({'type':'step_finish'}))
""")
    monkeypatch.setenv("CODEX_THREAD_ID", "inherited-control-plane-thread")
    use_settings(monkeypatch, tmp_path, builder_backend="mock", builder_backends="codex,opencode",
                 codex_bin=codex, opencode_bin=opencode, builder_timeout_s=5)
    manifest = Manifest(name="demo")
    spec = TaskSpec(goal="reduce paired loss")
    first = await coding.build(manifest, wt, spec, None, "routing", 0, variant=0)
    second = await coding.build(manifest, wt, spec, None, "routing", 0, variant=1)
    assert first.backend == "codex" and first.summary == "candidate completed"
    assert second.backend == "opencode"
    assert not (Path(wt.path) / "notes").exists()


async def test_timeout_never_returns_a_candidate_or_leaves_descendants(monkeypatch, tmp_path):
    wt = worktree(tmp_path)
    codex = executable(tmp_path, "codex", """
import subprocess, sys, time
from pathlib import Path
args = sys.argv[1:]
assert sys.stdin.read()
subprocess.Popen([sys.executable, '-c', "import time; from pathlib import Path; time.sleep(0.55); Path('escaped').touch()"])
Path('spawned').touch()
Path(args[args.index('-o') + 1]).write_text('pretend success')
time.sleep(10)
""")
    use_settings(monkeypatch, tmp_path, builder_backend="codex", builder_backends="",
                 codex_bin=codex, builder_timeout_s=0.25)
    with pytest.raises(coding.BuilderUnavailable, match="timed out"):
        await coding.build(Manifest(name="demo"), wt, TaskSpec(goal="x"), None, "timeout", 0)
    assert (Path(wt.path) / "spawned").exists()
    await asyncio.sleep(0.6)
    assert not (Path(wt.path) / "escaped").exists()


async def test_missing_builder_and_exit_zero_terminal_failure_are_not_candidates(monkeypatch, tmp_path):
    wt = worktree(tmp_path)
    use_settings(monkeypatch, tmp_path, builder_backend="opencode", builder_backends="",
                 opencode_bin=str(tmp_path / "missing"), builder_timeout_s=5)
    with pytest.raises(coding.BuilderUnavailable, match="opencode could not start"):
        await coding.build(Manifest(name="demo"), wt, TaskSpec(), None, "missing", 0)
    provider_error = executable(tmp_path, "provider-error", 'print(\'{"type":"error"}\')\n')
    monkeypatch.setattr(coding.settings, "opencode_bin", provider_error)
    with pytest.raises(coding.BuilderUnavailable, match="terminal error"):
        await coding.build(Manifest(name="demo"), wt, TaskSpec(), None, "provider", 0)


async def test_opencode_only_falls_back_for_unsupported_standalone(monkeypatch, tmp_path):
    wt = worktree(tmp_path)
    stub = executable(tmp_path, "opencode", """
import json, sys
from pathlib import Path
args = sys.argv[1:]
with Path("calls.jsonl").open("a") as f:
    f.write(json.dumps(args) + "\\n")
if '--standalone' in args:
    print('unknown argument: standalone', file=sys.stderr)
    sys.exit(2)
print('{"type":"step_finish"}')
""")
    use_settings(monkeypatch, tmp_path, builder_backend="opencode", builder_backends="",
                 opencode_bin=stub, builder_timeout_s=5)
    assert (await coding.build(Manifest(name="demo"), wt, TaskSpec(), None, "standalone", 0)).backend == "opencode"
    calls = [json.loads(line) for line in (Path(wt.path) / "calls.jsonl").read_text().splitlines()]
    assert len(calls) == 2 and calls[0][0] == "--standalone" and calls[1][0] == "run"


def script(tmp_path, name, body):
    path = tmp_path / name
    path.write_text(body)
    return shlex.join([sys.executable, str(path)])


@pytest.mark.parametrize("to_file", [False, True])
async def test_local_verifier_authoritative_info_and_nonzero_exit(monkeypatch, tmp_path, to_file):
    use_settings(monkeypatch, tmp_path)
    cmd = script(tmp_path, "verify.py", f"""
import json, os
from pathlib import Path
assert 'DATABASE_URL' not in os.environ and 'WORKER_TOKEN' not in os.environ
data = json.dumps(dict(passed=True, score=2, run_id="untrusted", tier="smoke", verified_checks=["spoofed"]))
if {to_file!r}:
    Path(os.environ["SWARM_METRICS"]).write_text(data)
else:
    print(data)
Path(os.environ["SWARM_JUNIT_XML"]).write_text(
    '<testsuite><testcase classname="test_acceptance_verifier" name="passed"/>'
    '<testcase classname="test_acceptance_verifier" name="skipped"><skipped/></testcase></testsuite>'
)
""")
    m = Manifest(name="demo", verify={"full": cmd, "medium": cmd + "; exit 2"})
    passed = await verify.run(m, "full", "actual", str(tmp_path))
    assert (passed.passed, passed.run_id, passed.tier) == (True, "actual", "full")
    assert passed.verified_checks == ["test_acceptance_verifier::passed"]
    failed = await verify.run(m, "medium", "actual", str(tmp_path))
    assert not failed.passed and "exited 2" in failed.error
    assert not failed.verified_checks


async def test_worker_round_trip_matches_local_paired_protocol(monkeypatch, tmp_path):
    monkeypatch.setattr(worker, "TOKEN", "fixture-token")
    monkeypatch.setattr(worker, "OUT", tmp_path)
    monkeypatch.setattr(worker, "SLOTS", 1)
    monkeypatch.setattr(verify.settings, "worker_token", "fixture-token")
    monkeypatch.setattr(verify, "_POLL_INTERVAL_S", 0.02)
    monkeypatch.setenv("WORKER_TOKEN", "worker-control-plane-token")
    transport = httpx.ASGITransport(app=worker.app)
    real_client = httpx.AsyncClient
    monkeypatch.setattr(verify.httpx, "AsyncClient", lambda **kw: real_client(transport=transport, **kw))
    cmd = script(tmp_path, "simulator.py", """
import json, os
assert 'WORKER_TOKEN' not in os.environ
assert os.environ["SWARM_ATTEMPT"] == "2"
seeds = json.loads(os.environ["SWARM_BENCHMARK_SEEDS"])
assert seeds == [1, 5, 9]
score = 10 if os.environ["SWARM_BENCHMARK_ROLE"] == "parent" else 1
print(json.dumps(dict(passed=True, score=score, seed_scores={s:score for s in seeds},
                      benchmark_id="servo-v1", run_id="fake", tier="smoke")))
""")
    manifest = Manifest(
        name="demo", repo=str(tmp_path), worktree="git", backend="worker", worker_url="http://worker",
        paired_benchmark={"benchmark_id": "servo-v1", "seeds": [1, 5, 9], "min_improvement": 1},
        verify={"medium": cmd + "; exit 3", "full": cmd},
    )
    async with worker.lifespan(worker.app):
        parent = await verify.run(manifest, "full", "paired", str(tmp_path), 2, role="parent")
        candidate = await verify.run(manifest, "full", "paired", str(tmp_path), 2)
        failed = await verify.run(manifest, "medium", "paired", str(tmp_path), 2)
    assert parent.passed and parent.seed_scores == {1: 10, 5: 10, 9: 10}
    assert candidate.passed and candidate.seed_scores == {1: 1, 5: 1, 9: 1}
    assert (candidate.run_id, candidate.tier) == ("paired", "full")
    assert not failed.passed and "exited 3" in failed.error
