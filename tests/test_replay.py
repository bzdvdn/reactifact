"""Deterministic replay helpers: LLM/tool recorders, context replay, verify."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel
from reactifact import Context, Flow, RuntimeResources, SessionStore
from reactifact.checkpoints import InMemoryKVBackend
from reactifact.commit import Commit
from reactifact.interrupt import PendingAction
from reactifact.patches import Create
from reactifact.providers import (
    LLMProvider,
    LLMRequest,
    LLMResponse,
    LLMResponseChunk,
    Message,
)
from reactifact.replay import (
    RecordingToolRecorder,
    ReplayLLM,
    ReplayMiss,
    ReplayToolRecorder,
    counter_ids,
    replay_context,
    replay_summary,
    verify_run,
)
from reactifact.runtime import Runtime
from reactifact.tools import Tool, ToolOutput


class Note(BaseModel):
    text: str


class Out(BaseModel):
    text: str


class ScriptedLLM(LLMProvider):
    def __init__(self) -> None:
        self.requests: list[LLMRequest] = []

    async def complete(self, request: LLMRequest) -> LLMResponse:
        self.requests.append(request)
        return LLMResponse(
            text="42",
            finish_reason="stop",
            usage={"prompt_tokens": 3, "completion_tokens": 1},
        )

    async def stream(self, request: LLMRequest) -> AsyncIterator[LLMResponseChunk]:
        self.requests.append(request)
        yield LLMResponseChunk(text="4")
        yield LLMResponseChunk(text="2", finish_reason="stop")


class EchoTool(Tool):
    name = "echo"
    description = "Echo a value"
    schema = {"type": "object", "properties": {"value": {"type": "string"}}}

    async def execute(self, args: dict[str, Any]) -> ToolOutput:
        return ToolOutput(text=str(args["value"]))


class ExplodingTool(Tool):
    name = "explode"
    description = "Always fail"
    schema = {"type": "object", "properties": {}}

    async def execute(self, args: dict[str, Any]) -> ToolOutput:
        del args
        raise ValueError("bad input")


async def _collect_stream(provider: LLMProvider, request: LLMRequest) -> list[str]:
    return [chunk.text async for chunk in provider.stream(request)]


def test_replay_llm_record_and_replay_roundtrip(tmp_path: Path) -> None:
    path = tmp_path / "calls.jsonl"
    inner = ScriptedLLM()
    recorder = ReplayLLM(path, mode="record", inner=inner)
    request = LLMRequest(messages=[Message.user("hello")], temperature=0.2)

    recorded = asyncio.run(recorder.complete(request))
    assert recorded.text == "42"
    assert path.exists()
    entry = json.loads(path.read_text(encoding="utf-8").strip())
    assert entry["model"] == ""
    assert entry["response"]["text"] == "42"
    assert entry["usage"]["prompt_tokens"] == 3

    replay = ReplayLLM(path, mode="replay")
    replayed = asyncio.run(replay.complete(request))
    assert replayed.text == "42"
    assert replayed.finish_reason == "stop"
    assert replayed.usage == {"prompt_tokens": 3, "completion_tokens": 1}
    # A second identical call works from the cached recording.
    assert asyncio.run(replay.complete(request)).text == "42"

    changed = LLMRequest(messages=[Message.user("different")], temperature=0.2)
    with pytest.raises(ReplayMiss, match="diverged from the recording"):
        asyncio.run(replay.complete(changed))

    with pytest.raises(ValueError, match="requires an `inner`"):
        ReplayLLM(path, mode="record")

    missing = ReplayLLM(tmp_path / "missing.jsonl", mode="replay")
    with pytest.raises(ReplayMiss):
        asyncio.run(missing.complete(request))


def test_replay_llm_stream_record_and_replay_modes(tmp_path: Path) -> None:
    path = tmp_path / "calls.jsonl"
    request = LLMRequest(messages=[Message.user("go")])

    recorder = ReplayLLM(path, mode="record", inner=ScriptedLLM(), model="m")
    chunks = asyncio.run(_collect_stream(recorder, request))
    assert chunks == ["4", "2"]

    replay = ReplayLLM(path, mode="replay")
    with pytest.raises(ReplayMiss, match="stream\\(\\) is not replayed"):
        asyncio.run(_collect_stream(replay, request))


def test_recording_and_replay_tool_recorders(tmp_path: Path) -> None:
    path = tmp_path / "tools.jsonl"
    tool = EchoTool()
    recorder = RecordingToolRecorder(path)
    assert asyncio.run(recorder.execute(tool, {"value": "one"})).text == "one"
    assert asyncio.run(recorder.execute(tool, {"value": "one"})).text == "one"
    assert asyncio.run(recorder.execute(tool, {"value": "two"})).text == "two"

    replay = ReplayToolRecorder(path)
    assert asyncio.run(replay.execute(tool, {"value": "one"})).text == "one"
    assert asyncio.run(replay.execute(tool, {"value": "one"})).text == "one"
    assert asyncio.run(replay.execute(tool, {"value": "two"})).text == "two"
    with pytest.raises(ReplayMiss, match="was not recorded"):
        asyncio.run(replay.execute(tool, {"value": "three"}))

    # Recorded exceptions are re-raised as a RuntimeError with their detail.
    exploding = ExplodingTool()
    errors_path = tmp_path / "errors.jsonl"
    err_recorder = RecordingToolRecorder(errors_path)
    with pytest.raises(ValueError, match="bad input"):
        asyncio.run(err_recorder.execute(exploding, {}))
    err_replay = ReplayToolRecorder(errors_path)
    with pytest.raises(RuntimeError, match="ValueError: bad input"):
        asyncio.run(err_replay.execute(exploding, {}))

    # Missing/blank recording files load as empty; unmatched calls fail.
    empty_path = tmp_path / "empty.jsonl"
    empty_path.write_text("\n\n", encoding="utf-8")
    empty_replay = ReplayToolRecorder(empty_path)
    with pytest.raises(ReplayMiss):
        asyncio.run(empty_replay.execute(tool, {"value": "x"}))
    missing_replay = ReplayToolRecorder(tmp_path / "no-tools.jsonl")
    with pytest.raises(ReplayMiss):
        asyncio.run(missing_replay.execute(tool, {"value": "x"}))


def test_replay_context_and_summary(tmp_path: Path) -> None:
    async def scenario() -> None:
        backend = InMemoryKVBackend()
        store = SessionStore(backend)
        context = Context()
        context.apply_commit(
            Commit(
                author="tester",
                message="add note",
                operations=[Create(Note(text="a"), id="note:1", artifact_id="note:1")],
            )
        )
        commit_id = context.commit_log()[0].id
        context.create(PendingAction(kind="notify", idempotency_key="key-1"))
        await store.save_session("s1", context)

        loaded = await replay_context(store, "s1")
        assert loaded.version == 1
        assert loaded.latest(Note).data == Note(text="a")  # type: ignore[union-attr]
        assert (await replay_context(store, "s1", version=1)).version == 1
        assert (await replay_context(store, "s1", at=commit_id)).version == 1
        assert (await replay_context(store, "s1", at=0)).version == 0
        with pytest.raises(ValueError, match="not both"):
            await replay_context(store, "s1", version=1, at=commit_id)
        with pytest.raises(KeyError, match="not found"):
            await replay_context(store, "missing")

        summary = replay_summary(loaded)
        assert summary["version"] == 1
        assert summary["artifacts"] == 2
        assert summary["by_type"] == {"Note": 1, "PendingAction": 1}
        assert summary["pending_actions"] == 1
        assert summary["dispatched_actions"] == 0
        assert summary["failed_actions"] == 0
        assert summary["unknown_actions"] == 0

    asyncio.run(scenario())


def test_verify_run_deterministic_and_recording(tmp_path: Path) -> None:
    async def build(resources: RuntimeResources) -> Context:
        context = Context(resources=resources)
        context.create(Note(text="hello"))
        return context

    report = asyncio.run(verify_run(build, repeat=2))
    assert report.ok is True
    assert len(report.hashes) == 2 and report.hashes[0] == report.hashes[1]
    assert report.recording is None

    calls = 0

    async def nondeterministic(resources: RuntimeResources) -> Context:
        nonlocal calls
        calls += 1
        context = Context(resources=resources)
        context.create(Note(text=f"run-{calls}"))
        return context

    bad = asyncio.run(verify_run(nondeterministic, repeat=2))
    assert bad.ok is False and bad.hashes[0] != bad.hashes[1]

    recording = tmp_path / "llm.jsonl"
    request = LLMRequest(messages=[Message.user("hi")])
    asyncio.run(
        ReplayLLM(recording, mode="record", inner=ScriptedLLM()).complete(request)
    )

    async def with_llm(resources: RuntimeResources) -> Context:
        response = await resources.llm.complete(request)  # type: ignore[union-attr]
        context = Context(resources=resources)
        context.create(Note(text=response.text))
        return context

    recorded_report = asyncio.run(
        verify_run(
            with_llm,
            recording=recording,
            resources_factory=lambda: RuntimeResources(),
        )
    )
    assert recorded_report.ok is True
    assert recorded_report.recording == str(recording)

    with pytest.raises(ValueError, match="repeat >= 2"):
        asyncio.run(verify_run(build, repeat=1))


def test_counter_ids() -> None:
    make = counter_ids(start=3)
    assert make("Note") == "note:0003"
    assert make("Other") == "other:0004"


def test_runtime_replay_run_swaps_and_restores_recorders(tmp_path: Path) -> None:
    async def work(note: Note, context: Context) -> Out:
        llm = context.resources.llm
        assert llm is not None
        response = await llm.complete(LLMRequest(messages=[Message.user(note.text)]))
        recorder = context.resources.tool_recorder
        tool_text = ""
        if recorder is not None:
            tool_text = (await recorder.execute(EchoTool(), {"value": note.text})).text
        return Out(text=f"{response.text}:{tool_text}")

    flow = Flow("replay-run")
    note = flow.input(Note)
    out = flow.node(work, inputs={"note": note}, name="work")
    flow.output(out)

    llm_path = tmp_path / "llm.jsonl"
    tool_path = tmp_path / "tools.jsonl"

    def build_context() -> Context:
        context = Context()
        context.create(Note(text="hi"))
        return context

    resources = RuntimeResources(
        llm=ReplayLLM(llm_path, mode="record", inner=ScriptedLLM()),
        tool_recorder=RecordingToolRecorder(tool_path),
    )
    recorded_context = build_context()
    recorded_context.resources = resources
    assert asyncio.run(Runtime(recorded_context, groups=flow.groups).arun()) == 1
    assert recorded_context.latest(Out).data.text == "42:hi"  # type: ignore[union-attr]
    assert llm_path.exists() and tool_path.exists()

    replayed_context = build_context()
    replay_runtime = Runtime(replayed_context, groups=flow.groups)
    assert (
        asyncio.run(
            replay_runtime.replay_run(
                llm_recording=llm_path,
                tool_recording=tool_path,
            )
        )
        == 1
    )
    assert replayed_context.latest(Out).data.text == "42:hi"  # type: ignore[union-attr]
    assert replayed_context.resources.llm is None
    assert replayed_context.resources.tool_recorder is None
    with pytest.raises(ValueError, match="llm_recording"):
        asyncio.run(replay_runtime.replay_run())
