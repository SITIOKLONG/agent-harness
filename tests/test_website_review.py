import json
import subprocess

from scripts import publish_dashboard_review as audit


def receipt(**changes):
    return json.dumps({
        "project": audit.PROJECT,
        "state": "checked",
        "revision": "b" * 40,
        "checks": [{"key": key, "passed": True, "description": "unsafe untrusted content"} for key in audit.CHECKS],
        **changes,
    }).encode()


def test_host_receipt_is_project_and_revision_scoped_with_only_fixed_text():
    expected = audit.validated(receipt())
    assert expected["revision"] == "b" * 40 and expected["state"] == "checked"
    assert {item["description"] for item in expected["checks"]} == set(audit.CHECKS.values())
    assert audit.validated(receipt(project="another-project")) == audit.unavailable("invalid_receipt")
    assert audit.validated(receipt(revision="b" * 12)) == audit.unavailable("invalid_receipt")
    assert audit.validated(receipt(state="unavailable", error="raw-provider-message")) == audit.unavailable("invalid_receipt")
    assert audit.validated(receipt(state="unavailable", error="timeout")) == audit.unavailable("timeout")


def test_missing_duplicate_or_malformed_observations_cannot_be_reported_as_success():
    keys = list(audit.CHECKS)
    checks = [{"key": key, "passed": True} for key in keys]
    assert audit.validated(receipt(checks=checks[:-1])) == audit.unavailable("invalid_receipt")
    assert audit.validated(receipt(checks=checks[:-1] + checks[:1])) == audit.unavailable("invalid_receipt")
    checks[-1]["passed"] = 1
    assert audit.validated(receipt(checks=checks)) == audit.unavailable("invalid_receipt")
    checks[-1]["passed"] = False
    assert audit.validated(receipt(checks=checks))["checks"][-1]["passed"] is False


def test_browser_worker_receives_only_expected_credentials_and_watchdog_discloses_timeout(monkeypatch):
    monkeypatch.setenv("DASHBOARD_USER", "fixture-review-user")
    monkeypatch.setenv("DASHBOARD_PASSWORD", "fixture-browser-secret")
    monkeypatch.setenv("OPENAI_API_KEY", "not-for-browser")
    signals = []

    class BrowserProc:
        pid = 3891
        attempt = 0

        def communicate(self, *, timeout):
            self.attempt += 1
            if self.attempt == 1:
                raise subprocess.TimeoutExpired("browser", timeout)
            return b"", None

    def popen(argv, **options):
        assert argv[:4] == ["/usr/sbin/runuser", "-u", audit.ACCOUNT, "--"]
        assert "fixture-browser-secret" not in " ".join(argv)
        assert options["env"]["DASHBOARD_PASSWORD"] == "fixture-browser-secret"
        assert "OPENAI_API_KEY" not in options["env"]
        assert options["stderr"] == subprocess.DEVNULL
        assert options["start_new_session"] is True
        return BrowserProc()

    monkeypatch.setattr(audit.subprocess, "Popen", popen)
    monkeypatch.setattr(audit.os, "killpg", lambda *args: signals.append(args))
    assert audit.collect() == audit.unavailable("timeout")
    assert signals == [(3891, audit.signal.SIGKILL)]
