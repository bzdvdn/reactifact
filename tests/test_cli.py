"""`reactifact/cli/*` — end-to-end smoke coverage for every subcommand.

Extracted from a single 334-line `__main__.py` into one module per subcommand
(§0.4.0 changelog); this module was the one part of the release shipped with
no test at all. Covers: parser wiring, `graph` against a real example module,
`context`/`replay`/`branch` happy paths over a real `SessionStore`, `trace`
against a real `TraceStore`, and the "store not found" error paths every
subcommand shares via `common.open_store`.
"""

from __future__ import annotations

import asyncio
import json

import pytest
from pydantic import BaseModel
from reactifact import Context
from reactifact.checkpoints import FileKVBackend, SQLiteKVBackend
from reactifact.cli import build_parser, main
from reactifact.cli.common import load_agents, open_store
from reactifact.commit import Commit
from reactifact.session import SessionStore
from reactifact.tracing import (
    AgentSpan,
    ArtifactRef,
    Decision,
    RunTrace,
    StepRun,
    TraceStore,
)


class Doc(BaseModel):
    text: str


def run(coro):
    return asyncio.run(coro)


def test_build_parser_registers_every_subcommand():
    parser = build_parser()
    sub_actions = [
        a
        for a in parser._subparsers._group_actions
        if a.dest == "command"  # type: ignore[union-attr]
    ]
    choices = sub_actions[0].choices
    assert choices is not None
    assert set(choices) == {
        "graph",
        "context",
        "trace",
        "traces",
        "quarantine",
        "replay",
        "branch",
        "scenario",
        "skills",
        "validate",
        "contracts",
        "eval",
        "new",
        "dev",
        "check",
        "daemon",
        "doctor",
        "knowledge",
        "demo",
        "run",
    }


def test_main_no_command_prints_help_and_returns_zero(capsys):
    assert main([]) == 0
    out = capsys.readouterr().out
    assert "reactifact" in out
    assert "graph" in out


def test_open_store_picks_backend_by_extension(tmp_path):
    assert isinstance(open_store(str(tmp_path / "s.sqlite3"), "auto"), SQLiteKVBackend)
    assert isinstance(open_store(str(tmp_path / "s.db"), "auto"), SQLiteKVBackend)
    assert isinstance(open_store(str(tmp_path / "sessions"), "auto"), FileKVBackend)
    assert isinstance(open_store(str(tmp_path / "sessions"), "sqlite"), SQLiteKVBackend)


def test_load_agents_synthesizes_instances_from_a_module():
    agents = load_agents("examples.knowledge.agents")
    assert agents
    assert all(hasattr(agent, "matching_triggers") for agent in agents)


def test_load_agents_rejects_unknown_module():
    with pytest.raises(SystemExit):
        load_agents("no.such.module")


def test_graph_command_prints_mermaid(capsys):
    assert main(["graph", "examples.knowledge.agents"]) == 0
    out = capsys.readouterr().out
    assert "graph" in out or "-->" in out


def test_graph_check_command(capsys):
    spec = "tests.cli_agents_fixture:GROUPS"

    assert main(["graph", spec, "--check", "--seed", "In", "--terminal", "Out"]) == 0
    assert "validate: ok" in capsys.readouterr().out

    assert main(["graph", spec, "--check", "--terminal", "Out"]) == 1
    assert "unknown_input" in capsys.readouterr().out


def _seed_session(path: str) -> str:
    ctx = Context()
    ctx.create(Doc(text="hello"))
    store = SessionStore(open_store(path, "auto"))
    run(store.save_session("s1", ctx))
    return "s1"


def _seed_committed_session(path: str) -> str:
    ctx = Context()
    ctx.create(Doc(text="hello"))
    ctx.log_commit(Commit(author="test", message="seed", operations=[]))
    store = SessionStore(open_store(path, "auto"))
    run(store.save_session("s1", ctx))
    return ctx.head_id or ""


def test_context_command_happy_path(tmp_path, capsys):
    db = str(tmp_path / "sessions.sqlite3")
    _seed_session(db)
    assert main(["context", db]) == 0
    assert "s1" not in capsys.readouterr().out  # mermaid, not the raw session id


def test_context_command_missing_store_reports_error(tmp_path, capsys):
    # a parent directory that does not exist makes sqlite3.connect() raise
    # OperationalError, the path `common.open_store` cannot paper over.
    missing = str(tmp_path / "noexist" / "missing.sqlite3")
    assert main(["context", missing]) == 1
    assert "no session store" in capsys.readouterr().out


def test_replay_command_happy_path(tmp_path, capsys):
    db = str(tmp_path / "sessions.sqlite3")
    _seed_session(db)
    assert main(["replay", db]) == 0
    out = capsys.readouterr().out
    assert "replay v" in out
    assert "artifacts: 1" in out


def test_replay_command_with_diagram_flag(tmp_path):
    db = str(tmp_path / "sessions.sqlite3")
    _seed_session(db)
    assert main(["replay", db, "--diagram"]) == 0


def test_replay_command_missing_session_reports_error(tmp_path):
    db = str(tmp_path / "sessions.sqlite3")
    _seed_session(db)
    assert main(["replay", db, "--session", "nope"]) == 1


def test_replay_command_at_checkpoint(tmp_path, capsys):
    db = str(tmp_path / "sessions.sqlite3")
    commit_id = _seed_committed_session(db)

    assert main(["replay", db, "--at", commit_id]) == 0
    assert "replay v1" in capsys.readouterr().out

    assert main(["replay", db, "--at", "missing"]) == 1
    assert main(["replay", db, "--at", commit_id, "--version", "1"]) == 1


def test_branch_command_save_then_list(tmp_path, capsys):
    db = str(tmp_path / "sessions.sqlite3")
    _seed_session(db)
    assert main(["branch", db, "s1", "save", "feature-x"]) == 0
    assert "saved branch" in capsys.readouterr().out
    assert main(["branch", db, "s1", "list"]) == 0
    assert "feature-x" in capsys.readouterr().out


def test_branch_command_merge_missing_branch_reports_error(tmp_path, capsys):
    db = str(tmp_path / "sessions.sqlite3")
    _seed_session(db)
    assert main(["branch", db, "s1", "merge", "--into", "a", "--source", "b"]) == 1
    assert "missing branch" in capsys.readouterr().out


def test_trace_command_happy_path(tmp_path, capsys):
    db_path = str(tmp_path / "traces.db")
    store = TraceStore(db_path)
    run(store.export(RunTrace(id="r1", session_id="s", outcome="completed")))
    store.close()
    assert main(["trace", db_path]) == 0
    out = capsys.readouterr().out
    assert "sequenceDiagram" in out


def test_trace_why_prints_decisions(tmp_path, capsys):
    db_path = str(tmp_path / "traces.db")
    store = TraceStore(db_path)
    run(
        store.export(
            RunTrace(
                id="r-why",
                session_id="s",
                outcome="completed",
                decisions=[
                    Decision(
                        code="skipped_guard",
                        agent="answer",
                        step="Build",
                        reason="target answer:1 already exists",
                    )
                ],
            )
        )
    )
    store.close()

    assert main(["trace", db_path, "r-why", "--why"]) == 0
    out = capsys.readouterr().out
    assert "skipped_guard" in out
    assert "target answer:1 already exists" in out

    assert main(["trace", db_path, "r-why", "--why", "--filter", "answer:1"]) == 0
    assert "skipped_guard" in capsys.readouterr().out

    assert main(["trace", db_path, "r-why", "--why", "--filter", "nomatch"]) == 0
    assert "no decisions" in capsys.readouterr().out


def test_trace_command_empty_store_reports_no_traces(tmp_path, capsys):
    missing = str(tmp_path / "missing.db")
    assert main(["trace", missing]) == 1
    assert "no trace store" in capsys.readouterr().err

    empty = tmp_path / "empty.db"
    TraceStore(str(empty)).close()
    assert main(["trace", str(empty)]) == 1
    assert "no traces found" in capsys.readouterr().out


def test_validate_command_checks_a_module(capsys):
    assert (
        main(
            [
                "validate",
                "tests.cli_agents_fixture:GROUPS",
                "--seed",
                "In",
                "--terminal",
                "Out",
            ]
        )
        == 0
    )
    assert "reactifact validate: ok" in capsys.readouterr().out


def test_trace_wiring_overlay(tmp_path, capsys):
    path = tmp_path / "traces.db"
    trace = RunTrace(
        id="run-1",
        spans=[
            AgentSpan(
                agent="make",
                event_artifact_type="In",
                produces=[StepRun(name="make")],
                writes=[ArtifactRef(artifact_id="out", data_type="Out")],
            )
        ],
        decisions=[
            Decision(
                code="skipped_gate",
                agent="other",
                step="Other",
                reason="event_mismatch",
            )
        ],
    )
    store = TraceStore(str(path))
    run(store.export(trace))
    store.close()

    assert (
        main(
            [
                "trace",
                str(path),
                "--wiring",
                "tests.cli_agents_fixture:GROUPS",
            ]
        )
        == 0
    )
    out = capsys.readouterr().out
    assert "Wiring overlay" in out
    assert "✓ make:make" in out
    assert "produced=Out" in out


def test_cli_accepts_pipeline_factories(capsys):
    assert main(["validate", "tests.cli_pipeline_fixture:build_pipeline"]) == 0
    assert "reactifact validate: ok" in capsys.readouterr().out

    assert (
        main(
            [
                "contracts",
                "tests.cli_pipeline_fixture:build_pipeline",
                "--format",
                "table",
            ]
        )
        == 0
    )
    assert "answer" in capsys.readouterr().out

    assert (
        main(
            [
                "contracts",
                "tests.cli_pipeline_fixture:build_pipeline",
                "--format",
                "json",
            ]
        )
        == 0
    )
    payload = json.loads(capsys.readouterr().out)
    assert payload["seed"]["title"] == "Question"
    assert payload["wiring"]["steps"]


def test_trace_parser_accepts_postgres_and_scope():
    parser = build_parser()
    args = parser.parse_args(
        ["trace", "--dsn", "postgresql://example/db", "--scope", "tenant-a"]
    )
    assert args.dsn == "postgresql://example/db"
    assert args.scope == "tenant-a"


def test_validate_strict_and_json(capsys):
    assert (
        main(
            [
                "validate",
                "tests.cli_agents_fixture:GROUPS",
                "--seed",
                "In",
                "--strict",
            ]
        )
        == 1
    )
    assert "WARNING" in capsys.readouterr().out

    assert (
        main(
            [
                "validate",
                "tests.cli_agents_fixture:GROUPS",
                "--seed",
                "In",
                "--format",
                "json",
            ]
        )
        == 0
    )
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["warnings"] == 1


def test_contracts_command_exposes_review_view_flags(capsys):
    assert (
        main(
            [
                "contracts",
                "tests.cli_pipeline_fixture:build_pipeline",
                "--format",
                "json",
                "--as-of",
                "2026-12-29T12:00:00+00:00",
                "--review-within",
                "7d",
            ]
        )
        == 0
    )
    payload = json.loads(capsys.readouterr().out)
    assert payload["schema_version"] == 2
    assert payload["review_view"]["mode"] == "as_of"
    assert payload["review_view"]["historical"] is True
    assert payload["review_view"]["review_within_seconds"] == 604800
    assert payload["expiring_soon"]["count"] == 0

    assert (
        main(
            [
                "contracts",
                "tests.cli_pipeline_fixture:build_pipeline",
                "--review-within",
                "bad",
            ]
        )
        == 1
    )
    assert "invalid review_within" in capsys.readouterr().err


def test_contracts_snapshot_and_drift_gate(tmp_path, capsys):
    snapshot = tmp_path / "wiring.json"
    assert (
        main(
            [
                "contracts",
                "tests.cli_agents_fixture:GROUPS",
                "--snapshot",
                str(snapshot),
            ]
        )
        == 0
    )
    assert snapshot.exists()

    assert (
        main(
            [
                "contracts",
                "tests.cli_agents_fixture:GROUPS",
                "--diff",
                str(snapshot),
                "--fail-on-drift",
            ]
        )
        == 0
    )

    payload = json.loads(snapshot.read_text(encoding="utf-8"))
    payload["steps"].pop()
    snapshot.write_text(json.dumps(payload), encoding="utf-8")

    assert (
        main(
            [
                "contracts",
                "tests.cli_agents_fixture:GROUPS",
                "--diff",
                str(snapshot),
                "--fail-on-drift",
            ]
        )
        == 1
    )
    assert "- step" in capsys.readouterr().out


def test_run_command_uses_pipeline_seed_type(capsys):
    assert main(["run", "tests.cli_pipeline_fixture:pipeline", "hello"]) == 0
    out = capsys.readouterr().out
    assert '"text": "HELLO"' in out


def test_run_command_accepts_json_seed(capsys):
    assert (
        main(
            [
                "run",
                "tests.cli_pipeline_fixture:pipeline",
                "--json",
                '{"text": "yo"}',
            ]
        )
        == 0
    )
    assert '"text": "YO"' in capsys.readouterr().out


def test_run_records_a_trace_and_trace_reads_the_latest(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)

    assert main(["run", "tests.cli_pipeline_fixture:pipeline", "hello"]) == 0
    captured = capsys.readouterr()
    assert '"text": "HELLO"' in captured.out
    assert "trace: .reactifact/traces.db" in captured.err
    assert (tmp_path / ".reactifact" / "traces.db").is_file()

    assert main(["trace"]) == 0
    assert "sequenceDiagram" in capsys.readouterr().out


def test_run_can_skip_the_trace(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    assert (
        main(["run", "tests.cli_pipeline_fixture:pipeline", "hello", "--no-trace"]) == 0
    )
    assert not (tmp_path / ".reactifact").exists()


def test_trace_without_a_store_explains_how_to_create_one(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.chdir(tmp_path)

    assert main(["trace"]) == 1
    assert "no trace store" in capsys.readouterr().err


def test_contracts_schema_flag(capsys):
    assert main(["contracts", "--schema"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert payload["properties"]["schema_version"]["const"] == 1
