"""ToolUseOptions reaches the tool step instead of stopping at the group."""

from __future__ import annotations

import pytest
from reactifact._group import HITLToolGroup, ToolUseGroup
from reactifact.tools.use import ToolUse, ToolUseHITL


def _query_id(artifact):
    return artifact.id


def _goal(context, artifact, text):
    return text


def _redact(context, name, args, text):
    return text


def _answer_id(artifact, text):
    return None


def _on_event(kind, data):
    return None


def test_tool_use_group_forwards_every_option() -> None:
    group = ToolUseGroup(
        tools=[],
        mode="native",
        max_observation_chars=64,
        query_id_of=_query_id,
        goal_of=_goal,
        tool_output_redactor=_redact,
        native_answer_ok=lambda text: True,
        answer_id="answer:fixed",
        on_event=_on_event,
    )

    step = group.tool_step

    assert isinstance(step, ToolUse)
    assert step.mode == "native"
    assert step.max_observation_chars == 64
    assert step.query_id_of is _query_id
    assert step.goal_of is _goal
    assert step.tool_output_redactor is _redact
    assert step.native_answer_ok is not None
    assert step.answer_id == "answer:fixed"
    assert step.on_event is _on_event


def test_hitl_group_forwards_shared_hooks() -> None:
    group = HITLToolGroup(
        tools=[],
        query_id_of=_query_id,
        goal_of=_goal,
        tool_output_redactor=_redact,
        answer_id_of=_answer_id,
    )

    step = group.tool_step

    assert isinstance(step, ToolUseHITL)
    assert step.query_id_of is _query_id
    assert step.goal_of is _goal
    assert step.tool_output_redactor is _redact
    assert step.answer_id_of is _answer_id


@pytest.mark.parametrize(
    "option",
    [
        {"mode": "native"},
        {"max_observation_chars": 10},
        {"native_answer_ok": lambda text: True},
        {"on_event": _on_event},
    ],
)
def test_hitl_group_rejects_blocking_only_options(option: dict) -> None:
    with pytest.raises(TypeError, match="does not take"):
        HITLToolGroup(tools=[], **option)
