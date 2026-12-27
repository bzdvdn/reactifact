"""The distribution version is the single source of truth."""

from __future__ import annotations

import re
import tomllib
from importlib.metadata import version
from pathlib import Path

import reactifact

ROOT = Path(__file__).resolve().parents[1]


def test_version_matches_installed_distribution():
    assert reactifact.__version__ == version("reactifact")


def test_version_matches_pyproject_and_latest_changelog_entry() -> None:
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert reactifact.__version__ == pyproject["project"]["version"]

    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    released = re.findall(r"^## \[([^\]]+)\]", changelog, flags=re.MULTILINE)
    assert released, "CHANGELOG.md has no release headings"
    assert released[0] == "Unreleased"
    assert released[1] == reactifact.__version__
