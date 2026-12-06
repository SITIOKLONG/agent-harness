from swarm.profiles import list_manifests, load_manifest


def test_mock_manifest_loads():
    m = load_manifest("mock")
    assert m.name == "mock"
    assert m.enabled is True
    assert m.worktree == "copy"
    assert set(m.verify) == {"smoke", "medium", "full"}
    assert m.tier_timeout("smoke") == 60


def test_mud_is_disabled():
    m = load_manifest("mud")
    assert m.name == "mud"
    assert m.enabled is False
    assert m.backend == "worker"
    assert "scripts/mud_data.py" in m.protected


def test_profiles_listed():
    names = {m.name for m in list_manifests()}
    assert {"mock", "mud"} <= names


def test_self_changes_cannot_rewrite_acceptance_or_approval():
    import pytest
    from swarm.tools import guard

    profile = load_manifest("agent-harness")
    paths = ("src/swarm/rsi_acceptance.py", "src/swarm/graph.py", "src/swarm/config.py", "src/swarm/selection_checks.py",
             "src/swarm/roles/publisher.py", "src/swarm/tools/verify.py", "docs/test_release_fleet.py")
    paths += ("src/swarm/deployment_control.py", "src/swarm/api/host_deployments.py",
              "src/swarm/release_followup.py", "src/swarm/deployment_requests.py",
              "src/swarm/api/project_deployments.py", "scripts/deploy_harness.py")
    paths += ("src/swarm/research_round.py", "src/swarm/project_research.py", "docs/examples/paired-round/cpu_adapter.py")
    for path in paths:
        with pytest.raises(guard.GuardError):
            guard.check({}, {path: "change"}, allow=profile.allow, deny=profile.deny, protected=profile.protected)
    changes = {"src/swarm/evolution.py": "candidate", "src/swarm/test_acceptance_trial.py": "proof"}
    assert guard.check({}, changes, allow=profile.allow, deny=profile.deny, protected=profile.protected) == []


def test_delegated_profile_retains_history_but_disables_new_dispatch(monkeypatch):
    from swarm.config import settings

    monkeypatch.setattr(settings, "delegated_projects", " mock ")
    assert not load_manifest("mock").enabled
    assert load_manifest("agent-harness").enabled
    assert "mock" in {profile.name for profile in list_manifests()}
