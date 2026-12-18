"""One ready-to-consume conversation context per user turn."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Generic

from pydantic import BaseModel, Field
from typing_extensions import TypeVar

from ...artifacts import Artifact
from ...context import Context
from ...flow import Flow, FlowStage, NodeHandle, Port
from ._common import _windowed
from .models import ConversationMessage
from .views import MessageSpec, Transcript

if TYPE_CHECKING:
    pass

PayloadT = TypeVar("PayloadT", bound=BaseModel)
AssistantT = TypeVar("AssistantT", bound=BaseModel, default=Any)


class TurnContext(BaseModel):
    """One turn's ready-to-consume conversation context.

    Built by `add_turn_context`: the current query, the previous user query, the
    bounded window and the rolling digest, so downstream steps do not need a
    `Context` just to reconstruct the conversation. `history` uses
    `ConversationMessage` by default; pass a custom `build=` to
    `add_turn_context` for a domain shape.
    """

    turn_id: str
    query_id: str = ""
    query: str
    resolved_query: str = ""
    previous_query: str | None = None
    is_follow_up: bool = False
    history: list[ConversationMessage] = Field(default_factory=list)
    previous_history: list[ConversationMessage] = Field(default_factory=list)
    digest: str = ""


def looks_like_follow_up(text: str, *, max_words: int = 4) -> bool:
    """A cheap, deterministic follow-up heuristic (no LLM).

    Short messages, pronouns and common continuation words are treated as
    follow-ups. It is deliberately conservative; pass your own callback to
    `add_turn_context` when the domain has better signals.
    """
    words = text.strip().lower().split()
    if not words:
        return False
    if len(words) <= max_words:
        return True
    starts = {
        "and",
        "but",
        "so",
        "then",
        "why",
        "how",
        "what",
        "which",
        "who",
        "where",
        "when",
        "а",
        "но",
        "и",
        "тогда",
        "почему",
        "как",
        "что",
        "какой",
        "какая",
        "где",
        "когда",
    }
    return words[0].strip(",.!?;:") in starts


@dataclass(frozen=True)
class TurnFacts(Generic[AssistantT]):
    """Everything `add_turn_context(build=...)` can use for a domain artifact.

    The recipe owns the standard window/digest/previous-turn math; a domain
    `build` callback maps these facts to its own artifact (e.g. a
    `DialogueContext` with `prior_domain`/`routing_text`) without reading
    `Context` again.
    """

    trigger: Artifact[Any]
    query: str
    resolved_query: str
    previous_query: str | None
    previous_artifact: Artifact[Any] | None
    previous_answer: Artifact[AssistantT] | None
    history: list[ConversationMessage]
    digest: str
    is_follow_up: bool
    # Appended with defaults so existing positional construction keeps working.
    query_id: str = ""
    previous_history: list[ConversationMessage] = field(default_factory=list)


def add_turn_context(
    flow: Flow | FlowStage,
    *,
    source: Port[Any] | NodeHandle[Any],
    user_type: type[BaseModel],
    assistant_type: type[BaseModel] | None = None,
    specs: list[MessageSpec] | None = None,
    digest_type: type[BaseModel] | None = None,
    artifact_type: type[PayloadT] | None = None,
    digest_id: str = "digest",
    window: int | None = 12,
    render: Callable[[Any], str] | None = None,
    follow_up: Callable[[str, str | None], bool] | None = None,
    resolve: Callable[[str, str | None, bool], str] | None = None,
    build: Callable[[TurnFacts[Any]], PayloadT] | None = None,
    ensure: bool = False,
    include_current: bool = True,
    id_prefix: str = "turn",
    id_of: Callable[[TurnFacts[Any]], str] | None = None,
    name: str = "turn_context",
) -> Port[PayloadT]:
    """Mount a typed turn-context node; returns its payload port."""
    if window is not None and window < 0:
        raise ValueError("window must be >= 0 or None")
    if not digest_id:
        raise ValueError("digest_id must be a non-empty string")
    if not id_prefix:
        raise ValueError("id_prefix must be a non-empty string")
    source_port = source.created if isinstance(source, NodeHandle) else source
    payload_type: type[Any] = artifact_type or TurnContext
    message_specs = (
        list(specs)
        if specs is not None
        else [MessageSpec(user_type, "user")]
        + ([MessageSpec(assistant_type, "assistant")] if assistant_type else [])
    )
    render_fn = render or (lambda data: getattr(data, "text", str(data)))
    follow_fn = follow_up or (lambda text, _prev: looks_like_follow_up(text))

    async def turn(
        context: Context, query_art: Artifact[Any] | None
    ) -> Artifact[Any] | None:
        trigger = query_art
        if trigger is None or not isinstance(trigger.data, user_type):
            return None
        query = render_fn(trigger.data)
        entries = Transcript(message_specs).entries(context)
        current_index = next(
            (i for i, e in enumerate(entries) if e.artifact.id == trigger.id), None
        )
        if current_index is None:
            return None
        prior = entries[:current_index]
        previous_artifact = next(
            (e.artifact for e in reversed(prior) if e.spec.type is user_type), None
        )
        previous_answer = next(
            (e.artifact for e in reversed(prior) if e.spec.role == "assistant"), None
        )
        current_end = current_index + (1 if include_current else 0)

        def messages(items: list[Any]) -> list[ConversationMessage]:
            return [
                ConversationMessage(
                    role=e.spec.role,
                    text=e.spec.text_of(e.artifact.data),
                    turn=getattr(e.artifact.data, "turn", 0),
                    session_id=getattr(e.artifact.data, "session_id", ""),
                )
                for e in items
            ]

        history = messages(_windowed(entries[:current_end], window))
        previous_history = messages(_windowed(entries[:current_index], window))
        previous = (
            render_fn(previous_artifact.data) if previous_artifact is not None else None
        )
        digest = ""
        digest_artifact = context.get(digest_id)
        if digest_artifact is not None and (
            digest_type is None or isinstance(digest_artifact.data, digest_type)
        ):
            digest = str(getattr(digest_artifact.data, "text", ""))
        is_follow_up = bool(follow_fn(query, previous))
        resolved = resolve(query, previous, is_follow_up) if resolve else query
        query_id = getattr(trigger.data, "query_id", "") or trigger.id
        facts = TurnFacts(
            trigger=trigger,
            query_id=query_id,
            query=query,
            resolved_query=resolved,
            previous_query=previous,
            previous_artifact=previous_artifact,
            previous_answer=previous_answer,
            history=history,
            previous_history=previous_history,
            digest=digest,
            is_follow_up=is_follow_up,
        )
        payload = (
            build(facts)
            if build is not None
            else TurnContext(
                turn_id=trigger.id,
                query_id=query_id,
                query=query,
                resolved_query=resolved,
                previous_query=previous,
                is_follow_up=is_follow_up,
                history=history,
                previous_history=previous_history,
                digest=digest,
            )
        )
        artifact_id = id_of(facts) if id_of is not None else f"{id_prefix}:{trigger.id}"
        if ensure and context.get(artifact_id) is not None:
            return None
        return Artifact(payload, id=artifact_id)

    turn.__annotations__ = {
        "context": Context,
        "query_art": Artifact[user_type],  # type: ignore[valid-type]
        "return": Artifact[payload_type] | None,  # type: ignore[valid-type]
    }
    node = flow.node(
        turn, name=name, inputs={"query_art": source_port}, provenance=None
    )
    return node.case(payload_type)


__all__ = ["TurnContext", "TurnFacts", "add_turn_context", "looks_like_follow_up"]
