"""A2A remote agent as a first-class reactifact node.

`A2AAgentTool` lets an *LLM* call a remote agent. This is the other half: a
remote agent the **runtime schedules** — the analogue of LangGraph's
`A2ARemoteGraph`. It consumes a typed input artifact, sends it to a remote A2A
agent with `message/send`, and creates a typed output artifact from the reply;
provenance, budget, guardrails and eval all apply as for a local agent.

When the remote task comes back `input-required`, the node produces a
`PendingQuestion`; a later `context.resume(...)` continues the same remote task
(the task id is carried in the question's `notes`) and lands the final
artifact.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from functools import reduce
from operator import or_
from typing import Any

from pydantic import BaseModel

from ..artifacts import Artifact
from ..consume import Consume
from ..context import Context
from ..flow.compiled import CompiledGroup, CompiledNode
from ..interrupt import PendingQuestion, QuestionKind
from .client import A2AClient
from .models import Message, Task

#: Renders the input artifact into the text sent to the remote agent.
MessageOf = Callable[[Any], str]
#: Builds the output artifact from the reply text and the original input data.
BuildOutput = Callable[[str, Any], Any]


def _default_message_of(data: Any) -> str:
    text = getattr(data, "text", None)
    if isinstance(text, str):
        return text
    dump = getattr(data, "model_dump_json", None)
    if callable(dump):
        return str(dump())
    return str(data)


def _reply_text(result: Task | Message) -> str:
    if isinstance(result, Message):
        return result.text
    if result.status.message is not None and result.status.message.text:
        return result.status.message.text
    return "\n".join(part.as_text() for a in result.artifacts for part in a.parts)


class A2ARemoteProduce:
    """Remote A2A delegation engine, mountable as a native Flow/runtime node.

    `output_type` is the artifact created from the reply (default builder calls
    `output_type(text=reply)`; pass `build_output` for anything else).
    `message_of` renders the input artifact into the message text. `name` scopes
    the HITL question so several remote agents can share one `Runtime`.
    """

    produces: tuple[type[Any], ...] = (PendingQuestion,)

    def __init__(
        self,
        target: str | A2AClient,
        *,
        output_type: type[Any],
        name: str = "",
        message_of: MessageOf | None = None,
        build_output: BuildOutput | None = None,
        card_url: str | None = None,
        headers: dict[str, str] | None = None,
        client: Any | None = None,
    ) -> None:
        self._client = (
            target
            if isinstance(target, A2AClient)
            else A2AClient(target, card_url=card_url, headers=headers, client=client)
        )
        self.output_type = output_type
        self.artifact_type = output_type
        self.produces = (output_type, PendingQuestion)
        self._name = name
        self.name = name or "a2a"
        self._message_of = message_of or _default_message_of
        self._build_output: BuildOutput = build_output or (
            lambda reply, _data: output_type(text=reply)
        )

    async def compute(
        self,
        context: Context,
        trigger: Artifact[Any] | None,
    ) -> Any:
        if trigger is None:
            return None
        data = trigger.data
        resuming = isinstance(data, PendingQuestion)
        if resuming:
            if not data.answered:
                return None
            notes = data.notes
            original = (
                context.get(notes["a2a_input_id"])
                if notes.get("a2a_input_id")
                else None
            )
            source = original.data if original is not None else data
            result = await self._client.send(
                data.answer_text(),
                task_id=notes.get("a2a_task_id"),
                context_id=notes.get("a2a_context_id"),
            )
        else:
            source = data
            result = await self._client.send(self._message_of(data))

        if isinstance(result, Task) and result.status.state == "input-required":
            question = (
                result.status.message.text
                if result.status.message is not None
                else "The remote agent needs more input."
            )
            input_id = data.notes.get("a2a_input_id", "") if resuming else trigger.id
            return PendingQuestion(
                question=question,
                kind=QuestionKind.CLARIFY,
                notes={
                    "a2a_agent": self._name,
                    "a2a_task_id": result.id,
                    "a2a_context_id": result.contextId,
                    "a2a_input_id": input_id,
                },
            )
        return self._build_output(_reply_text(result), source)


def _consume_types(consumes: Sequence[Consume]) -> list[type[BaseModel]]:
    models: list[type[BaseModel]] = []
    for consume in consumes:
        artifact_type = consume.artifact_type
        if isinstance(artifact_type, type) and issubclass(artifact_type, BaseModel):
            models.append(artifact_type)
    return models


def _as_consumes(value: Any) -> list[Consume]:
    if value is None:
        return []
    if isinstance(value, Consume):
        return [value]
    if isinstance(value, (list, tuple)):
        result: list[Consume] = []
        for item in value:
            result.extend(_as_consumes(item))
        return result
    return [Consume(value)]


def remote_agent(
    name: str,
    target: str | A2AClient,
    *,
    consumes: Sequence[Consume] | Any | None = None,
    on: Any | None = None,
    output_type: type[Any],
    message_of: MessageOf | None = None,
    build_output: BuildOutput | None = None,
    card_url: str | None = None,
    headers: dict[str, str] | None = None,
    client: Any | None = None,
) -> CompiledGroup:
    """Build a native runtime unit that delegates to a remote A2A agent.

    `consumes` (or its `on=` alias) are the local artifact types that wake it;
    `output_type` is what it produces. A `PendingQuestion` resume is wired
    automatically (scoped by `name`), so a remote `input-required` surfaces as
    HITL in the local run.
    """
    if consumes is not None and on is not None:
        raise TypeError("remote_agent takes consumes= or on=, not both")
    wake = _as_consumes(consumes if consumes is not None else on)
    if not wake:
        raise TypeError("remote_agent requires consumes= or on=")
    produce = A2ARemoteProduce(
        target,
        output_type=output_type,
        name=name,
        message_of=message_of,
        build_output=build_output,
        card_url=card_url,
        headers=headers,
        client=client,
    )
    resume = Consume(
        PendingQuestion,
        condition=lambda artifact: (
            getattr(artifact.data, "answered", False)
            and artifact.data.notes.get("a2a_agent") == name
        ),
    )
    input_models = [*_consume_types(wake), PendingQuestion]

    async def invoke(
        context: Context,
        trigger_art: Artifact[Any] | None,
    ) -> Any:
        return await produce.compute(context, trigger_art)

    union_model: Any = reduce(or_, input_models)
    artifact_any: Any = Artifact
    invoke.__annotations__ = {
        "context": Context,
        "trigger_art": artifact_any[union_model] | None,
        "return": output_type | PendingQuestion | None,
    }
    node = CompiledNode(invoke, name=name, provenance=None)
    node.artifact_type = output_type
    node.produces = (output_type, PendingQuestion)
    group = CompiledGroup(node, consumes=[*wake, resume])
    group.name = name
    return group


__all__ = [
    "A2ARemoteProduce",
    "A2ARemoteStep",
    "BuildOutput",
    "MessageOf",
    "remote_agent",
]

#: Historical alias; `A2ARemoteProduce` is the canonical name.
A2ARemoteStep = A2ARemoteProduce
