"""Create an independent installation without loading the caller's settings."""
from __future__ import annotations

import json
import os
import secrets
import subprocess
import uuid
from pathlib import Path
from urllib.parse import urlsplit

INSTALL_DIR = ".swarm-install"
CHECKOUT = "agent-harness"


def _git_env() -> dict[str, str]:
    # Git hooks and worktree tooling can export repository-local overrides.
    names = subprocess.check_output(["git", "rev-parse", "--local-env-vars"], text=True)
    return {key: value for key, value in os.environ.items() if key not in names.splitlines()}


def bootstrap(project: Path, upstream: str, port: int) -> Path:
    root = project.resolve(strict=True)
    if not 1 <= port <= 65535:
        raise ValueError("choose a dedicated port between 1 and 65535")
    env = _git_env()

    def git(path: Path, *args: str) -> str:
        return subprocess.check_output(["git", "-C", str(path), *args], env=env, text=True).strip()

    if Path(git(root, "rev-parse", "--show-toplevel")).resolve() != root:
        raise ValueError("project must be the root of a Git working tree")
    if (git(root, "ls-files", "--", CHECKOUT)
            or git(root, "ls-tree", "HEAD", "--", CHECKOUT)):
        raise ValueError(f"project already tracks {CHECKOUT}")

    source = Path(upstream).expanduser()
    if source.exists():
        upstream = str(source.resolve())
    elif upstream.startswith(("http://", "https://")) and urlsplit(upstream).username is not None:
        raise ValueError("use Git's credential helper instead of credentials in the upstream URL")
    checkout = root / CHECKOUT
    fresh = not checkout.exists() and not checkout.is_symlink()
    if not fresh:
        if (checkout.is_symlink() or (checkout / ".git").is_symlink()
                or not (checkout / ".git").is_dir()):
            raise ValueError(f"{checkout} is not an independent harness checkout")
        origin = subprocess.run(
            ["git", "-C", str(checkout), "config", "--local", "--get-all", "remote.origin.url"],
            env=env, capture_output=True, text=True,
        )
        if (origin.returncode or origin.stdout.splitlines() != [upstream]
                or Path(git(checkout, "rev-parse", "--show-toplevel")).resolve() != checkout):
            raise ValueError(f"{checkout} does not match the requested upstream")

    def exclude(repo: Path, entry: str) -> None:
        path = Path(git(repo, "rev-parse", "--path-format=absolute", "--git-path", "info/exclude"))
        if path.is_symlink() or path.parent.is_symlink():
            raise ValueError(f"refusing symlinked Git exclude file: {path}")
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a+b") as file:
            file.seek(0)
            contents = file.read()
            line = entry.encode()
            if line not in contents.splitlines():
                file.write((b"\n" if contents and not contents.endswith(b"\n") else b"") + line + b"\n")

    exclude(root, f"/{CHECKOUT}/")
    if subprocess.run(
        ["git", "-C", str(root), "check-ignore", "-q", "--", f"{CHECKOUT}/"],
        env=env, check=False,
    ).returncode:
        raise ValueError(f"project ignore rules override the exclusion for {CHECKOUT}/")

    if not fresh:
        if not ((checkout / INSTALL_DIR / "profiles/project/manifest.yaml").is_file()
                and (checkout / ".env").is_file()):
            raise ValueError(f"{checkout} has no complete installation; inspect it before retrying")
        return checkout

    checkout.mkdir()  # Never clone into an unrelated directory, even if it is empty.
    git(root, "clone", "--no-local", "--", upstream, str(checkout))
    if git(checkout, "ls-files", "--", ".env", INSTALL_DIR):
        raise ValueError("upstream tracks reserved local configuration paths")
    exclude(checkout, f"/{INSTALL_DIR}/")
    exclude(checkout, "/.env")
    local = checkout / INSTALL_DIR
    local.mkdir(mode=0o700)
    profile = local / "profiles/project"
    profile.mkdir(parents=True)
    (local / "codex").mkdir(mode=0o700)
    (profile / "manifest.yaml").write_text(json.dumps({
        "name": "project", "enabled": False, "repo": str(root),
        "worktree": "git", "backend": "local", "workflow": "software",
    }, indent=2) + "\n")
    values = {
        "INSTANCE_ID": uuid.uuid4().hex,
        "RSI_PROJECT": "project",
        "HOST": "127.0.0.1",
        "PORT": str(port),
        "DATABASE_URL": f"sqlite+aiosqlite:///./{INSTALL_DIR}/swarm.db",
        "CHECKPOINTER": "sqlite",
        "CHECKPOINTER_URL": f"{INSTALL_DIR}/checkpoints.db",
        "RUNS_DIR": f"{INSTALL_DIR}/runs",
        "CODEX_HOME": f"{INSTALL_DIR}/codex",
        "BUILDER_BACKENDS": "mock",
        "AUTO_APPROVE": "false",
        "DASHBOARD_PASSWORD": secrets.token_urlsafe(32),
        "FLEET_READ_TOKEN": secrets.token_urlsafe(32),
    }
    fd = os.open(checkout / ".env", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as file:
        for key, value in values.items():
            file.write(f"{key}={value}\n")
    return checkout
