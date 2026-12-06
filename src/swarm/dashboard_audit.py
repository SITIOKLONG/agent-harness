"""Read the host's bounded, revision-specific browser evidence for the Lead and Red Team."""
import json
import os
import stat
from datetime import UTC, datetime
from pathlib import Path

from .config import settings


HOST_UID = 0


def current(project: str) -> dict | None:
    path = settings.dashboard_audit_file
    if not path or project != settings.rsi_project:
        return None
    unavailable = {"state": "unavailable", "checks": []}
    try:
        with os.fdopen(os.open(Path(path), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != HOST_UID or info.st_mode & 0o022 or info.st_size > 16384:
                return unavailable
            data = json.loads(stream.read(16385))
        age = (datetime.now(UTC) - datetime.fromisoformat(data["checked_at"])).total_seconds()
        if (not 0 <= age < 1200 or data["project"] != project or data["state"] != "checked"
                or not settings.host_release_ref or data["revision"] != settings.host_release_ref):
            return unavailable
        checks = data["checks"]
        required = {"discover", "focus", "seats", "width-390", "width-1280", "return"}
        if (not isinstance(checks, list) or len(checks) != len(required)
                or {c["key"] for c in checks} != required or any(
                    type(c["passed"]) is not bool or not isinstance(c["description"], str)
                    or not 0 < len(c["description"]) < 200 for c in checks)):
            return unavailable
        return {"state": "checked", "checked_at": data["checked_at"], "revision": data["revision"], "checks": checks}
    except (OSError, ValueError, KeyError, TypeError, OverflowError):
        return unavailable
