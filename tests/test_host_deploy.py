import pytest

from scripts import deploy_harness as deploy

BASE, REVISION, RUN_ID = "a" * 40, "b" * 40, "f" * 12


class FakeHost:
    def __init__(self, layout):
        self.layout = layout
        self.raw = deploy.encode({
            "version": 1, "project": deploy.PROJECT, "run_id": RUN_ID, "revision": REVISION,
            "base_ref": BASE, "eligible": True, "state": "awaiting_host_approval",
            "accepted_checks": ["tests/test_accepted.py::test_real"],
        })
        self.previous = layout.releases / BASE[:12]
        self.current = str(self.previous)
        self.revision = BASE
        self.pid = 14
        self.lease = None
        self.busy = self.stale = self.fail_ready = False
        self.events = []

    def verify_commit(self, evidence):
        assert (evidence["base_ref"], evidence["revision"]) == (BASE, REVISION)

    def as_account(self, argv, **kwargs):
        assert argv[-2:] == ["rev-parse", "HEAD"]
        return BASE

    def stage(self, path, revision, *, reuse):
        self.events.append(("stage", reuse))
        assert path.parent == self.layout.releases and revision == REVISION

    def service(self):
        return self.pid, self.current

    def restart(self):
        self.pid += 1
        lines = self.layout.dropin.read_text().splitlines()
        self.current = next(line.split("=", 1)[1] for line in lines if line.startswith("WorkingDirectory="))
        self.revision = BASE if self.current == str(self.previous) else REVISION
        self.events.append(("restart", self.revision))

    def ready(self, directory, revision, previous_pid):
        assert self.service() == (previous_pid + 1, directory)
        self.events.append(("ready", revision))
        if self.fail_ready and revision == REVISION:
            raise deploy.DeployError("readiness failed")

    def api(self, path, payload=None, *, public=False):
        if path.endswith("/request"):
            return self.raw
        if path == "/api/health":
            return deploy.encode({"ok": True, "release_ref": "c" * 40 if self.stale else self.revision})
        if path == deploy.MAINTENANCE:
            if payload and payload["action"] == "acquire":
                if self.busy:
                    raise deploy.Busy("still running")
                self.lease = payload["lease"]
                self.events.append(("acquire", self.lease))
            if payload and payload["action"] == "release":
                assert self.lease == payload["lease"]
                self.lease = None
                self.events.append(("release", None))
            return deploy.encode({
                "lease": self.lease, "active_runs": [], "active_campaigns": [],
                "active_work_orders": [], "active_reviews": [],
            })
        if path.endswith("/followup"):
            assert not self.lease and payload["revision"] == self.revision
            self.events.append(("followup", self.revision))
            return deploy.encode({"status": "started"})
        raise AssertionError(path)


@pytest.fixture
def host(tmp_path, monkeypatch):
    # /tmp has a writable ancestor by design. Exercise the real file open,
    # ownership, hashing and atomic writes while simulating trusted directories.
    monkeypatch.setattr(deploy, "safe_dir", lambda _: None)
    if deploy.os.geteuid() != 0:
        monkeypatch.setattr(deploy, "secure_read", lambda p, *, private=True: p.read_bytes())
    etc = tmp_path / "etc"
    statuses = tmp_path / "status"
    layout = deploy.Layout(etc, statuses, etc / "service.conf", etc / "activation.lock", tmp_path / "user")
    for path in (layout.requests, layout.approvals, layout.status):
        path.mkdir(parents=True)
    h = FakeHost(layout)
    layout.active_env.write_text(f"# old exact environment\nHOST_RELEASE_REF={BASE}\nAUTO_APPROVE=false\n")
    layout.dropin.write_bytes(deploy.dropin(layout, h.previous) + b"# previous exact drop-in\n")
    return h


def test_request_must_be_pinned_by_host(host):
    with pytest.raises(FileNotFoundError):
        deploy.activate(host, RUN_ID, REVISION)
    deploy.approve(host, RUN_ID, REVISION)
    evidence_path = host.layout.requests / f"{RUN_ID}.json"
    evidence_path.write_bytes(evidence_path.read_bytes() + b" ")
    with pytest.raises(deploy.DeployError, match="does not bind"):
        deploy.activate(host, RUN_ID, REVISION)
    assert not host.events


@pytest.mark.parametrize("wrong", ["b" * 12, "b" * 39, "b" * 39 + "\n", "main", "../refs/heads/main"])
def test_revision_must_be_full_lowercase_sha(wrong):
    with pytest.raises(deploy.DeployError):
        deploy.exact_ids(RUN_ID, wrong)


def test_busy_retry_keeps_staged_release_then_releases_before_followup(host):
    deploy.approve(host, RUN_ID, REVISION)
    host.busy = True
    with pytest.raises(deploy.Busy):
        deploy.activate(host, RUN_ID, REVISION)
    assert deploy.get_status(host.layout, RUN_ID)["state"] == "staged"
    assert host.events == [("stage", False)]
    host.busy = False
    deploy.tick(host)
    assert [x[0] for x in host.events] == ["stage", "stage", "acquire", "restart", "ready", "release", "followup"]
    assert host.events[1] == ("stage", True)
    status = deploy.get_status(host.layout, RUN_ID)
    assert status["state"] == "active" and status["followup_notified"] is True
    assert not host.layout.journal.exists()


def test_stale_sibling_is_rejected_before_staging(host):
    deploy.approve(host, RUN_ID, REVISION)
    host.stale = True
    with pytest.raises(deploy.DeployError, match="no longer extends"):
        deploy.activate(host, RUN_ID, REVISION)
    assert not host.events


def test_failed_readiness_restores_exact_previous_config(host):
    deploy.approve(host, RUN_ID, REVISION)
    host.layout.active_env.chmod(0o600)
    old_env = host.layout.active_env.read_bytes()
    old_dropin = host.layout.dropin.read_bytes()
    host.fail_ready = True
    with pytest.raises(deploy.DeployError, match="readiness failed"):
        deploy.activate(host, RUN_ID, REVISION)
    assert host.layout.active_env.read_bytes() == old_env
    assert host.layout.dropin.read_bytes() == old_dropin
    assert host.layout.active_env.stat().st_mode & 0o777 == 0o600
    assert host.revision == BASE and host.lease is None
    assert deploy.get_status(host.layout, RUN_ID)["state"] == "rolled_back"
    assert ("followup", REVISION) not in host.events


def test_interrupted_activation_restores_from_durable_journal(host, monkeypatch):
    deploy.approve(host, RUN_ID, REVISION)
    old_env = host.layout.active_env.read_bytes()
    old_dropin = host.layout.dropin.read_bytes()

    def dead_process(*args, **kwargs):
        raise SystemExit("simulated interruption before inline rollback")

    stashed = deploy.restore
    monkeypatch.setattr(deploy, "restore", dead_process)
    host.fail_ready = True
    with pytest.raises(SystemExit):
        deploy.activate(host, RUN_ID, REVISION)
    assert host.layout.journal.exists() and host.revision == REVISION
    monkeypatch.setattr(deploy, "restore", stashed)
    host.fail_ready = False
    deploy.recover(host)
    assert host.layout.active_env.read_bytes() == old_env and host.layout.dropin.read_bytes() == old_dropin
    assert not host.layout.journal.exists() and host.revision == BASE and host.lease is None


def test_host_process_spawns_stage_only_with_service_identity(host, monkeypatch):
    actual = deploy.Host.__new__(deploy.Host)
    actual.layout = host.layout
    calls = []
    monkeypatch.setattr(deploy, "command", lambda argv, **kw: calls.append((argv, kw)) or "")
    actual.stage(host.layout.releases / "test", REVISION, reuse=False)
    args, settings = calls.pop()
    assert args[:4] == ["/usr/sbin/runuser", "-u", "ethenj", "--"]
    assert args[4:6] == ["/usr/bin/env", "-i"]
    assert all("HOST_DEPLOYMENT_TOKEN" not in val for val in args)
    assert settings["timeout"] == 600


def test_privileged_reads_refuse_symlinks_and_writes_preserve_new_file_inode(host):
    if deploy.os.geteuid() != 0:
        pytest.skip("Runs the real root ownership check")
    path = host.layout.etc / "pointer"
    path.symlink_to(host.layout.active_env)
    with pytest.raises(OSError):
        deploy.secure_read(path)
    deploy.atomic(path, b"immutable receipt\n")
    assert host.layout.active_env.read_bytes() != b"immutable receipt\n"
    assert not path.is_symlink()
    assert deploy.secure_read(path) == b"immutable receipt\n"
