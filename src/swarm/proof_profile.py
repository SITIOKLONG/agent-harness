"""Fingerprints for focused cases reported by the full runner, not model text."""
from __future__ import annotations

import ast
import asyncio
import hashlib
import re
from collections.abc import Iterable
from pathlib import PurePosixPath

from pydantic import BaseModel

from .tools.worktree import _run

_OWNER = re.compile(r"(?:^|[./])(?P<module>test_acceptance_\w+)(?:\.py)?(?P<classes>(?:\.[A-Z]\w*)*)$")
_COMPONENT = re.compile(r"[A-Za-z0-9_-]+\Z")
_MAX_CASES = 16
_MAX_SOURCE = 64 * 1024


class FocusedCase(BaseModel):
    check_id: str
    locator: str
    fingerprint: str


def is_focused(check: str) -> bool:
    owner, separator, name = check.partition("::")
    if owner.endswith(".py"):
        return bool(separator and name and re.fullmatch(r"test_acceptance_\w+\.py", PurePosixPath(owner).name))
    candidate = _OWNER.search(owner)
    if not (separator and name and candidate):
        return False
    # Default pytest also discovers *_test.py. A class-shaped suffix of that
    # form may name a whole module in a test_acceptance_* package, not a class.
    return not any(part.endswith("_test") for part in candidate["classes"].split("."))


async def evidence(repo: str, revision: str, checks: Iterable[str]) -> list[FocusedCase]:
    """Build an all-or-nothing profile from bounded, unique immutable Python blobs."""
    records = sorted({check for check in checks if is_focused(check)})
    if not records or len(records) > _MAX_CASES or any(len(check) > 512 for check in records):
        return []
    paths: dict[str, tuple[list[str], str]] = {}
    for check in records:
        owner, _, name = check.partition("::")
        if owner.endswith(".py"):
            path = PurePosixPath(owner)
            if path.is_absolute() or ".." in path.parts:
                return []
            # Keep locators compatible with earlier assertions stored under dotted JUnit classnames.
            before_params, bracket, params = name.partition("[")
            classes, _, method = before_params.rpartition("::")
            case = ("." + classes.replace("::", ".") if classes else "") + "::" + method + bracket + params
            paths[check] = [owner], case
            continue
        match = _OWNER.search(owner)
        prefix = re.split(r"[./]", owner[:match.start("module")].rstrip("./"))[-7:]
        prefix = [part for part in prefix if part]
        # Pytest's JUnit prefix may include an absolute temporary worktree path.
        # Only a unique suffix corresponding to a file in the Git tree is usable.
        candidates = [
            "/".join([*prefix[i:], match["module"] + ".py"])
            for i in range(len(prefix) + 1)
            if all(_COMPONENT.fullmatch(part) for part in prefix[i:])
        ]
        paths[check] = candidates, f"{match['classes']}::{name}"
    tree_args = sorted({candidate for candidates, _ in paths.values() for candidate in candidates})
    try:
        tree = await _run(["git", "--literal-pathspecs", "-C", repo, "ls-tree", "-zl",
                           "--full-tree", revision, "--", *tree_args], timeout=6)
        blobs = {}
        for line in tree.split("\0"):
            if not line:
                continue
            metadata, path = line.split("\t", 1)
            mode, kind, oid, size = metadata.split()
            blobs[path] = (oid if mode in {"100644", "100755"} and kind == "blob"
                           and int(size) <= _MAX_SOURCE else None)
        chosen = []
        for check, (candidates, case) in paths.items():
            matches = [path for path in candidates if path in blobs]
            if len(matches) != 1 or blobs[matches[0]] is None:
                return []
            chosen.append((check, matches[0], case))
        objects = sorted({blobs[path] for _, path, _ in chosen})
        contents = await asyncio.gather(*(_run(["git", "-C", repo, "cat-file", "blob", oid], timeout=6)
                                          for oid in objects))
        if any("\ufffd" in text for text in contents):
            return []  # Never fingerprint a text blob whose encoding is ambiguous.
        fingerprints = {
            oid: hashlib.sha256(ast.dump(ast.parse(text)).encode()).hexdigest()
            for oid, text in zip(objects, contents, strict=True)
        }
        result = [
            FocusedCase(check_id=check, locator=path + case, fingerprint=fingerprints[blobs[path]])
            for check, path, case in chosen
        ]
        return result if len({case.locator for case in result}) == len(result) else []
    except (OSError, RuntimeError, ValueError, SyntaxError, TimeoutError, RecursionError):
        return []
