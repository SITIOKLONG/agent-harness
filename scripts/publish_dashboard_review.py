#!/usr/bin/python3 -I
"""Trusted host launcher and strict receipt validator for the Chromium audit."""
import json
import os
import re
import signal
import stat
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path

PROJECT = "agent-harness"
ORIGIN = "http://10.37.138.81:8000"
ACCOUNT = "agent-harness-review"
HOME = Path("/home") / ACCOUNT
INSTALL = Path("/usr/local/libexec/agent-harness-website-review")
RECEIPT = Path("/var/lib/agent-harness/website-review/latest.json")
CHECKS = {
    "discover": "Find this project's team directly from the project dashboard",
    "focus": "Open one topology without loading work, policy, deployment or run reports",
    "seats": "Match every named seat to the project's roster, including its Lead",
    "width-390": "Read the team page at 390px without horizontal page scrolling",
    "width-1280": "Read the team page at 1280px without horizontal page scrolling",
    "return": "Open this team's work queue and return to its topology with browser Back",
}
ERRORS = {
    "timeout", "invalid_origin", "invalid_release", "http_error", "invalid_response", "wrong_project",
    "release_changed", "browser_unavailable", "runner_failed", "invalid_receipt", "configuration",
}


def unavailable(error: str) -> dict:
    return {"state": "unavailable", "error": error if error in ERRORS else "invalid_receipt"}


def validated(raw: bytes) -> dict:
    if not raw or len(raw) > 8192:
        return unavailable("invalid_receipt")
    try:
        data = json.loads(raw)
    except (UnicodeDecodeError, ValueError, RecursionError):
        return unavailable("invalid_receipt")
    if not isinstance(data, dict) or data.get("project") != PROJECT:
        return unavailable("invalid_receipt")
    state = data.get("state")
    if state == "unavailable":
        error = data.get("error")
        return unavailable(error if isinstance(error, str) else "invalid_receipt")
    revision, checks = data.get("revision"), data.get("checks")
    if (state != "checked" or not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{40}", revision)
            or not isinstance(checks, list) or len(checks) != len(CHECKS)):
        return unavailable("invalid_receipt")
    done = {}
    for observation in checks:
        if not isinstance(observation, dict):
            return unavailable("invalid_receipt")
        key, passed = observation.get("key"), observation.get("passed")
        if not isinstance(key, str) or key not in CHECKS or key in done or not isinstance(passed, bool):
            return unavailable("invalid_receipt")
        done[key] = passed
    return {"state": "checked", "revision": revision,
            "checks": [{"key": key, "description": CHECKS[key], "passed": done[key]} for key in CHECKS]}


def collect() -> dict:
    safe_env = {"HOME": str(HOME), "PATH": "/usr/sbin:/usr/bin:/sbin:/bin",
                "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1",
                "CHROMIUM_BIN": str(INSTALL / "chromium")}
    for key in ("DASHBOARD_USER", "DASHBOARD_PASSWORD"):
        value = os.environ.pop(key, "")
        if not value:
            return unavailable("configuration")
        safe_env[key] = value
    try:
        proc = subprocess.Popen(
            ["/usr/sbin/runuser", "-u", ACCOUNT, "--", str(INSTALL / "python/bin/python"), "-I",
             str(INSTALL / "review_dashboard.py"), ORIGIN, PROJECT, str(HOME / "browser-profiles")],
            cwd="/", env=safe_env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True,
        )
    except OSError:
        return unavailable("runner_failed")
    try:
        raw, _ = proc.communicate(timeout=50)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        try:
            proc.communicate(timeout=3)
        except subprocess.TimeoutExpired:
            # The service cgroup is the backstop for a driver detached from
            # its parent group. The failed run still gets a receipt now.
            if proc.stdout:
                proc.stdout.close()
        return unavailable("timeout")
    if proc.returncode:
        return unavailable("runner_failed")
    return validated(raw)


def publish(path: Path, data: dict) -> None:
    for directory in [path.parent, *path.parent.parents]:
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise OSError("Untrusted dashboard review receipt directory")
    fd, target = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            os.fchmod(stream.fileno(), 0o644)
            json.dump(data, stream, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(target, path)
        dir_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    finally:
        Path(target).unlink(missing_ok=True)


if __name__ == "__main__":
    if os.geteuid():
        raise SystemExit("Dashboard review receipt publisher must be run by the host service")
    review = collect()
    result = {**review, "version": 1, "project": PROJECT,
              "checked_at": datetime.now(timezone.utc).isoformat()}  # noqa: UP017
    publish(RECEIPT, result)
    # No Chromium output, request header, password, or exception detail is logged.
    print(json.dumps({"project": PROJECT, "state": review["state"], "error": review.get("error")}))
