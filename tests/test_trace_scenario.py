"""Trace-to-test: extract a rerunnable scenario from a finished RunTrace."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel
from reactifact import Artifact, Flow
from reactifact.cli import main as cli_main
from reactifact.testing import (
    AssertionFailure,
    ScenarioError,
    ScenarioLab,
    TraceScenario,
    scenario_from_trace,
)
from reactifact.tracing import TraceStore
from reactifact.tracing.models import ArtifactRef, RunTrace


class Question(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


async def answer(question: Artifact[Question]) -> Artifact[Answer]:
    return Artifact(Answer(text=f"echo:{question.data.text}"), id="answer:1")


def _app() -> Any:
    flow = Flow("echo")
    question = flow.input(Question)
    out = flow.node(answer, inputs={"question": question}, name="answer")
    flow.output(out)
    return flow.compile()


def test_trace_scenario_roundtrip_infers_seed_and_verifies(tmp_path: Path) -> None:
    app = _app()
    result = asyncio.run(ScenarioLab(app).run(Question(text="hello")))
    assert result.trace is not None
    scenario = scenario_from_trace(result.trace)
    assert scenario.outcome == result.trace.outcome
    assert scenario.seeds[0]["data_type"] == "Question"
    assert scenario.seeds[0]["data"] == {"text": "hello"}

    path = tmp_path / "scenario.json"
    scenario.save(path)
    loaded = TraceScenario.load(path)
    assert loaded.to_dict() == scenario.to_dict()

    verified = asyncio.run(loaded.verify(ScenarioLab(app)))
    assert verified.trace is not None
    assert verified.trace.outcome == result.trace.outcome
    assert verified.artifacts(Answer).exists().text == "echo:hello"

    bound = ScenarioLab.from_trace(app, result.trace)
    bound_result = asyncio.run(bound.verify())
    assert bound_result.artifacts(Answer).exists().text == "echo:hello"


def test_trace_scenario_rejects_truncated_or_missing_seed() -> None:
    trace = RunTrace(
        id="truncated",
        outcome="completed",
        spans=[
            {
                "agent": "answer",
                "reads": [
                    {
                        "artifact_id": "q1",
                        "version": 1,
                        "op_type": "read",
                        "data_type": "Question",
                        "data": '{"text":"clipped',
                    }
                ],
            }
        ],
    )
    trace.spans[0].reads = [
        ArtifactRef(
            artifact_id="q1",
            version=1,
            data_type="Question",
            data='{"text": "clipped…',
        )
    ]
    with pytest.raises(ScenarioError, match="truncated"):
        scenario_from_trace(trace)

    empty = RunTrace(id="empty", outcome="completed", spans=[])
    with pytest.raises(ScenarioError, match="could not infer"):
        scenario_from_trace(empty)

    trace.spans[0].reads = []
    with pytest.raises(ScenarioError, match="could not infer"):
        scenario_from_trace(trace)


def test_trace_scenario_explicit_seed_and_verify_drift() -> None:
    app = _app()
    trace = RunTrace(id="manual", outcome="completed", spans=[])
    scenario = scenario_from_trace(trace, seed=Question(text="explicit"))
    assert scenario.seeds[0]["data"] == {"text": "explicit"}
    with pytest.raises(ScenarioError, match="Pydantic model or Artifact"):
        scenario_from_trace(trace, seed=[1])  # type: ignore[arg-type]

    missing = TraceScenario(seeds=[])
    with pytest.raises(ScenarioError, match="no seeds"):
        asyncio.run(missing.verify(ScenarioLab(app)))

    unknown = TraceScenario.from_dict(
        {**scenario.to_dict(), "seeds": [{"data_type": "Mystery", "data": {}}]}
    )
    with pytest.raises(ScenarioError, match="seed_types"):
        asyncio.run(unknown.verify(ScenarioLab(app)))

    # Wrong outcome should fail with the trace/state context.
    bad = TraceScenario.from_dict({**scenario.to_dict(), "outcome": "budget"})
    with pytest.raises(AssertionFailure, match="outcome drifted"):
        asyncio.run(bad.verify(ScenarioLab(app)))


def test_cli_exports_scenario_from_trace_store(tmp_path: Path) -> None:
    app = _app()
    result = asyncio.run(ScenarioLab(app).run(Question(text="cli")))
    assert result.trace is not None
    store_path = tmp_path / "traces.db"
    store = TraceStore(str(store_path))
    asyncio.run(store.export(result.trace))
    store.close()
    out = tmp_path / "scenario.json"
    code = cli_main(
        [
            "scenario",
            "--from-trace",
            str(store_path),
            "--run-id",
            result.trace.id,
            "--output",
            str(out),
        ]
    )
    assert code == 0
    loaded = TraceScenario.load(out)
    assert loaded.outcome == "completed"
    assert json.loads(out.read_text(encoding="utf-8"))["seeds"][0]["data"] == {
        "text": "cli"
    }


def test_trace_scenario_seed_filters_redaction_and_written_types(
    tmp_path: Path,
) -> None:
    app = _app()
    result = asyncio.run(ScenarioLab(app).run(Question(text="secret-token")))
    assert result.trace is not None
    scenario = scenario_from_trace(
        result.trace,
        redact_fields=["text"],
        max_string_chars=4,
    )
    assert scenario.seeds[0]["data"] == {"text": "[redacted]"}
    assert scenario.written_types == ["Answer"]
    assert scenario_from_trace(
        result.trace, include_seed_types=["Question", "Missing"]
    ).seeds
    with pytest.raises(ScenarioError, match="no seed artifacts matched"):
        scenario_from_trace(result.trace, exclude_seed_types=["Question"])
    with pytest.raises(ValueError, match="max_string_chars"):
        scenario_from_trace(result.trace, max_string_chars=-1)

    truncated = scenario_from_trace(result.trace, max_string_chars=3)
    assert truncated.seeds[0]["data"]["text"] == "sec…[truncated]"

    # written_types is checked by verify() when exported.
    drifted = TraceScenario.from_dict(
        {
            **TraceScenario.load(_write_scenario(tmp_path, result.trace)).to_dict(),
            "written_types": ["Answer", "Unexpected"],
        }
    )
    with pytest.raises(AssertionFailure, match="written artifact types drifted"):
        asyncio.run(drifted.verify(ScenarioLab(app)))

    # Golden snapshot can be asserted/updated through verify().
    golden_path = tmp_path / "golden.json"
    asyncio.run(
        scenario.verify(ScenarioLab(app), golden=golden_path, update_golden=True)
    )
    assert golden_path.exists()
    asyncio.run(scenario.verify(ScenarioLab(app), golden=golden_path))


def _write_scenario(tmp_path: Path, trace: RunTrace) -> Path:
    path = tmp_path / "written.json"
    scenario_from_trace(trace).save(path)
    return path


def test_cli_trace_export_filters_redacts_and_sets_request(tmp_path: Path) -> None:
    app = _app()
    result = asyncio.run(ScenarioLab(app).run(Question(text="sensitive-value")))
    assert result.trace is not None
    store_path = tmp_path / "traces.db"
    store = TraceStore(str(store_path))
    asyncio.run(store.export(result.trace))
    store.close()
    out = tmp_path / "scenario.json"
    code = cli_main(
        [
            "scenario",
            "--from-trace",
            str(store_path),
            "--run-id",
            result.trace.id,
            "--seed-type",
            "Question",
            "--redact-field",
            "text",
            "--request-json",
            '{"tenant": "acme"}',
            "--output",
            str(out),
        ]
    )
    assert code == 0
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["seeds"][0]["data"] == {"text": "[redacted]"}
    assert payload["request"] == {"tenant": "acme"}
    assert payload["written_types"] == ["Answer"]

    bad = cli_main(
        [
            "scenario",
            "--from-trace",
            str(store_path),
            "--run-id",
            result.trace.id,
            "--exclude-seed-type",
            "Question",
        ]
    )
    assert bad == 1
