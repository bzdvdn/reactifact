"""Typed-port agent recipe builder (`create_tool_agent`)."""

from __future__ import annotations

from pydantic import BaseModel
from reactifact import Artifact, Flow, PendingQuestion, RuntimeResources, tool
from reactifact.providers import LLMProvider, LLMRequest, LLMResponse
from reactifact.recipes import create_tool_agent
from reactifact.tools.use import ToolAnswer


class Ask(BaseModel):
    text: str


class Reply(BaseModel):
    text: str


class ScriptedLLM(LLMProvider):
    def __init__(self, responses: list[str]) -> None:
        self.responses = list(responses)

    async def complete(self, request: LLMRequest) -> LLMResponse:
        text = self.responses.pop(0) if self.responses else "{}"
        return LLMResponse(text=text)

    async def stream(self, request):
        yield LLMResponse(text="")


CALLS: list[str] = []


@tool
async def lookup(query: str) -> str:
    """Look up a fact."""
    CALLS.append(query)
    return f"fact:{query}"


async def build_reply(answer: Artifact[ToolAnswer]) -> Reply:
    return Reply(text=answer.data.text)


def test_create_tool_agent_builds_reusable_typed_recipe() -> None:
    CALLS.clear()
    flow = Flow("agent")
    question = flow.input(Ask)
    out = create_tool_agent(
        flow,
        name="assistant",
        source=question,
        output=Reply,
        system="Use lookup when needed.",
        tools=[lookup],
        finish=build_reply,
        hitl=True,
        max_steps=3,
        max_asks=1,
    )
    flow.output(out)

    llm = ScriptedLLM(
        [
            '{"type":"tool_call","tool":"lookup","args":{"query":"k8s"}}',
            '{"type":"answer","text":"k8s is healthy"}',
        ]
    )
    result = flow.run(Ask(text="check k8s"), resources=RuntimeResources(llm=llm))
    reply = result.latest(Reply)
    assert reply is not None and reply.data.text == "k8s is healthy"
    assert CALLS == ["k8s"]
    assert {group.name for group in flow.groups} == {
        "assistant:tool",
        "assistant:finish",
    }
    assert PendingQuestion in flow.terminal_types


def test_create_tool_agent_blocking_compiles_to_native_groups() -> None:
    from reactifact.flow.compiled import CompiledGroup

    CALLS.clear()
    flow = Flow("agent-blocking")
    question = flow.input(Ask)
    out = create_tool_agent(
        flow,
        name="assistant",
        source=question,
        output=Reply,
        system="Use lookup when needed.",
        tools=[lookup],
        finish=build_reply,
        max_steps=3,
    )
    flow.output(out)

    groups = flow.groups
    assert all(isinstance(group, CompiledGroup) for group in groups)
    assert {group.name for group in groups} == {
        "assistant:tool",
        "assistant:finish",
    }

    llm = ScriptedLLM(
        [
            '{"type":"tool_call","tool":"lookup","args":{"query":"k8s"}}',
            '{"type":"answer","text":"k8s is healthy"}',
        ]
    )
    result = flow.run(Ask(text="check k8s"), resources=RuntimeResources(llm=llm))
    reply = result.latest(Reply)
    assert reply is not None and reply.data.text == "k8s is healthy"
    assert CALLS == ["k8s"]
