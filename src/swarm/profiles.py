from __future__ import annotations

from pathlib import Path

import yaml

from .config import settings
from .install import INSTALL_DIR
from .schemas import Manifest


class ProfileError(RuntimeError):
    pass


def profiles_dir() -> Path:
    return Path(settings.profiles_dir).resolve()


def load_manifest(name: str) -> Manifest:
    if "/" in name or ".." in name:
        raise ProfileError(f"invalid profile name: {name}")
    installed = Path(INSTALL_DIR).is_dir()
    if installed and name != "project":
        raise ProfileError(f"profile not found: {name}")
    base = profiles_dir() / name
    for candidate in (base / "manifest.yaml", base / "manifest.yml"):
        if candidate.exists():
            data = yaml.safe_load(candidate.read_text()) or {}
            data.setdefault("name", name)
            data.setdefault("workflow", "software")
            manifest = Manifest(**data)
            if installed:
                root = Path.cwd().parent
                if (manifest.name != "project" or manifest.repo != str(root)
                        or manifest.worktree != "git" or manifest.backend != "local"):
                    raise ProfileError("installation profile must target its parent Git repository")
            if manifest.name in {part.strip() for part in settings.delegated_projects.split(",")}:
                manifest.enabled = False
            return manifest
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
