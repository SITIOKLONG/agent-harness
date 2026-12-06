"""Optional host-authored, scope-bound checks for smoke-score ties only."""
from __future__ import annotations

import asyncio
from dataclasses import asdict, dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile

from .config import settings
from .db import Session
from .evolution import scope_for
from .models import RsiWork, Run
from .schemas import Manifest
from .tools import worktree
from .tools.process import communicate

_OWNER_UID = 0
_SCOPE = re.compile(r"[0-9a-f]{24}\Z")
_COMMIT = re.compile(r"[0-9a-f]{40,64}\Z")
_TEST_FILE = re.compile(r"test_acceptance_[A-Za-z0-9_]{1,60}\.py\Z")
_TIMEOUT = 25
_BWRAP = "/usr/bin/bwrap"
_COUNTERS = ("collected", "passed", "assertions", "errors", "skipped")

# Keep the candidate import path out of Python initialization. This plugin
# records what pytest actually ran, and never copies any test text or output.
_RUNNER = r"""
import json
from pathlib import Path
import sys
import pytest

sys.path.insert(0, "/candidate/src")
sys.path.insert(1, "/candidate")

class Receipt:
    counts = dict(collected=0, passed=0, assertions=0, errors=0, skipped=0)

    def pytest_collection_finish(self, session):
        self.counts["collected"] = len(session.items)

    @pytest.hookimpl(hookwrapper=True)
    def pytest_runtest_makereport(self, item, call):
        outcome = yield
        result = outcome.get_result()
        if result.skipped:
            self.counts["skipped"] += 1
        elif result.failed:
            if (result.when == "call" and call.excinfo is not None
                    and isinstance(call.excinfo.value, AssertionError) and not hasattr(result, "wasxfail")):
                self.counts["assertions"] += 1
            else:
                self.counts["errors"] += 1
        elif result.when == "call" and result.passed:
            self.counts["passed"] += 1

receipt = Receipt()
status = pytest.main(["-q", "-c", "/dev/null", "--noconftest", "--strict-markers", "-p", "no:cacheprovider",
                      "--import-mode=importlib", sys.argv[1]], plugins=[receipt])
Path("/result/counts.json").write_text(json.dumps(receipt.counts))
raise SystemExit(status)
"""


class Unavailable(RuntimeError):
    """Installed comparator could not be trusted or executed."""


@dataclass(frozen=True)
class Contract:
    scope: str
    base_ref: str
    test_file: str
    source: bytes

    def summary(self) -> dict:
        return {"scope": self.scope, "base_ref": self.base_ref, "check": self.test_file,
                "check_sha256": hashlib.sha256(self.source).hexdigest()}


@dataclass(frozen=True)
class Probe:
    state: str
    reason: str = ""
    collected: int = 0
    passed: int = 0
    assertions: int = 0
    errors: int = 0
    skipped: int = 0

    def data(self) -> dict:
        return asdict(self)


def _trusted_file(fd: int, filename: str, limit: int) -> bytes:
    file = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    with os.fdopen(file, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != _OWNER_UID
                or info.st_mode & 0o022 or info.st_size > limit):
            raise Unavailable("Operator check is not a bounded, host-owned regular file")
        content = stream.read(limit + 1)
        if len(content) > limit:
            raise Unavailable("Operator check exceeds its size limit")
        return content


def _read_contract(directory: Path, project: str, work_key: str, scope: str, base: str) -> Contract | None:
    if not _SCOPE.fullmatch(scope) or not _COMMIT.fullmatch(base):
        return None
    try:
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            info = os.fstat(fd)
            if info.st_uid != _OWNER_UID or info.st_mode & 0o022:
                raise Unavailable("Operator checks directory is not host-owned and read-only to the app")
            try:
                raw = _trusted_file(fd, scope + ".json", 4096)
            except FileNotFoundError:
                return None
            data = json.loads(raw)
            if (not isinstance(data, dict) or set(data) != {
                    "version", "project", "work_key", "scope", "base_ref", "test_file",
            } or type(data["version"]) is not int or data["version"] != 1):
                raise Unavailable("Operator check contract is invalid")
            if (data["project"], data["work_key"], data["scope"], data["base_ref"]) != (
                    project, work_key, scope, base,
            ):
                return None
            name = data["test_file"]
            if not isinstance(name, str) or not _TEST_FILE.fullmatch(name):
                raise Unavailable("Operator check path is not an allowlisted pytest filename")
            return Contract(scope, base, name, _trusted_file(fd, name, 65536))
        finally:
            os.close(fd)
    except (OSError, ValueError, UnicodeError, RecursionError) as exc:
        raise Unavailable("Operator check directory or selected contract could not be read") from exc


async def contract_for(manifest: Manifest, run_id: str, base: str | None) -> Contract | None:
    directory = settings.work_checks_dir
    if not directory or manifest.name != settings.rsi_project or manifest.worktree != "git" or not base:
        return None
    async with Session() as session:
        run = await session.get(Run, run_id)
        if not run or run.project != manifest.name or run.cost.get("base_ref") != base:
            return None
        campaign_id, work_key = run.cost.get("rsi_id"), run.cost.get("rsi_work")
        if not campaign_id or not work_key:
            return None
        work = await session.get(RsiWork, (campaign_id, work_key))
        if not work or work.status != "running" or work.run_id != run.id:
            return None
        scope = scope_for(manifest.name, {"title": work.title, "acceptance": work.acceptance})
        if scope != run.cost.get("evolution_scope"):
            return None
    return await asyncio.to_thread(_read_contract, directory, manifest.name, work_key, scope, base)


def _command(root: Path, test: Path, output: Path) -> list[str]:
    cmd = [
        _BWRAP, "--unshare-all", "--die-with-parent", "--new-session", "--cap-drop", "ALL",
        "--clearenv", "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp",
        "--setenv", "HOME", "/tmp", "--setenv", "PATH", "/usr/bin:/bin",
        "--setenv", "PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1",
    ]
    # Expose only the OS libraries and the exact installed Python runtime,
    # not the service home, environment, run artifacts, or host checks directory.
    mounts = {"/usr/lib", "/lib", "/lib64", "/etc/ld.so.cache", sys.prefix, sys.base_prefix}
    launcher = Path(sys.executable)
    if launcher.is_symlink():
        alias = (launcher.parent / launcher.readlink()).parent.parent
        # uv venvs can refer to a stable alias for the exact versioned runtime.
        # Bind the alias, not its enclosing service directory.
        if alias.resolve() == Path(sys.base_prefix).resolve():
            mounts.add(str(alias))
    for path in sorted(mounts):
        if Path(path).exists():
            cmd += ["--ro-bind", path, path]
    return cmd + [
        "--ro-bind", str(root), "/candidate",
        "--ro-bind", str(test), "/check/" + test.name,
        "--bind", str(output), "/result", "--chdir", "/candidate", "--",
        sys.executable, "-I", "-B", "-c", _RUNNER, "/check/" + test.name,
    ]


async def probe(contract: Contract, checkout: str) -> Probe:
    root = Path(checkout).resolve()
    try:
        if await worktree.resolve_commit(str(root)) != contract.base_ref:
            return Probe("unavailable", "Selection tree did not extend the pinned base")
        with tempfile.TemporaryDirectory(prefix="swarm-compare-") as tmp:
            scratch = Path(tmp)
            test = scratch / contract.test_file
            test.write_bytes(contract.source)
            result = scratch / "out"
            result.mkdir()
            process = await asyncio.create_subprocess_exec(
                *_command(root, test, result), start_new_session=True, env={},
                stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await communicate(process, _TIMEOUT)
            receipt = result / "counts.json"
            if not receipt.is_file() or receipt.is_symlink() or receipt.stat().st_size > 4096:
                return Probe("unavailable", "Selection sandbox did not return a valid execution receipt")
            counts = json.loads(receipt.read_bytes())
    except TimeoutError:
        return Probe("unavailable", "Selection check timed out")
    except (OSError, ValueError, RuntimeError, RecursionError):
        return Probe("unavailable", "Selection check could not be executed in its sandbox")
    if (not isinstance(counts, dict) or set(counts) != set(_COUNTERS)
            or any(type(value) is not int or not 0 <= value <= 250 for value in counts.values())):
        return Probe("unavailable", "Selection check returned invalid execution counts")
    if (counts["skipped"] or counts["errors"] or not counts["collected"]
            or counts["collected"] != counts["passed"] + counts["assertions"]):
        return Probe("unavailable", "Selection check collection/setup/code error or no executed tests", **counts)
    if process.returncode == 0 and counts["passed"] and not counts["assertions"]:
        return Probe("passed", **counts)
    if process.returncode == 1 and counts["assertions"]:
        return Probe("assertion_failed", **counts)
    return Probe("unavailable", "Selection check did not produce an assertion verdict", **counts)
