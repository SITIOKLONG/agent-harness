# Host-controlled harness release activation

Install an audited copy of `deploy_harness.py` as a root-owned executable at
`/usr/local/sbin/harness-release`. Do this from a reviewed controller revision,
not a candidate workspace. The launcher rejects a service-user-controlled
executable and does not run a candidate command as root.

This launcher upgrades an already bootstrapped `swarm-api.service`. It expects
the host deployment API, a healthy current `HOST_RELEASE_REF`, a matching
managed worktree, and the audited active release EnvironmentFile and drop-in.
Do not use this launcher to bootstrap an older app that lacks those controls.

Provision these host paths separately and keep their parents root-owned and
nonwritable by the service account.

- `/etc/agent-harness/host.json` (0600) with `{"bind_ip":"10.37.138.81","port":8000}`
  or the actual local IPv4 bind and port.
- `/etc/agent-harness/host-token` (0600) with a strong random URL-safe token.
  Set its SHA-256 as `HOST_DEPLOYMENT_TOKEN_SHA256` in the trusted API
  environment. Do not pass the raw value to candidate processes.
- `/etc/agent-harness/requests/<run_id>.json` and
  `/etc/agent-harness/approvals/<run_id>.json` are created by the launcher
  in preprovisioned 0700 directories. Both files are 0600.
- `/var/lib/agent-harness/deployments` (0755) contains atomic root-owned status
  receipts. They are readable by the dashboard and not writable by it.
- `/etc/agent-harness/active-release.env` and
  `/etc/systemd/system/swarm-api.service.d/zz-active-release.conf` are
  host-managed configuration for activation. Existing installation runtime
  provides the `ethenj` account, its Git mirror, Node/npm and uv.

Review the independently accepted request and its exact full Git revision,
then deliberately record operator approval. Approval on the website alone
never creates a host approval.

```sh
sudo /usr/local/sbin/harness-release approve --run-id <12-hex-run-id> --revision <40-hex-commit>
sudo /usr/local/sbin/harness-release activate --run-id <12-hex-run-id> --revision <40-hex-commit>
```

Alternatively install the included host service and timer under
`/etc/systemd/system` and enable `deploy-harness.timer` so it can consume
explicitly approved requests. Each tick may act on only one approval.
Pending requests without local approval are never deployed. A stale sibling
whose base is not the currently running revision is rejected.

The launcher stages a detached Git worktree, an independent venv, and the
web build as the service user. It then checks for an exclusive idle lease,
backs up exact old active files in the private host journal, reloads systemd,
and checks the new process, worktree and release hash before emitting an
active receipt. A busy instance is left untouched. A failed restart or
readiness check restores the previous files and checks the old release
readiness. The persisted journal enables safe recovery after a process
crash when the host can still verify idle maintenance. An unreachable API
is recoverable during the original lease if systemd confirms the service
is stopped. If idle cannot be proven, the private journal is retained for
the operator. A follow-up is
notified only after readiness and lease release. The notification is
idempotent, and failed notifications can be retried on a later tick.
