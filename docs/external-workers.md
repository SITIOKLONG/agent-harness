# External cooperative workers

External workers are off by default. Enable them only in an independent
[project installation](INDEPENDENT_INSTALLS.md). Each installation has its own
API, project repository, run storage, database, and worker tokens. There is no
central worker dispatcher. Competitive runs and ordinary cooperative runs
continue to use the built-in builders.

For a local two-worker enrollment, use a loopback installation, enable its
profile, and set `builder_mode: cooperative` and `external_workers: true` in its
`.swarm-install/profiles/project/manifest.yaml`. This selects external workers
instead of built-in builders for that profile's cooperative items. Keep the
profile Git-backed with local verification. Generate two different secrets
with `python -c 'import secrets; print(secrets.token_urlsafe(32))'` and put them
in that installation's private `.env` as a JSON object:

```dotenv
EXTERNAL_WORKER_TOKENS={"alice":"<alice-generated-secret>","bob":"<bob-generated-secret>"}
```

Give each worker only its own token and the local API address. Use different
tokens for every installation. Restart the local API after changing enrollment.
Removing a token and restarting revokes it. Worker tokens do not grant
dashboard, fleet, or publishing access.

Start a run through the usual dashboard and give Alice and Bob its run ID and
their assigned work item IDs. The example assumes a plan with `first` scoped
to `notes.txt` and `second` depending on `first`. Alice can use:

```sh
items="http://127.0.0.1:8000/api/external-workers/project/runs/$RUN_ID/items"
curl -fsS -X POST -H "Authorization: Bearer $ALICE_TOKEN" "$items/first/claim"
# Set GEN to the generation from the response. Renew before expires_at.
curl -fsS -X POST -H "Authorization: Bearer $ALICE_TOKEN" "$items/first/claims/$GEN/renew"
curl -fsS -X POST -H "Authorization: Bearer $ALICE_TOKEN" \
  -H 'Content-Type: application/json' --data '{"files":{"notes.txt":"Updated notes\n"}}' \
  "$items/first/claims/$GEN/submit"
```

The claim is a work order with the instance, project, run, item, owner, lease
generation and expiration, summary, exact write scope, acceptance guidance,
base commit, prerequisite commits, and the Git input snapshot at that base.
The snapshot includes only the exact paths in the item and its direct
prerequisites. It maps paths to UTF-8 text, or `null` for absent files. Workers
can use it in their own scratch space without a checkout, filesystem access on
the server, or Git credentials. The adapter accepts only UTF-8 whole-file
replacements and deletions (`null`) for exact scoped paths, subject to the
project's normal write restrictions. Snapshots and replacements each have a
512 KiB content limit. The API accepts no command, URL, branch, or commit
to fetch or execute.

A submit returning HTTP 202 records a candidate, not an acceptance. The local
scheduler makes a commit on an isolated swarm branch and runs the existing
independent verifier. Bob can claim `second` with his own token once `first`
integrates. Until then the claim returns 409. If Alice instead lets her lease
expire before submitting, Bob can claim `first` and gets a new generation.
Alice's prior renewal and submission requests then return 409 even if she
knows Bob's generation. Repeated submits also return 409. The normal run gates
and publication approval remain in place.

Run the local smoke from the harness root in its Python environment:

```sh
smoke_dir=$(mktemp -d /tmp/swarm-workers.XXXXXX)
DATABASE_URL="sqlite+aiosqlite:///$smoke_dir/swarm.db" RUNS_DIR="$smoke_dir/runs" \
  PYTHONDONTWRITEBYTECODE=1 python -m pytest -p no:cacheprovider \
  --basetemp="$smoke_dir/pytest" docs/test_external_workers.py
```
