"""Tool-loop hooks: canonical query id, goal builder, redaction, native acceptance."""

from __future__ import annotations

import asyncio

from pydantic import BaseModel
from reactifact import (
    Agent,
    Binding,
    Consume,
    Context,
    PendingQuestion,
    RuntimeResources,
)
from reactifact.runtime import Runtime
from reactifact.tools import tool
from reactifact.tools.use import Observation, ToolAnswer, ToolUse, ToolUseHITL


class Turn(BaseModel):
    query_id: str
    text: str


class ScriptedLLM:
    def __init__(self, responses: list[str]) -> None:
        self.responses = list(responses)
        self.requests = []

    async def complete(self, request):
        from reactifact.providers import LLMResponse

        self.requests.append(request)
        return LLMResponse(text=self.responses.pop(0) if self.responses else "{}")

    async def stream(self, request):
        from reactifact.providers import LLMResponse

        yield LLMResponse(text="")


@tool
async def leak() -> str:
    """Return a secret-looking value."""
    return "secret data"


def _binding(step: ToolUse | ToolUseHITL) -> Binding:
    return Binding(Agent("tool", steps=[step]), consumes=[Consume(Turn)])


def test_tool_use_query_id_and_goal_hooks():
    llm = ScriptedLLM(['{"type":"answer","text":"ok"}'])
    context = Context(resources=RuntimeResources(llm=llm))
    context.create(Turn(query_id="q1", text="hello"))
    seen: list[tuple[str | None, str]] = []

    def goal(ctx, trigger, query_id):
        seen.append((trigger.id if trigger is not None else None, query_id))
        return "custom goal"

    step = ToolUse(
        "system",
        [],
        query_id_of=lambda artifact: artifact.data.query_id,
        goal_of=goal,
    )
    asyncio.run(Runtime(context, agents=[_binding(step)]).arun())

    answer = context.latest(ToolAnswer)
    assert answer is not None
    assert answer.data.query_id == "q1"
    assert seen and seen[0][1] == "q1"


def test_hitl_query_id_and_goal_on_resume():
    llm = ScriptedLLM(
        [
            '{"type":"ask","text":"which one?"}',
            '{"type":"answer","text":"done"}',
        ]
    )
    context = Context(resources=RuntimeResources(llm=llm))
    context.create(Turn(query_id="q1", text="hello"))
    seen: list[str | None] = []

    def goal(ctx, trigger, query_id):
        seen.append(trigger.id if trigger is not None else None)
        return f"goal:{query_id}"

    step = ToolUseHITL(
        "system",
        [],
        query_id_of=lambda artifact: artifact.data.query_id,
        goal_of=goal,
    )
    runtime = Runtime(
        context,
        agents=[
            Binding(
                Agent("tool", steps=[step]),
                consumes=[
                    Consume(Turn),
                    Consume(PendingQuestion),
                    Consume(Observation),
                ],
            )
        ],
    )
    asyncio.run(runtime.arun())

    questions = context.pending_questions()
    assert questions
    context.resume(questions[0].id, "the first one")
    asyncio.run(runtime.arun())
    asyncio.run(runtime.arun())

    answer = context.latest(ToolAnswer)
    assert answer is not None
    assert answer.data.query_id == "q1"
    assert len(seen) >= 2
    assert seen[1] is None  # resume has no original trigger; the hook gets qid


def test_hitl_tool_output_redactor_runs():
    llm = ScriptedLLM(
        [
            '{"type":"tool_call","tool":"leak","args":{}}',
            '{"type":"answer","text":"done"}',
        ]
    )

    class Mask:
        def redact(self, text: str) -> str:
            return text.replace("secret", "***")

    context = Context(resources=RuntimeResources(llm=llm, redactor=Mask()))
    context.create(Turn(query_id="q1", text="hello"))
    step = ToolUseHITL(
        "system",
        [leak],
        query_id_of=lambda artifact: artifact.data.query_id,
    )
    asyncio.run(Runtime(context, agents=[_binding(step)]).arun())

    observations = context.list_artifacts(Observation)
    assert observations
    assert observations[0].data.text == "*** data"


def test_native_answer_ok_can_force_json_fallback():
    class FakeNative(ToolUse):
        async def _native_loop(self, context, goal):
            return "not a usable answer"

        async def _loop(self, context, goal):
            return "json answer"

    context = Context(resources=RuntimeResources())
    context.create(Turn(query_id="q1", text="hello"))
    step = FakeNative(
        "system",
        [],
        mode="auto",
        query_id_of=lambda artifact: artifact.data.query_id,
        native_answer_ok=lambda text: False,
    )
    asyncio.run(Runtime(context, agents=[_binding(step)]).arun())

    answer = context.latest(ToolAnswer)
    assert answer is not None
    assert answer.data.text == "json answer"
