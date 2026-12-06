#!/usr/bin/python3 -I
"""Host-owned, exact-revision activator. Install an audited copy outside the repo."""
from __future__ import annotations

import argparse
import base64
import fcntl
import hashlib
import ipaddress
import json
import os
import re
import signal
import stat
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

PROJECT = "agent-harness"
UNIT = "swarm-api.service"
RUN = re.compile(r"[0-9a-f]{12}\Z")
REV = re.compile(r"[0-9a-f]{40}\Z")
LIMIT = 1_048_576
DEPLOY_API = "/api/host/deployments"
MAINTENANCE = DEPLOY_API + "/maintenance"


class DeployError(RuntimeError):
    pass


class Busy(DeployError):
    pass


@dataclass(frozen=True)
class Layout:
    etc: Path = Path("/etc/agent-harness")
    status: Path = Path("/var/lib/agent-harness/deployments")
    dropin: Path = Path("/etc/systemd/system/swarm-api.service.d/zz-active-release.conf")
    lock: Path = Path("/etc/agent-harness/activation.lock")
    home: Path = Path("/home/ethenj")
    account: str = "ethenj"

    @property
    def repo(self) -> Path:
        return self.home / PROJECT

    @property
    def releases(self) -> Path:
        return self.home / ".local/share/agent-harness/releases"

    @property
    def active_env(self) -> Path:
        return self.etc / "active-release.env"

    @property
    def requests(self) -> Path:
        return self.etc / "requests"

    @property
    def approvals(self) -> Path:
        return self.etc / "approvals"

    @property
    def journal(self) -> Path:
        return self.etc / "activation-in-progress.json"


def safe_dir(path: Path) -> None:
    # Every directory traversed before opening privileged files must be trusted.
    for candidate in [path, *path.parents]:
        info = candidate.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise DeployError(f"Untrusted host directory {candidate}")


def secure_read(path: Path, *, private: bool = True) -> bytes:
    safe_dir(path.parent)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        mask = 0o077 if private else 0o022
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & mask:
            raise DeployError(f"Untrusted host file {path}")
        data = stream.read(LIMIT + 1)
    if len(data) > LIMIT:
        raise DeployError("Host file is too large")
    return data


def atomic(path: Path, data: bytes, mode: int = 0o600) -> None:
    safe_dir(path.parent)
    fd, name = tempfile.mkstemp(dir=path.parent)
    tmp = Path(name)
    try:
        with os.fdopen(fd, "wb") as stream:
            os.fchmod(stream.fileno(), mode)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        tmp.replace(path)
        dfd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    finally:
        tmp.unlink(missing_ok=True)


def encode(data: dict) -> bytes:
    return (json.dumps(data, sort_keys=True, ensure_ascii=False) + "\n").encode()


def obj(data: bytes) -> dict:
    try:
        value = json.loads(data)
    except (UnicodeDecodeError, ValueError) as exc:
        raise DeployError("Invalid deployment JSON") from exc
    if not isinstance(value, dict):
        raise DeployError("Deployment JSON must be an object")
    return value


def exact_ids(run: str, revision: str) -> None:
    if not RUN.fullmatch(run) or not REV.fullmatch(revision):
        raise DeployError("Provide a lowercase 12-character run ID and full 40-character commit")


def validate_request(raw: bytes, run: str, revision: str) -> dict:
    exact_ids(run, revision)
    data = obj(raw)
    checks = data.get("accepted_checks")
    base = data.get("base_ref")
    if (
        data.get("version") != 1
        or data.get("project") != PROJECT
        or data.get("run_id") != run
        or data.get("revision") != revision
        or data.get("eligible") is not True
        or data.get("state") != "awaiting_host_approval"
        or not isinstance(base, str)
        or not REV.fullmatch(base)
        or base == revision
        or not isinstance(checks, list)
        or not 1 <= len(checks) <= 250
        or not all(isinstance(check, str) and 0 < len(check) <= 512 for check in checks)
    ):
        raise DeployError("Request does not show independently accepted exact revision")
    return data


def approval(layout: Layout, run: str, revision: str) -> dict:
    exact_ids(run, revision)
    accepted = secure_read(layout.requests / f"{run}.json")
    request = validate_request(accepted, run, revision)
    result = obj(secure_read(layout.approvals / f"{run}.json"))
    expected = {
        "version": 1, "project": PROJECT, "run_id": run, "revision": revision,
        "base_ref": request["base_ref"], "evidence_sha256": hashlib.sha256(accepted).hexdigest(),
    }
    if any(result.get(key) != value for key, value in expected.items()):
        raise DeployError("Host approval does not bind this exact accepted evidence")
    return expected


def command(argv: list[str], *, timeout: int = 30, capture: bool = True) -> str:
    proc = subprocess.Popen(
        argv, text=True, stdout=subprocess.PIPE if capture else None,
        stderr=subprocess.PIPE if capture else None, start_new_session=True,
        env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C.UTF-8"},
    )
    try:
        out, err = proc.communicate(timeout=timeout)
    except BaseException:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.communicate()
        raise
    if proc.returncode:
        raise subprocess.CalledProcessError(proc.returncode, argv, out, err)
    return out or ""


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Host:
    def __init__(self, layout: Layout):
        self.layout = layout
        config = obj(secure_read(layout.etc / "host.json"))
        try:
            address = ipaddress.IPv4Address(config["bind_ip"])
            port = config["port"]
            if (address.is_unspecified or address.is_multicast or type(port) is not int
                    or not 1 <= port <= 65535 or not re.fullmatch(r"[0-9.]+", config["bind_ip"])):
                raise ValueError
        except (KeyError, TypeError, ValueError) as exc:
            raise DeployError("Host config must specify an exact local IPv4 bind_ip and port") from exc
        interfaces = json.loads(command(["/usr/sbin/ip", "-j", "address", "show"]))
        if str(address) not in {a.get("local") for link in interfaces for a in link["addr_info"]}:
            raise DeployError("Host API target is not assigned locally")
        self.origin = f"http://{address}:{port}"
        self.token = secure_read(layout.etc / "host-token").decode("ascii").strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{32,160}", self.token):
            raise DeployError("Invalid host deployment token")
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())

    def api(self, path: str, payload: dict | None = None, *, public: bool = False) -> bytes:
        headers = {} if public else {"Authorization": f"Bearer {self.token}"}
        data = None if payload is None else encode(payload)
        if data is not None:
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(self.origin + path, data=data, headers=headers)
        try:
            with self.opener.open(request, timeout=5) as response:
                raw = response.read(LIMIT + 1)
        except urllib.error.HTTPError as exc:
            if exc.code == 409:
                if path == MAINTENANCE:
                    raise Busy("Host has live work; activation deferred") from None
                if path.endswith("/followup"):
                    raise Busy("Release is active; follow-up notification deferred") from None
            raise DeployError(f"Host API {path} failed (HTTP {exc.code})") from None
        if len(raw) > LIMIT:
            raise DeployError("Host API response is too large")
        return raw

    def service(self) -> tuple[int, str]:
        text = command([
            "/usr/bin/systemctl", "show", UNIT, "-p", "MainPID", "-p", "WorkingDirectory", "-p", "ActiveState"
        ])
        values = dict(line.split("=", 1) for line in text.splitlines() if "=" in line)
        if values.get("ActiveState") != "active" or int(values.get("MainPID", "0")) <= 0:
            raise DeployError("Control plane service is not active")
        return int(values["MainPID"]), values["WorkingDirectory"]

    def restart(self) -> None:
        command(["/usr/bin/systemctl", "daemon-reload"], timeout=30)
        command(["/usr/bin/systemctl", "restart", UNIT], timeout=55)

    def stopped(self) -> bool:
        result = command(["/usr/bin/systemctl", "show", UNIT, "-p", "ActiveState", "--value"])
        return result.strip() in {"inactive", "failed"}

    def ready(self, directory: str, revision: str, previous_pid: int) -> None:
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            try:
                pid, working = self.service()
                health = obj(self.api("/api/health", public=True))
                if pid != previous_pid and working == directory and health.get("ok") is True \
                        and health.get("release_ref") == revision:
                    return
            except (OSError, ValueError, DeployError, subprocess.SubprocessError):
                pass
            time.sleep(1)
        raise DeployError("Service did not become ready at the exact approved revision")

    def as_account(self, argv: list[str], *, timeout: int = 30, capture: bool = True) -> str:
        home = self.layout.home
        runtime = home / ".local/share/agent-harness/runtime/bin"
        return command([
            "/usr/sbin/runuser", "-u", self.layout.account, "--", "/usr/bin/env", "-i",
            f"HOME={home}", f"PATH={runtime}:{home}/.local/bin:/usr/bin:/bin",
            "LANG=C.UTF-8", "GIT_CONFIG_NOSYSTEM=1", "GIT_CONFIG_GLOBAL=/dev/null",
            *argv,
        ], timeout=timeout, capture=capture)

    def verify_commit(self, evidence: dict) -> None:
        args = ["/usr/bin/git", "-C", str(self.layout.repo)]
        rev, base = evidence["revision"], evidence["base_ref"]
        if self.as_account([*args, "cat-file", "-t", rev]).strip() != "commit":
            raise DeployError("Approved Git object is not an exact commit")
        self.as_account([*args, "merge-base", "--is-ancestor", base, rev])

    def stage(self, path: Path, revision: str, *, reuse: bool) -> None:
        self.as_account(["/usr/bin/bash", "-euo", "pipefail", "-c", STAGE, "stage",
                         str(self.layout.repo), str(path), revision, "yes" if reuse else "no"],
                        timeout=600, capture=False)


STAGE = '''source_repo=$1
destination=$2
revision=$3
reuse=$4
if [ "$reuse" = no ]; then
    git -C "$source_repo" -c core.hooksPath=/dev/null worktree add --detach "$destination" "$revision"
else
    test -d "$destination"
fi
cd "$destination"
test "$(git rev-parse HEAD)" = "$revision"
git diff --quiet "$revision" --
if [ "$reuse" = no ]; then
    uv venv --python 3.12 .venv
    uv pip install --python .venv/bin/python -e '.[dev]'
    (cd web && npm ci --no-audit --no-fund && npm run build)
fi
test -s web/dist/index.html
test -d web/dist/assets
.venv/bin/python -c 'from swarm.api.main import app; assert app'
'''


def active_env(raw: bytes, path: Path, revision: str) -> bytes:
    replacements = {
        "RSI_BASE_REF": revision, "HOST_RELEASE_REF": revision,
        "PROFILES_DIR": str(path / "profiles"), "PYTHONPATH": str(path / "src"),
    }
    existing = [line for line in raw.decode().splitlines()
                if line.partition("=")[0].strip() not in replacements]
    return ("\n".join([*existing, *(f"{k}={v}" for k, v in replacements.items())]) + "\n").encode()


def dropin(layout: Layout, path: Path) -> bytes:
    return (
        f"[Service]\nWorkingDirectory={path}\nEnvironmentFile={layout.active_env}\n"
        f"ExecStart=\nExecStart={path}/.venv/bin/python -m uvicorn swarm.api.main:app "
        "--host ${HOST} --port ${PORT}\n"
    ).encode()


def status(layout: Layout, evidence: dict, state: str, **detail) -> None:
    record = {
        **evidence, "state": state,
        "updated_at": datetime.now(timezone.utc).isoformat(),  # noqa: UP017 - host Python 3.10
        **detail,
    }
    atomic(layout.status / f'{evidence["run_id"]}.json', encode(record), 0o644)


def get_status(layout: Layout, run: str) -> dict:
    try:
        return obj(secure_read(layout.status / f"{run}.json", private=False))
    except FileNotFoundError:
        return {}


def approve(host: Host, run: str, revision: str) -> None:
    exact_ids(run, revision)
    layout = host.layout
    raw = host.api(f"{DEPLOY_API}/{run}/request")
    request = validate_request(raw, run, revision)
    host.verify_commit(request)
    pin = {
        "version": 1, "project": PROJECT, "run_id": run, "revision": revision,
        "base_ref": request["base_ref"], "evidence_sha256": hashlib.sha256(raw).hexdigest(),
    }
    if get_status(layout, run).get("state") in {"staged", "activating", "active"}:
        raise DeployError("This host has already approved or activated the request")
    atomic(layout.requests / f"{run}.json", raw)
    atomic(layout.approvals / f"{run}.json", encode(pin))
    status(layout, pin, "approved")


def followup(host: Host, evidence: dict, path: Path, previous: str) -> None:
    run, revision = evidence["run_id"], evidence["revision"]
    health = obj(host.api("/api/health", public=True))
    if health.get("ok") is not True or not REV.fullmatch(str(health.get("release_ref"))):
        raise DeployError("Cannot identify the serving revision for follow-up")
    if health.get("release_ref") != revision:
        status(host.layout, evidence, "active", release_path=str(path), previous_revision=previous,
               followup_superseded=True)
        raise DeployError("A later release superseded this follow-up")
    if host.service()[1] != str(path):
        raise DeployError("No follow-up can start until the attested release is running")
    host.api(f"{DEPLOY_API}/{run}/followup", {"revision": revision})
    status(host.layout, evidence, "active", release_path=str(path), previous_revision=previous,
           followup_notified=True)


def eligibility(host: Host, evidence: dict) -> None:
    raw = host.api(f'{DEPLOY_API}/{evidence["run_id"]}/request')
    validate_request(raw, evidence["run_id"], evidence["revision"])
    if hashlib.sha256(raw).hexdigest() != evidence["evidence_sha256"]:
        raise DeployError("Current eligibility no longer matches the host approval")


def idle(host: Host, lease: str) -> None:
    observed = obj(host.api(MAINTENANCE))
    if observed.get("lease") != lease or any(
        observed.get(key) != [] for key in (
            "active_runs", "active_campaigns", "active_work_orders", "active_reviews"
        )
    ):
        raise Busy("Control plane did not confirm exclusive idle maintenance")


def restore(host: Host, evidence: dict, old_env: bytes, old_dropin: bytes,
            old_directory: str, previous: str, modes: tuple[int, int]) -> None:
    layout = host.layout
    try:
        atomic(layout.active_env, old_env, modes[0])
        atomic(layout.dropin, old_dropin, modes[1])
        try:
            failed_pid = host.service()[0]
        except (DeployError, OSError, subprocess.SubprocessError):
            failed_pid = 0
        host.restart()
        host.ready(old_directory, previous, failed_pid)
    except (OSError, DeployError, subprocess.SubprocessError):
        status(layout, evidence, "failed", previous_revision=previous, rollback_ready=False)
        raise
    status(layout, evidence, "rolled_back", previous_revision=previous)
    layout.journal.unlink(missing_ok=True)


def recover(host: Host) -> None:
    """An interrupted launch can be recovered without blindly stopping new work."""
    layout = host.layout
    log = obj(secure_read(layout.journal))
    evidence = approval(layout, log["run_id"], log["revision"])
    previous, old_directory, lease = (log[k] for k in ("previous", "old_directory", "lease"))
    if not REV.fullmatch(previous) or not re.fullmatch(r"[0-9a-f]{32}", lease):
        raise DeployError("Invalid host rollback journal")
    current = get_status(layout, evidence["run_id"])
    if current.get("state") == "active":
        path = layout.releases / f'{evidence["revision"][:12]}-{evidence["run_id"]}'
        health = obj(host.api("/api/health", public=True))
        if host.service()[1] != str(path) or health.get("release_ref") != evidence["revision"]:
            raise DeployError("Committed release no longer matches the journal")
        host.api(MAINTENANCE, {"action": "release", "lease": lease})
        layout.journal.unlink()
        return
    try:
        state = obj(host.api(MAINTENANCE))
    except (OSError, DeployError):
        # We previously verified idle before writing this journal. If the
        # API cannot answer, use that receipt only while the original lease
        # is safely unexpired and systemd confirms no control plane is alive.
        if time.time() >= log["recovery_deadline"] or not host.stopped():
            raise
    else:
        if state.get("lease") is None:
            lease = uuid.uuid4().hex
            host.api(MAINTENANCE, {"action": "acquire", "lease": lease})
        idle(host, lease)
    try:
        restore(host, evidence, base64.b64decode(log["old_env"], validate=True),
                base64.b64decode(log["old_dropin"], validate=True), old_directory, previous,
                (log["old_env_mode"], log["old_dropin_mode"]))
    finally:
        host.api(MAINTENANCE, {"action": "release", "lease": lease})


def activate(host: Host, run: str, revision: str) -> None:
    layout = host.layout
    evidence = approval(layout, run, revision)
    path = layout.releases / f"{revision[:12]}-{run}"
    current = get_status(layout, run)
    if current.get("state") == "active":
        if not current.get("followup_notified") and not current.get("followup_superseded"):
            followup(host, evidence, path, current["previous_revision"])
        return
    if current.get("state") not in {"approved", "staged"} or any(
        current.get(key) != value for key, value in evidence.items()
    ):
        raise DeployError("Request is not staged or approved for this activation")
    eligibility(host, evidence)
    previous_health = obj(host.api("/api/health", public=True))
    if previous_health.get("ok") is not True or not REV.fullmatch(str(previous_health.get("release_ref"))):
        raise DeployError("Cannot identify the current release for activation")
    if previous_health.get("release_ref") != evidence["base_ref"]:
        status(layout, evidence, "failed", reason="stale_base")
        raise DeployError("Approved candidate no longer extends the active release")
    host.verify_commit(evidence)
    # Do not acquire the time-bounded drain lease while installation runs.
    try:
        host.stage(path, revision, reuse=current.get("state") == "staged")
    except (OSError, DeployError, subprocess.SubprocessError):
        status(layout, evidence, "failed")
        raise
    status(layout, evidence, "staged", release_path=str(path))
    old_pid, old_directory = host.service()
    health = obj(host.api("/api/health", public=True))
    previous = health.get("release_ref")
    if not isinstance(previous, str) or not REV.fullmatch(previous) or health.get("ok") is not True:
        raise DeployError("Cannot identify the healthy previous revision for rollback")
    if previous != evidence["base_ref"]:
        raise DeployError("Active release changed while staging the candidate")
    old_path = Path(old_directory)
    if old_path.parent != layout.releases or not re.fullmatch(r"[0-9a-f-]+", old_path.name):
        raise DeployError("Previous release is not in the managed release directory")
    if host.as_account(["/usr/bin/git", "-C", old_directory, "rev-parse", "HEAD"]).strip() != previous:
        raise DeployError("Previous serving revision does not match its Git checkout")
    old_env = secure_read(layout.active_env, private=False)
    old_dropin = secure_read(layout.dropin, private=False)
    modes = (stat.S_IMODE(layout.active_env.stat().st_mode), stat.S_IMODE(layout.dropin.stat().st_mode))
    lease = uuid.uuid4().hex
    recovery_deadline = time.time() + 240  # Strictly below the API's 300-second lease.
    host.api(MAINTENANCE, {"action": "acquire", "lease": lease})
    try:
        idle(host, lease)
        eligibility(host, evidence)
        if host.service() != (old_pid, old_directory) or obj(host.api("/api/health", public=True)).get(
            "release_ref"
        ) != previous:
            raise DeployError("Previous release changed after the maintenance lease")
        atomic(layout.journal, encode({
            **evidence, "previous": previous, "old_directory": old_directory, "lease": lease,
            "recovery_deadline": recovery_deadline,
            "old_env": base64.b64encode(old_env).decode(),
            "old_dropin": base64.b64encode(old_dropin).decode(),
            "old_env_mode": modes[0], "old_dropin_mode": modes[1],
        }))
        status(layout, evidence, "activating", release_path=str(path), previous_revision=previous)
        try:
            atomic(layout.active_env, active_env(old_env, path, revision), modes[0])
            atomic(layout.dropin, dropin(layout, path), modes[1])
            host.restart()
            host.ready(str(path), revision, old_pid)
        except BaseException:
            restore(host, evidence, old_env, old_dropin, old_directory, previous, modes)
            raise
        status(layout, evidence, "active", release_path=str(path), previous_revision=previous,
               followup_notified=False)
    finally:
        host.api(MAINTENANCE, {"action": "release", "lease": lease})
    layout.journal.unlink()
    followup(host, evidence, path, previous)


@contextmanager
def serialized(path: Path):
    safe_dir(path.parent)
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    with os.fdopen(fd, "r+b") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o077:
            raise DeployError("Deployment lock is not host-owned")
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Busy("Another host activation is in progress") from None
        yield


def tick(host: Host) -> None:
    for item in sorted(host.layout.approvals.glob("*.json")):
        if not RUN.fullmatch(item.stem):
            continue
        current = get_status(host.layout, item.stem)
        if current.get("state") not in {"approved", "staged", "active"} or any(
            current.get(key) for key in ("followup_notified", "followup_superseded")
        ):
            continue
        revision = obj(secure_read(item)).get("revision")
        if not isinstance(revision, str):
            raise DeployError("Host approval is incomplete")
        activate(host, item.stem, revision)
        # A single timer wake-up never starts several consecutive restarts.
        return


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    operations = parser.add_subparsers(dest="operation", required=True)
    for action in ("approve", "activate"):
        sub = operations.add_parser(action)
        sub.add_argument("--run-id", required=True)
        sub.add_argument("--revision", required=True)
    operations.add_parser("tick")
    args = parser.parse_args()
    try:
        if os.geteuid() != 0:
            raise DeployError("Must be invoked by the host operator")
        launcher = Path(__file__).absolute()
        safe_dir(launcher.parent)
        if launcher.is_symlink() or launcher.stat().st_uid != 0 or launcher.stat().st_mode & 0o022:
            raise DeployError("Use an audited host-owned launcher outside any candidate checkout")
        layout = Layout()
        with serialized(layout.lock):
            def terminate(*_args):
                raise KeyboardInterrupt

            signal.signal(signal.SIGTERM, terminate)
            host = Host(layout)
            if layout.journal.exists():
                recover(host)
            if args.operation == "tick":
                tick(host)
            elif args.operation == "approve":
                approve(host, args.run_id, args.revision)
            else:
                activate(host, args.run_id, args.revision)
        return 0
    except Busy as exc:
        print(str(exc))
        return 0 if args.operation == "tick" else 75
    except KeyboardInterrupt:
        print("Host release interrupted")
        return 130
    except (DeployError, OSError, ValueError, subprocess.SubprocessError) as exc:
        # Host credentials are never included in an argv, traced payload, or message.
        print(f"Host release failed: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
