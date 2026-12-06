# Security

This is a private lab tool, not a multi-tenant service.

## Network

- Put AGX and rl-ip on ZeroTier/Tailscale. Bind the API to `127.0.0.1` and put Caddy in front.
- Never expose the worker (`:9000`) or the API (`:8000`) to the public internet.
- Use `infra/Caddyfile` basic auth (replace the hash).

## Tokens

- `WORKER_TOKEN` is shared between AGX and rl-ip. Rotate it if a machine is lost.
- `DEEPSEEK_API_KEY` lives in `.env`; `.env` is gitignored.
- Codex credentials live in the service user's `CODEX_HOME` (e.g. `/home/ethenj/.codex`).
  Do not commit `auth.json`.

## Code execution

The worker executes a project's `verify.sh` with the permissions of the worker user. Treat a
profile as code you trust. The builder runs in a worktree with the harness enforcing an
allow-list, but the model still runs shell commands inside that worktree; use a dedicated Unix
user and a private machine.

## What is protected

The guard hash-checks the verifier, evaluation code, `AGENTS.md`, and any `.swarm/` files.
A candidate that touches them is marked `blocked` before metrics are read.

## Reporting

If a candidate produces a suspiciously large improvement, inspect the diff and the red-team
verdict. The dashboard records every event; do not accept a run you cannot replay.
