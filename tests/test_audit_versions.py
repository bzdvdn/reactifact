"""Receipt code-version defaults: env wins, then git, then package version."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
import reactifact
from reactifact import audit


def test_env_code_version_and_dirty_win_over_git(monkeypatch) -> None:
    monkeypatch.setenv("REACTIFACT_CODE_VERSION", "ci:deadbeef")
    monkeypatch.setenv("REACTIFACT_CODE_VERSION_DIRTY", "false")
    monkeypatch.setattr(audit, "_git_code_state", lambda: ("v9.9.9", True))

    assert audit._default_code_version() == "ci:deadbeef"
    assert audit._default_code_version_dirty() is False


def test_git_describe_is_the_checkout_default(monkeypatch) -> None:
    monkeypatch.delenv("REACTIFACT_CODE_VERSION", raising=False)
    monkeypatch.delenv("REACTIFACT_CODE_VERSION_DIRTY", raising=False)
    monkeypatch.setattr(audit, "_git_code_state", lambda: ("v1.2.3", True))

    assert audit._default_code_version() == "v1.2.3"
    assert audit._default_code_version_dirty() is True


def test_git_absent_falls_back_to_package_version_and_unknown_dirty(
    monkeypatch,
) -> None:
    monkeypatch.delenv("REACTIFACT_CODE_VERSION", raising=False)
    monkeypatch.delenv("REACTIFACT_CODE_VERSION_DIRTY", raising=False)
    monkeypatch.setattr(audit, "_git_code_state", lambda: None)

    assert audit._default_code_version() == reactifact.__version__
    assert audit._default_code_version_dirty() is None


def test_inspect_git_tree_outside_a_repository_is_none(tmp_path: Path) -> None:
    assert audit._inspect_git_tree(tmp_path) is None


def test_inspect_git_tree_reports_describe_and_dirty(tmp_path: Path) -> None:
    if shutil.which("git") is None:
        pytest.skip("git is not installed")

    def git(*args: str) -> None:
        subprocess.run(
            ["git", *args],
            cwd=tmp_path,
            check=True,
            capture_output=True,
            text=True,
        )

    git("init")
    git("config", "user.email", "test@example.com")
    git("config", "user.name", "Test")
    tracked = tmp_path / "file.txt"
    tracked.write_text("one", encoding="utf-8")
    git("add", "file.txt")
    git("commit", "-m", "init")

    clean = audit._inspect_git_tree(tmp_path)
    assert clean is not None
    describe, dirty = clean
    assert describe
    assert dirty is False

    tracked.write_text("two", encoding="utf-8")
    dirty_state = audit._inspect_git_tree(tmp_path)
    assert dirty_state is not None
    assert dirty_state[1] is True
    assert dirty_state[0] == describe
