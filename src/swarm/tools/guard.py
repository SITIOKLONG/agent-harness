from __future__ import annotations

import fnmatch
import hashlib
from pathlib import Path

SKIP_DIRS = {".git", ".venv", "venv", "__pycache__", "node_modules", ".mypy_cache", ".ruff_cache"}


class GuardError(RuntimeError):
    pass


def _norm(p: str) -> str:
    return p.replace("\\", "/").lstrip("./")


def matches(path: str, pattern: str) -> bool:
    path = _norm(path)
    pattern = _norm(pattern)
    if not pattern:
        return False
    if pattern.endswith("/**"):
        return path == pattern[:-3] or path.startswith(pattern[:-2])
    if pattern.endswith("/"):
        return path.startswith(pattern)
    if fnmatch.fnmatch(path, pattern):
        return True
    # "dir/*" should also match nested files
    if pattern.endswith("/*"):
        return path.startswith(pattern[:-1])
    return False


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def snapshot(root: str | Path) -> dict[str, str]:
    root = Path(root)
    out: dict[str, str] = {}
    if not root.exists():
        return out
    for p in root.rglob("*"):
        if not p.is_file():
            continue
        if any(part in SKIP_DIRS for part in p.parts):
            continue
        rel = p.relative_to(root).as_posix()
        out[rel] = sha256_file(p)
    return out


def changed(before: dict[str, str], after: dict[str, str]) -> list[str]:
    keys = set(before) | set(after)
    return sorted(k for k in keys if before.get(k) != after.get(k))


def check(
    before: dict[str, str],
    after: dict[str, str],
    *,
    allow: list[str],
    deny: list[str],
    protected: list[str],
) -> list[str]:
    """Raise GuardError if the builder touched something it must not touch."""

    errors: list[str] = []
    for rel in changed(before, after):
        if any(matches(rel, p) for p in protected):
            errors.append(f"protected file changed: {rel}")
        if any(matches(rel, p) for p in deny):
            errors.append(f"denied path changed: {rel}")
        if allow and not any(matches(rel, p) for p in allow):
            errors.append(f"file outside allow-list changed: {rel}")

    for rel in protected:
        for path in after:
            if matches(path, rel) and before.get(path) != after.get(path):
                msg = f"protected file changed: {path}"
                if msg not in errors:
                    errors.append(msg)

    if errors:
        raise GuardError("; ".join(errors))
    return errors
