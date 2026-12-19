"""Correlated logging: context, formatters, configuration and runtime wiring."""

from __future__ import annotations

import asyncio
import io
import json
import logging
from collections.abc import Iterator

import pytest
from pydantic import BaseModel
from reactifact import (
    CurrentRequest,
    Flow,
    RuntimeResources,
    bind,
    configure_logging,
    get_logger,
)
from reactifact.logging import JSONFormatter, current_context

ROOT = logging.getLogger("reactifact")


@pytest.fixture(autouse=True)
def _restore_logging() -> Iterator[None]:
    """Logging configuration is global; restore it after every test."""
    level, propagate = ROOT.level, ROOT.propagate
    handlers = list(ROOT.handlers)
    try:
        yield
    finally:
        for handler in list(ROOT.handlers):
            ROOT.removeHandler(handler)
            if getattr(handler, "_reactifact_handler", False):
                handler.close()
        for handler in handlers:
            ROOT.addHandler(handler)
        ROOT.setLevel(level)
        ROOT.propagate = propagate


class Prompt(BaseModel):
    text: str


class Reply(BaseModel):
    text: str


def test_silent_by_default_and_library_does_not_touch_root() -> None:
    root = logging.getLogger()
    root_level, root_handlers = root.level, list(root.handlers)
    assert any(isinstance(handler, logging.NullHandler) for handler in ROOT.handlers)
    assert not any(
        getattr(handler, "_reactifact_handler", False) for handler in ROOT.handlers
    )
    assert root.level == root_level and root.handlers == root_handlers


def test_bind_injects_and_resets_nested_context() -> None:
    with bind(tenant="acme", request_id="req-1"):
        assert dict(current_context()) == {"tenant": "acme", "request_id": "req-1"}
        with bind(agent="verifier"):
            assert current_context()["agent"] == "verifier"
            assert current_context()["tenant"] == "acme"
        assert "agent" not in current_context()
    assert dict(current_context()) == {}

    with pytest.raises(RuntimeError, match="boom"), bind(agent="failing"):
        raise RuntimeError("boom")
    assert dict(current_context()) == {}


def test_get_logger_routes_app_names_through_configure_logging() -> None:
    assert get_logger("reactifact.demo").logger.name == "reactifact.demo"
    assert get_logger("my_app.routes").logger.name == "reactifact.app.my_app.routes"
    assert get_logger("").logger.name == "reactifact.app"

    stream = io.StringIO()
    configure_logging(level="INFO", stream=stream)
    with bind(tenant="acme", request_id="req-7"):
        get_logger("my_app.routes").info("handled request", extra={"status": 200})
    out = stream.getvalue()
    assert "handled request" in out
    assert "reactifact.app.my_app.routes" in out
    # Correlation fields precede other extras in the human suffix.
    assert "[request_id=req-7 status=200 tenant=acme]" in out


def test_json_formatter_flattens_extras_and_formats_exceptions() -> None:
    stream = io.StringIO()
    configure_logging(level="WARNING", json=True, stream=stream)
    with bind(run_id="run-7", agent="verifier"):
        try:
            raise ValueError("bad value")
        except ValueError:
            get_logger("reactifact.test").exception(
                "agent failed", extra={"error": "x", "count": 3}
            )
    lines = [line for line in stream.getvalue().splitlines() if line.strip()]
    assert len(lines) == 1
    payload = json.loads(lines[0])
    assert payload["message"] == "agent failed"
    assert payload["level"] == "ERROR"
    assert payload["logger"] == "reactifact.test"
    assert payload["run_id"] == "run-7"
    assert payload["agent"] == "verifier"
    assert payload["error"] == "x" and payload["count"] == 3
    assert "ValueError: bad value" in payload["exc"]


def test_configure_logging_is_idempotent_preserves_user_handlers_and_switches() -> None:
    root = logging.getLogger()
    original_level, original_handlers = root.level, list(root.handlers)
    user_handler = logging.NullHandler()
    ROOT.addHandler(user_handler)

    first = io.StringIO()
    second = io.StringIO()
    configure_logging(level="INFO", stream=first)
    configure_logging(level="DEBUG", json=True, stream=second)
    marked = [
        handler
        for handler in ROOT.handlers
        if getattr(handler, "_reactifact_handler", False)
    ]
    assert len(marked) == 1
    assert user_handler in ROOT.handlers
    assert ROOT.level == logging.DEBUG
    assert ROOT.propagate is False
    assert root.level == original_level and root.handlers == original_handlers

    get_logger("reactifact.demo").debug("switched")
    assert first.getvalue() == ""
    payload = json.loads(second.getvalue().strip())
    assert payload["message"] == "switched" and payload["level"] == "DEBUG"


def test_json_formatter_standalone_default_str() -> None:
    record = logging.LogRecord(
        "reactifact.demo",
        logging.INFO,
        __file__,
        1,
        "value %s",
        ("x",),
        None,
    )
    record.payload = {"a": 1}
    payload = json.loads(JSONFormatter().format(record))
    assert payload["payload"] == {"a": 1}
    assert payload["message"] == "value x"


def _reply_flow() -> Flow:
    flow = Flow("logging-demo")
    prompt = flow.input(Prompt)
    reply = flow.node(_answer, inputs={"prompt": prompt}, name="answer")
    flow.output(reply)
    return flow


async def _answer(prompt: Prompt) -> Reply:
    get_logger("my_app.agent").debug("inside agent")
    await asyncio.create_task(_child_log())
    return Reply(text=prompt.text.upper())


async def _child_log() -> None:
    get_logger("my_app.agent").debug("inside child task")


def test_runtime_logs_carry_turn_generation_agent_and_request_id() -> None:
    stream = io.StringIO()
    configure_logging(level="DEBUG", json=True, stream=stream)
    result = _reply_flow().run(
        Prompt(text="hello"),
        resources=RuntimeResources(),
        request={"request_id": "req-42"},
    )
    assert result.latest(Reply).data.text == "HELLO"  # type: ignore[union-attr]
    assert dict(current_context()) == {}

    lines = [json.loads(line) for line in stream.getvalue().splitlines() if line]
    by_message = {line["message"]: line for line in lines}
    started = by_message["run started"]
    finished = by_message["run finished"]
    inside = by_message["inside agent"]
    child = by_message["inside child task"]

    assert started["generation"] == 0
    assert "agent" not in started
    assert started["request_id"] == "req-42"
    assert started["run_id"]
    assert started["session_id"] == ""

    assert inside["agent"] == "answer"
    assert inside["generation"] == 1
    assert inside["request_id"] == "req-42"
    assert inside["run_id"] == started["run_id"]
    assert child["agent"] == "answer"
    assert child["generation"] == 1
    assert child["run_id"] == started["run_id"]
    assert finished["generation"] >= inside["generation"]
    assert finished["request_id"] == "req-42"

    # Context does not leak after the turn.
    get_logger("my_app.after").info("after turn")
    after = [json.loads(line) for line in stream.getvalue().splitlines() if line][-1]
    assert after["message"] == "after turn"
    for key in ("run_id", "session_id", "generation", "agent", "request_id"):
        assert key not in after


def test_runtime_agent_failure_log_has_agent_context() -> None:
    async def explode(prompt: Prompt) -> Reply:
        del prompt
        raise RuntimeError("agent broke")

    flow = Flow("logging-error")
    prompt = flow.input(Prompt)
    reply = flow.node(explode, inputs={"prompt": prompt}, name="broken")
    flow.output(reply)
    stream = io.StringIO()
    configure_logging(level="WARNING", json=True, stream=stream)
    with pytest.raises(RuntimeError, match="agent broke"):
        flow.run(Prompt(text="x"), resources=RuntimeResources())
    lines = [json.loads(line) for line in stream.getvalue().splitlines() if line]
    failed = next(line for line in lines if line["message"] == "agent failed")
    assert failed["agent"] == "broken"
    assert failed["generation"] == 1
    assert "RuntimeError" in failed["error"] and "agent broke" in failed["error"]


def test_http_turn_request_injects_request_id() -> None:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from reactifact.web import create_http_app, create_pipeline_router

    async def who(prompt: Prompt, request: CurrentRequest) -> Reply:
        return Reply(text=f"{prompt.text}:{request.get('request_id', '')}")

    flow = Flow("logging-http")
    prompt = flow.input(Prompt)
    reply = flow.node(who, inputs={"prompt": prompt}, name="answer")
    flow.output(reply)
    app = FastAPI()
    app.include_router(create_pipeline_router(flow.compile(), prefix="/api"))
    client = TestClient(app)
    response = client.post(
        "/api/run", json={"text": "hi"}, headers={"X-Request-ID": "http-req-1"}
    )
    assert response.status_code == 200
    assert response.json()["text"] == "hi:http-req-1"

    # create_http_app also wires the middleware/header.
    http_app = create_http_app(flow.compile(), traces=False, contracts=False)
    http_client = TestClient(http_app)
    assert http_client.get("/health").status_code == 200
    assert (
        http_client.post(
            "/run", json={"text": "yo"}, headers={"X-Request-ID": "http-req-2"}
        ).json()["text"]
        == "yo:http-req-2"
    )
