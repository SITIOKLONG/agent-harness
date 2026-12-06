import pytest

from swarm.tools import guard


def test_protected_change_is_blocked(tmp_path):
    (tmp_path / "keep.txt").write_text("a")
    (tmp_path / "edit.txt").write_text("a")
    before = guard.snapshot(tmp_path)

    (tmp_path / "keep.txt").write_text("b")
    (tmp_path / "edit.txt").write_text("b")
    after = guard.snapshot(tmp_path)

    with pytest.raises(guard.GuardError):
        guard.check(
            before,
            after,
            allow=["edit.txt"],
            deny=[],
            protected=["keep.txt"],
        )


def test_outside_allow_list_is_blocked(tmp_path):
    (tmp_path / "allowed.txt").write_text("a")
    (tmp_path / "other.txt").write_text("a")
    before = guard.snapshot(tmp_path)
    (tmp_path / "other.txt").write_text("b")
    after = guard.snapshot(tmp_path)

    with pytest.raises(guard.GuardError):
        guard.check(before, after, allow=["allowed.txt"], deny=[], protected=[])


def test_allowed_change_passes(tmp_path):
    (tmp_path / "allowed.txt").write_text("a")
    before = guard.snapshot(tmp_path)
    (tmp_path / "allowed.txt").write_text("b")
    after = guard.snapshot(tmp_path)

    assert guard.check(before, after, allow=["allowed.txt"], deny=[], protected=[]) == []


def test_glob_patterns():
    assert guard.matches("notes/a.md", "notes/**")
    assert guard.matches("scripts/fit_multi.py", "scripts/fit_multi.py")
    assert not guard.matches("scripts/eval6.py", "scripts/fit*.py")
