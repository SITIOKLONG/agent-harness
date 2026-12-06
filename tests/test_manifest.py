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
