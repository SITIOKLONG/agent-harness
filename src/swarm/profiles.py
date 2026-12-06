from __future__ import annotations

from pathlib import Path

import yaml

from .config import settings
from .schemas import Manifest


class ProfileError(RuntimeError):
    pass


def profiles_dir() -> Path:
    return Path(settings.profiles_dir).resolve()


def load_manifest(name: str) -> Manifest:
    if "/" in name or ".." in name:
        raise ProfileError(f"invalid profile name: {name}")
    base = profiles_dir() / name
    for candidate in (base / "manifest.yaml", base / "manifest.yml"):
        if candidate.exists():
            data = yaml.safe_load(candidate.read_text()) or {}
            data.setdefault("name", name)
            return Manifest(**data)
    raise ProfileError(f"profile not found: {name}")


def list_manifests() -> list[Manifest]:
    out: list[Manifest] = []
    root = profiles_dir()
    if not root.exists():
        return out
    for d in sorted(root.iterdir()):
        if not d.is_dir():
            continue
        try:
            out.append(load_manifest(d.name))
        except Exception:
            continue
    return out
