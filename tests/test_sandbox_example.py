"""The runnable sandbox example (Flow + SandboxBackend + trace)."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from examples.sandbox import main as sandbox_main
from examples.sandbox.models import CodeResult
from examples.sandbox.pipeline import DEFAULT_TASK, build_app, run_task
from reactifact.provenance import DERIVED_FROM
from reactifact.sandbox import FakeSandboxBackend, SandboxError, SandboxResult
from reactifact.tracing import Tracer, TraceStore


def test_example_flow_returns_typed_result_and_traces_sandbox_op() -> None:
    async def responder(sbx: Any, cmd: list[str]) -> SandboxResult:
        assert cmd == ["python", "/workspace/task.py"]
        code = sbx.files["/workspace/task.py"].decode()
        assert "future_value" in code
        return SandboxResult(
            exit_code=0,
            stdout='{"principal": 1000, "future_value": 1469.33}',
        )

    backend = FakeSandboxBackend(responder=responder)
    store = TraceStore(":memory:")
    result = run_task(DEFAULT_TASK, backend=backend, tracer=Tracer(store=store))
    artifact = result.latest(CodeResult)
    assert artifact is not None
    assert artifact.data.title == "compound growth"
    assert artifact.data.exit_code == 0
    assert artifact.data.output == {
        "principal": 1000,
        "future_value": 1469.33,
    }
    related = result.context.related(artifact.id, DERIVED_FROM)
    assert related and related[0].data == DEFAULT_TASK

    items = asyncio.run(store.query())["items"]
    trace = asyncio.run(store.get(items[0]["id"]))
    assert trace is not None
    ops = [op for op in trace.spans[0].operations if op.kind == "sandbox"]
    assert len(ops) == 1
    assert ops[0].attributes["exit_code"] == 0
    assert ops[0].attributes["policy_type"] == "SandboxPolicy"
    store.close()


def test_example_parses_failure_and_non_json_output() -> None:
    bad_json = FakeSandboxBackend(
        responder=lambda sb, cmd: SandboxResult(exit_code=0, stdout="not-json")
    )
    result = run_task(DEFAULT_TASK, backend=bad_json)
    artifact = result.latest(CodeResult)
    assert artifact is not None and artifact.data.output is None

    failed = FakeSandboxBackend(
        responder=lambda sb, cmd: SandboxResult(
            exit_code=1, stdout="partial", stderr="err"
        )
    )
    result = run_task(DEFAULT_TASK, backend=failed)
    artifact = result.latest(CodeResult)
    assert artifact is not None
    assert artifact.data.exit_code == 1
    assert artifact.data.output is None
    assert artifact.data.stderr == "err"


def test_example_build_app_is_reusable() -> None:
    backend = FakeSandboxBackend(responder=lambda sb, cmd: '{"value": 1}')
    app = build_app(backend)
    result = app.run(DEFAULT_TASK)
    assert result.latest(CodeResult) is not None
    assert backend.sessions and backend.sessions[0].closed


def test_example_cli_success_json_and_trace(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def responder(sbx: Any, cmd: list[str]) -> SandboxResult:
        return SandboxResult(exit_code=0, stdout='{"future_value": 99.5}')

    def factory(**kwargs: Any) -> FakeSandboxBackend:
        assert "runtime" in kwargs and "default_policy" in kwargs
        return FakeSandboxBackend(responder=responder)

    monkeypatch.setattr("examples.sandbox.main.DockerSandboxBackend", factory)
    code = sandbox_main.main([])
    out = capsys.readouterr().out
    assert code == 0
    assert "task: compound growth" in out
    assert "trace operations: sandbox" in out
    assert "future_value" in out

    code = sandbox_main.main(["--json"])
    out = capsys.readouterr().out
    assert code == 0
    payload = json.loads(out)
    assert payload["output"] == {"future_value": 99.5}


def test_example_cli_error_paths(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "examples.sandbox.main.DockerSandboxBackend",
        lambda **kwargs: FakeSandboxBackend(available=False),
    )
    assert sandbox_main.main([]) == 2
    assert "Sandbox unavailable" in capsys.readouterr().err

    def boom(sb: Any, cmd: list[str]) -> Any:
        raise SandboxError("boom")

    monkeypatch.setattr(
        "examples.sandbox.main.DockerSandboxBackend",
        lambda **kwargs: FakeSandboxBackend(responder=boom),
    )
    assert sandbox_main.main([]) == 1
    assert "Sandbox failed: boom" in capsys.readouterr().err

    monkeypatch.setattr(
        "examples.sandbox.main.DockerSandboxBackend",
        lambda **kwargs: FakeSandboxBackend(
            responder=lambda sb, cmd: SandboxResult(exit_code=2, stderr="bad")
        ),
    )
    assert sandbox_main.main([]) == 1
    captured = capsys.readouterr().out
    assert "exit_code: 2" in captured and "stderr: bad" in captured
