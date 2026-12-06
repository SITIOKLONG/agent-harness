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

## Fleet homepage

Set `FLEET_REGISTRY` to the absolute registry path on the server that hosts
the Fleet homepage, and restart that server. Configure the named token
variables in its process environment as for `swarm fleet`. For a nested
installation, put the registry path in that installation's private `.env`
since its application settings are isolated from the launcher environment.
Use the usual dashboard login. Only the server reads the registry and sends
Fleet bearer tokens. The browser reads a same-origin, read-only summary and
links out to each installation's dashboard and run pages.

The canvas refreshes every five seconds. It shows up to three distinct current
routes per installation and counts from each bounded snapshot, not lifetime
totals. Clicking an arrow reveals the recorded messages for that route.
History adds routes from inactive runs within the retained snapshot and starts
off on every fresh visit. Older installations still report connectivity and
retained handoffs, but need the updated snapshot API to report work orders and
live owners.

### Reproduce the browser check

1. Start two disposable installations, following **Bootstrap and start** above
   with distinct loopback ports and independent temporary database and run
   directories outside the candidate worktree. Use this revision for both
   services. Build and serve the dashboard on a third, local monitor (or
   configure the registry on the first installation). Add both entries to the
   registry. Leave one project idle. In the other, use an active run with real
   handoffs or seed deterministic records as shown below.
2. Open the monitor's homepage. In the browser console check that
   `document.querySelectorAll('[aria-label="Fleet topology canvas"]').length`
   is `1` and that
   `[...document.querySelectorAll('[data-instance]')].map(x => x.dataset.instance)`
   gives the two registry IDs. The busy installation shows the work order
   and a Builders → Red team arrow, while the idle one has the same desk
   layout and no current arrows. In the Network panel verify that
   `/api/fleet/registry` returns two entries and no registry tokens.
3. Confirm the latest busy handoff shows a short preview, while
   `[aria-label="Selected handoff messages"]` is absent. Click the busy arrow
   and check its count and full text against the matching instance's
   `handoffs` array in the registry response. The run link must use that
   installation's origin even if both run IDs are identical. The idle
   instance's completed handoff should appear only after clicking **History**.
   Turn History off again and verify that the historical arrow and any open
   historical detail disappear.
4. Set the browser viewport to 390 px. Check that the role lanes can be
   scrolled inside the canvas, that arrows still align with their lanes,
   and that History and the detail section remain usable.
5. Stop only the idle service. Within two polls its band should read
   **Offline · retrying**, with stable desks and no stale arrow, and the busy
   band should keep updating. Restart the idle service on the same port and
   confirm it becomes online again without a page reload. Follow an instance
   link to that dashboard and then open its project page. Its **Swarm
   topology** remains there, not on the Fleet homepage.

For deterministic records, run the following from inside each **disposable**
nested checkout with its service already started. Pass `busy` in the first
checkout and `idle` in the other. These are persisted via the real run and
handoff APIs in Python. They do not launch agents or modify operational data.

```sh
.venv/bin/python - busy <<'PY'
import asyncio
import sys

from swarm.desk import Desk
from swarm.messages import handoff
from swarm.store import create_run, update_run

async def seed(mode):
    run = await create_run("project", f"{mode} browser smoke", run_id="fleet-browser")
    if mode == "busy":
        desk = Desk(run.id)
        await desk.initialize("smoke-base", {"work": {"id": "work", "summary": "Smoke work order", "depends_on": []}})
        await desk.claim("work", "demo-builder")
        await update_run(run.id, status="running")
        await handoff(run.id, "build#1", "red_team#1", "review", "First busy handoff")
        await handoff(run.id, "build#1", "red_team#1", "review", "Latest busy handoff " + "detail " * 30)
    else:
        await handoff(run.id, "red_team#1", "verify:full", "review", "Idle historical handoff")
        await update_run(run.id, status="merged")

asyncio.run(seed(sys.argv[1]))
PY
```
