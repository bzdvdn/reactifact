"""`reactifact new` copies the bundled FastAPI template."""

from __future__ import annotations

import tomllib
from pathlib import Path

import reactifact
from reactifact.cli import main


def test_new_app_creates_a_runnable_project(tmp_path):
    destination = tmp_path / "demo"
    assert main(["new", "app", str(destination)]) == 0

    assert (destination / "pyproject.toml").is_file()
    assert (destination / "app" / "main.py").is_file()
    assert (destination / "app" / "agent" / "prompts.py").is_file()
    assert (destination / ".env.example").is_file()
    assert (destination / "tests" / "conftest.py").is_file()
    assert (destination / "app" / "config.py").read_text().find("budget_max_runs") != -1
    main_source = (destination / "app" / "main.py").read_text()
    assert "from reactifact.web import create_observability_router" in main_source
    assert "create_observability_router(" in main_source


def test_new_app_refuses_a_non_empty_destination(tmp_path):
    destination = tmp_path / "busy"
    destination.mkdir()
    (destination / "keep.txt").write_text("do not overwrite")

    assert main(["new", "app", str(destination)]) == 1
    assert (destination / "keep.txt").read_text() == "do not overwrite"


def test_new_agent_creates_a_minimal_project(tmp_path):
    destination = tmp_path / "demo-agent"
    assert main(["new", "agent", str(destination)]) == 0

    assert (destination / "main.py").is_file()
    assert (destination / "pyproject.toml").is_file()
    assert (destination / "README.md").is_file()
    assert not (destination / "app").exists()
    main_source = (destination / "main.py").read_text()
    assert "Flow" in main_source
    assert "flow.node(" in main_source
    assert "flow.output(" in main_source
    assert "pipeline.add(" not in main_source
    assert 'name = "demo-agent"' in (destination / "pyproject.toml").read_text()
    assert (destination / "README.md").read_text().startswith("# demo-agent\n")


def test_new_daemon_creates_a_worker_project(tmp_path):
    destination = tmp_path / "worker"
    assert main(["new", "daemon", str(destination)]) == 0

    assert (destination / "pyproject.toml").is_file()
    assert (destination / "app" / "main.py").is_file()
    assert (destination / "app" / "prompts.py").is_file()
    assert "run_once" in (destination / "app" / "config.py").read_text()
    assert "uvicorn" not in (destination / "README.md").read_text()


def test_new_daemon_uses_the_destination_name(tmp_path):
    destination = tmp_path / "worker"
    assert main(["new", "daemon", str(destination)]) == 0

    assert 'name = "worker"' in (destination / "pyproject.toml").read_text()
    assert (destination / "README.md").read_text().startswith("# worker\n")
    runner = (destination / "app" / "runner.py").read_text()
    assert "flow.node(" in runner
    assert "build_flow(" in runner
    assert "pipeline.add(" not in runner


def test_new_app_uses_the_destination_name(tmp_path):
    destination = tmp_path / "my app"
    assert main(["new", "app", str(destination)]) == 0

    assert 'name = "my-app"' in (destination / "pyproject.toml").read_text()
    assert (destination / "README.md").read_text().startswith("# my app\n")
    pipeline = (destination / "app" / "agent" / "pipeline.py").read_text()
    assert "flow.node(" in pipeline
    assert "build_flow(" in pipeline
    assert "Pipeline.add" not in pipeline


def test_new_skips_cache_and_generated_directories(tmp_path):
    destination = tmp_path / "clean"
    assert main(["new", "app", str(destination)]) == 0

    unwanted = {
        "__pycache__",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".venv",
        "data",
    }
    found = {path.name for path in destination.rglob("*")} & unwanted
    assert not found


def test_bundled_templates_pin_current_reactifact_version() -> None:
    root = Path(__file__).resolve().parents[1] / "reactifact" / "templates"
    expected = f">={reactifact.__version__}"
    for rel in (
        "agent/pyproject.toml",
        "daemon/pyproject.toml",
        "fastapi_chat/pyproject.toml",
    ):
        project = tomllib.loads((root / rel).read_text())["project"]
        pins = [dep for dep in project["dependencies"] if dep.startswith("reactifact")]
        assert pins, rel
        assert all(expected in pin for pin in pins), (rel, pins, expected)
