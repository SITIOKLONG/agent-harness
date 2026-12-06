# One harness per project

Use a separate installation when projects should have their own queue, agent
slots, and lifecycle. Existing profile-based self-hosted setups are unchanged.

## Bootstrap and start

From a trusted harness checkout, point bootstrap at the root of a Git project
with an initial commit. Pick a free loopback port unique to this installation.

```sh
swarm bootstrap /path/to/project --upstream git@github.com:SITIOKLONG/agent-harness.git --port 8811
cd /path/to/project/agent-harness
python -m venv .venv
.venv/bin/python -m pip install -e .
# Optional dashboard assets, using this checkout's frontend dependencies
(cd web && npm ci && npm run build)
.venv/bin/swarm serve
```

Use the same upstream and a different port for the next project. For a local
upstream, pass its absolute path. Bootstrap makes a full clone, adds
`/agent-harness/` to the target's Git-resolved `info/exclude`, and does not
stage anything. A linked target worktree shares that repo-local exclusion with
the main worktree. Bootstrap refuses tracked collisions or an unrelated
checkout. Repeating it with the same upstream preserves local changes,
configuration, identity, and port. Change the port explicitly in the install's
`.env`. If the initial clone is interrupted, inspect the incomplete directory
and move it aside before retrying.

Always start from the nested checkout. Keep each foreground process in its own
terminal, or give each installation its own supervisor entry with that working
directory. Stop just that service with Ctrl-C in its terminal or SIGTERM to its
supervised process. Do not stop processes by a shared executable name.

The generated `.env` contains a fresh instance ID, dashboard Basic password
(user `admin`), and a separate Fleet read token. It is private to the install and
does not inherit application settings from the launcher's environment. The
database (including the queue and leases), SQLite checkpoints, runs, artifacts,
candidate worktrees, and Codex home default to the ignored `.swarm-install/`
directory. Keep these paths and credentials unique. There is no remote worker
configured. Do not copy an existing installation's `.env` or state to create a
new instance. Add provider credentials explicitly and use isolated provider
config and credential stores if opting into external agent tools.

Only the `project` profile is available, bound to the Git root containing this
checkout. Edit `.swarm-install/profiles/project/manifest.yaml` to set the
project's verifier and file policy, following [Adding a project](ADDING_A_PROJECT.md).
It starts disabled until reviewed. Do not change its name, target, Git mode, or
local backend. Open the dashboard at the install's loopback address.

## Read-only Fleet

In a trusted local registry file, list only the installations you want to read.
Copy each ID from its `.env`, and load its Fleet token into the named environment
variable through your local secret store or shell. Do not use dashboard passwords
as Fleet credentials or put tokens in the registry.

```json
[
  {"instance_id":"<ID for A>","url":"http://127.0.0.1:8811","token_env":"FLEET_A_TOKEN"},
  {"instance_id":"<ID for B>","url":"http://127.0.0.1:8812","token_env":"FLEET_B_TOKEN"}
]
```

Run `swarm fleet /path/to/fleet.json` for concurrent snapshots of health,
recent activity and handoffs, keyed by instance ID and linked to each live
dashboard. A stopped service, missing token, or mismatched ID appears offline.
The token only authorizes the snapshot endpoint, not dashboard writes. Fleet
does not dispatch tasks or share an instance's database or agent roster.

## Upgrade and rollback

Stop only the installation being changed. From its nested checkout, record
`git rev-parse HEAD` and back up its private `.env` and `.swarm-install/` while
stopped. Check that the checkout is clean, then run `git fetch origin`, review
the desired revision, and run `git switch --detach <reviewed-commit>`.
Reinstall the Python package and rebuild dashboard assets if used, then start
the same service and check `/api/health`. Bootstrap never upgrades a checkout.

To roll back, stop the same service, switch to the recorded revision, reinstall
and rebuild. If the upgrade changed the stored state incompatibly, restore the
matching stopped backup before starting. That restores the previous state,
including its identity, but discards changes since the backup. Avoid
`git clean -x`, which can delete ignored configuration and runtime data.

## Smoke check

Run `python -m pytest -p no:cacheprovider -q src/swarm/test_project_install.py`
with the development dependencies installed and loopback sockets permitted.
The test creates disposable Git repos, uses temporary database and run paths,
starts two services, and stops them without touching real projects.
