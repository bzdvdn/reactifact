"""The bundled agent skills: frontmatter, runnable snippets and the CLI.

Every fenced ```python block in a SKILL.md is executed unless it begins with a
``# not-run`` comment, so the examples shipped to coding agents cannot silently
drift from the API.
"""

from __future__ import annotations

import ast
import importlib
import re
from pathlib import Path

import pytest
import reactifact
from reactifact.cli import main

SKILLS_DIR = Path(reactifact.__file__).resolve().parent / "skills"
SKILL_FILES = sorted(SKILLS_DIR.glob("*/SKILL.md"))
_MD_FILES = sorted(SKILLS_DIR.rglob("*.md"))
_PY_BLOCK = re.compile(r"```python\n(.*?)```", re.S)
_IMPORT = re.compile(
    r"^[ \t]*from (reactifact(?:\.[A-Za-z_]\w*)*) import (\([^)]*\)|[^\n]+)",
    re.M,
)
_IMPORT_MODULE = re.compile(
    r"^[ \t]*import (reactifact(?:\.[A-Za-z_]\w*)*)",
    re.M,
)
_REFERENCE = re.compile(r"`((?:[A-Za-z0-9_-]+/)?references/[A-Za-z0-9_.-]+\.md)`")
_DOCS_LINK = re.compile(r"docs/en/([A-Za-z0-9_./-]+\.md)")


def _frontmatter(text: str) -> dict[str, str]:
    assert text.startswith("---\n"), "SKILL.md must open with YAML frontmatter"
    end = text.index("\n---", 3)
    data: dict[str, str] = {}
    for line in text[4:end].splitlines():
        key, sep, value = line.partition(":")
        if sep:
            data[key.strip()] = value.strip()
    return data


def _blocks(text: str) -> list[str]:
    return [block for block in _PY_BLOCK.findall(text) if "# not-run" not in block]


def test_skills_are_present() -> None:
    names = {path.parent.name for path in SKILL_FILES}
    assert {
        "reactifact",
        "reactifact-agents",
        "reactifact-llm",
        "reactifact-rag",
        "reactifact-knowledge",
        "reactifact-testing",
        "reactifact-eval",
        "reactifact-observability",
        "reactifact-from-langchain",
    } <= names


def test_skill_python_blocks_parse() -> None:
    """All fenced Python snippets in skills and references are syntax-valid."""
    problems: list[str] = []
    for path in _MD_FILES:
        text = path.read_text(encoding="utf-8")
        for index, block in enumerate(_PY_BLOCK.findall(text), 1):
            try:
                ast.parse(block)
            except SyntaxError as exc:
                problems.append(f"{path.relative_to(SKILLS_DIR)}: block {index}: {exc}")
    assert not problems, "\n".join(problems)


@pytest.mark.parametrize("path", SKILL_FILES, ids=lambda p: p.parent.name)
def test_skill_frontmatter(path: Path) -> None:
    meta = _frontmatter(path.read_text(encoding="utf-8"))
    assert meta.get("name") == path.parent.name
    assert len(meta.get("description", "")) > 40


@pytest.mark.parametrize("path", SKILL_FILES, ids=lambda p: p.parent.name)
def test_skill_python_blocks_run(path: Path) -> None:
    blocks = _blocks(path.read_text(encoding="utf-8"))
    assert blocks, f"{path} has no runnable python block"
    for index, block in enumerate(blocks):
        namespace: dict[str, object] = {}
        try:
            exec(compile(block, f"{path}#block{index}", "exec"), namespace)
        except Exception as exc:  # noqa: BLE001 — surface which snippet failed
            pytest.fail(f"{path.name} block {index} raised {type(exc).__name__}: {exc}")


def test_skill_imports_resolve_and_are_public() -> None:
    """Every import in a skill or reference points at a real public name."""
    problems: list[str] = []
    for path in _MD_FILES:
        text = path.read_text(encoding="utf-8")
        for module_name, raw_names in _IMPORT.findall(text):
            raw_names = raw_names.strip()
            if raw_names.startswith("("):
                raw_names = raw_names[1:-1]
            names = [
                name.strip().split(" as ")[0].strip()
                for name in raw_names.split(",")
                if name.strip()
            ]
            try:
                module = importlib.import_module(module_name)
            except Exception as exc:  # noqa: BLE001 — report the offending file
                problems.append(f"{path}: cannot import {module_name}: {exc}")
                continue
            for name in names:
                if name == "*":
                    continue
                if not hasattr(module, name):
                    problems.append(f"{path}: {module_name}.{name} does not exist")
                elif module_name == "reactifact" and name not in reactifact.__all__:
                    problems.append(
                        f"{path}: {module_name}.{name} is not top-level public"
                    )
                elif hasattr(module, "__all__") and name not in module.__all__:
                    problems.append(f"{path}: {module_name}.{name} is not public")
        for module_name in _IMPORT_MODULE.findall(text):
            try:
                importlib.import_module(module_name)
            except Exception as exc:  # noqa: BLE001 — report the offending file
                problems.append(f"{path}: cannot import {module_name}: {exc}")
    assert not problems, "\n".join(problems)


def test_skill_reference_paths_exist() -> None:
    """A ``references/x.md`` link resolves from its skill or the bundle root."""
    missing: list[str] = []
    for path in _MD_FILES:
        text = path.read_text(encoding="utf-8")
        for target in _REFERENCE.findall(text):
            candidates = (path.parent / target, SKILLS_DIR / target)
            if not any(candidate.is_file() for candidate in candidates):
                missing.append(f"{path.relative_to(SKILLS_DIR)}: {target}")
    assert not missing, "\n".join(missing)


def test_skill_docs_links_exist() -> None:
    """Docs links in a skill point at a page that exists in this checkout."""
    docs = Path(__file__).resolve().parents[1] / "docs" / "en"
    missing: list[str] = []
    for path in _MD_FILES:
        for target in _DOCS_LINK.findall(path.read_text(encoding="utf-8")):
            if not (docs / target).is_file():
                missing.append(f"{path.relative_to(SKILLS_DIR)}: docs/en/{target}")
    assert not missing, "\n".join(missing)


def test_skills_cli_list(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["skills", "list"]) == 0
    out = capsys.readouterr().out
    assert "reactifact-agents" in out
    assert "install" in out


def test_skills_cli_show(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["skills", "show", "reactifact"]) == 0
    assert "---" in capsys.readouterr().out
    assert main(["skills", "show", "missing"]) == 1


def test_skills_cli_install(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    assert main(["skills", "install"]) == 0
    installed = tmp_path / ".agents" / "skills"
    assert (installed / "reactifact" / "SKILL.md").is_file()
    # references travel with their skill
    assert (installed / "reactifact-agents" / "references" / "consume.md").is_file()
    # a second run is a no-op without --force, then overwrites with it
    assert main(["skills", "install"]) == 0
    assert main(["skills", "install", "--force"]) == 0
    assert main(["skills", "install", "not-a-skill"]) == 1


def test_skills_cli_install_claude_and_single(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    assert main(["skills", "install", "--target", "claude", "reactifact-eval"]) == 0
    assert (tmp_path / ".claude" / "skills" / "reactifact-eval" / "SKILL.md").is_file()
    assert not (tmp_path / ".claude" / "skills" / "reactifact").exists()

    assert main(["skills", "install", "--target", "both"]) == 0
    assert (tmp_path / ".agents" / "skills" / "reactifact" / "SKILL.md").is_file()
    assert (tmp_path / ".claude" / "skills" / "reactifact" / "SKILL.md").is_file()


def test_skills_cli_install_opencode_and_auto(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    assert main(["skills", "install", "--target", "opencode", "reactifact"]) == 0
    assert (tmp_path / ".opencode" / "skills" / "reactifact" / "SKILL.md").is_file()
    assert not (tmp_path / ".agents" / "skills" / "reactifact").exists()

    assert main(["skills", "install", "--target", "auto", "reactifact-eval"]) == 0
    assert (
        tmp_path / ".opencode" / "skills" / "reactifact-eval" / "SKILL.md"
    ).is_file()
    assert not (tmp_path / ".agents" / "skills" / "reactifact-eval").exists()


def test_skills_cli_auto_falls_back_to_agents(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    assert main(["skills", "install", "--target", "auto", "reactifact"]) == 0
    assert (tmp_path / ".agents" / "skills" / "reactifact" / "SKILL.md").is_file()


def test_bundled_skills_do_not_teach_removed_api() -> None:
    from reactifact.cli.skills import _skill_dirs

    removed = (
        "Effects.ask",
        "effects.ask",
        "Effects.resume",
        "effects.resume",
        "Effects.act",
        "effects.act",
        "create_agent",
        "validate_agents",
        "consume(",
        "Step[",
        "Latest[",
        "pipeline.bind",
        "data_only",
    )
    # Historical migration pages name the removed form on purpose.
    historical = {
        "migration-0.30.md",
        "migration-0.31.md",
        "migration-0.32.md",
        "migration-0.33.md",
    }
    for skill in _skill_dirs():
        for path in skill.rglob("*.md"):
            if path.name in historical:
                continue
            text = path.read_text(encoding="utf-8")
            for token in removed:
                assert token not in text, f"{path} still teaches {token!r}"
