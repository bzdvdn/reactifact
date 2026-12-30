"""Trace-to-test: extract a redacted rerunnable scenario from a trace."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel
from reactifact import Flow
from reactifact.testing import ScenarioLab, scenario_from_trace


class Question(BaseModel):
    text: str
    token: str


class Answer(BaseModel):
    text: str


def answer(question: Question) -> Answer:
    return Answer(text=question.text.upper())


flow = Flow(name="scenario")
_question = flow.input(Question)
_answer = flow.node(
    answer,
    inputs={"question": _question},
    name="answer",
    provenance=None,
)
flow.output(_answer)

FLOW = flow


async def run_scenario_scene() -> dict[str, Any]:
    app = FLOW.compile(validate=False)
    result = await ScenarioLab(app).run(Question(text="hello", token="secret-token"))
    assert result.trace is not None
    scenario = scenario_from_trace(
        result.trace,
        include_seed_types=("Question",),
        redact_fields=("token",),
        max_string_chars=64,
    )
    verified = await scenario.verify(ScenarioLab(app))
    seed_data = scenario.seeds[0]["data"]
    return {
        "trace_id": scenario.trace_id,
        "outcome": scenario.outcome,
        "redacted_token": seed_data.get("token"),
        "written_types": scenario.written_types,
        "agents": scenario.agents,
        "verified_text": verified.artifacts(Answer).exists().text,
        "verified": verified.trace is not None,
    }
