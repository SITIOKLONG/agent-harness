# ── AGX ───────────────────────────────────────────────────────────────
# Copy .env.example to .env and fill:
#   DATABASE_URL=postgresql+asyncpg://swarm:swarm@127.0.0.1:5432/swarm
#   CHECKPOINTER=postgres
#   CHECKPOINTER_URL=postgresql://swarm:swarm@127.0.0.1:5432/swarm
#   BUILDER_BACKEND=codex
#   CODEX_BIN=/usr/local/bin/codex-vpn
#   DEEPSEEK_API_KEY=...
#   WORKER_URL=http://127.0.0.1:19000
#
# The AGX -> rl-ip port 9000 is blocked by rl-ip's firewall, so the control
# plane reaches the worker through an SSH tunnel:
#   ssh -N -L 127.0.0.1:19000:127.0.0.1:9000 rl@143.89.46.69
# Install infra/systemd/swarm-worker-tunnel.service to keep it alive.
#
# Then:
#   docker compose up -d postgres
#   uv venv --python 3.12 && uv pip install -e .
#   cd web && npm ci && npm run build && cd ..
#   sudo cp infra/systemd/swarm-api.service /etc/systemd/system/
#   sudo systemctl daemon-reload && sudo systemctl enable --now swarm-api
#
# ── rl-ip ─────────────────────────────────────────────────────────────
# Copy the repo to /home/rl/agent-harness and create .env.worker:
#   WORKER_TOKEN=<same token as AGX>
#   WORKER_SLOTS=3
#   WORKER_OUT=/home/dataset/jacksit/mud/runs/worker
#
# Then:
#   uv venv --python 3.12 && uv pip install -e .
#   sudo cp infra/systemd/swarm-worker.service /etc/systemd/system/
#   sudo systemctl daemon-reload && sudo systemctl enable --now swarm-worker
#
# ── edge ──────────────────────────────────────────────────────────────
# caddy run --config infra/Caddyfile
# Dashboard: http://<agx-zerotier-ip>:8080
