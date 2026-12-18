"""One ready-to-consume conversation context per user turn."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Generic, cast

from pydantic import BaseModel, Field
from typing_extensions import TypeVar

from ..._step import Scope
from ..._step.select import Select
from ...artifacts import Artifact, ArtifactKey
from ...context import Context
from ...effects import Effects
from ...flow.nodes import BaseNode
from ._common import _windowed
from .models import ConversationMessage
from .views import MessageSpec, Transcript

if TYPE_CHECKING:
    pass

PayloadT = TypeVar("PayloadT", bound=BaseModel)
AssistantT = TypeVar("AssistantT", bound=BaseModel, default=Any)


class TurnContext(BaseModel):
    """One turn's ready-to-consume conversation context.

    Built by `TurnContextStep`: the current query, the previous user query, the
    bounded window and the rolling digest, so downstream steps do not need a
    `Context` just to reconstruct the conversation. `history` uses
    `ConversationMessage` by default; pass a custom `build=` to
    `TurnContextStep` for a domain shape.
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
    `TurnContextStep` when the domain has better signals.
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
    """Everything `TurnContextStep.build` can use for a domain-specific artifact.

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


class TurnContextStep(BaseNode, Generic[PayloadT, AssistantT]):
    """Builds one `TurnContext` artifact per user turn.

    The step reads the user-message type, renders the conversation with
    `Transcript`, reads the rolling digest artifact by id and emits a stable
    `turn:{trigger.id}` artifact once per turn. Downstream steps can consume
    `TurnContext` instead of carrying `Context` or re-deriving the window.

    `is_follow_up`/`resolve` are callbacks; the default is deterministic
    (`looks_like_follow_up`) and never calls an LLM. `build` receives
    `TurnFacts` and returns the artifact payload (default: `TurnContext`), so a
    domain context can add prior-domain/routing fields without carrying
    `Context`. `select=` defaults to `Select[user_type]`; pass
    `Select.on_create(user_type)` for one artifact per turn, and `ensure=True` to
    use `Ensure` instead of `Emit` (idempotent create).
    """

    def __init__(
        self,
        user_type: type[BaseModel],
        *,
        assistant_type: type[AssistantT] | None = None,
        specs: list[MessageSpec] | None = None,
        digest_type: type[BaseModel] | None = None,
        artifact_type: type[PayloadT] | None = None,
        digest_id: str = "digest",
        window: int | None = 12,
        render: Callable[[Any], str] | None = None,
        follow_up: Callable[[str, str | None], bool] | None = None,
        resolve: Callable[[str, str | None, bool], str] | None = None,
        build: Callable[[TurnFacts[AssistantT]], PayloadT] | None = None,
        select: Select | Sequence[Select] | None = None,
        ensure: bool = False,
        include_current: bool = True,
        id_prefix: str = "turn",
        id_of: Callable[[TurnFacts], str] | None = None,
        scratch: bool = False,
        name: str = "turn_context",
    ) -> None:
        if window is not None and window < 0:
            raise ValueError("window must be >= 0 or None")
        if not digest_id:
            raise ValueError("digest_id must be a non-empty string")
        if not id_prefix:
            raise ValueError("id_prefix must be a non-empty string")
        super().__init__(
            cast(type[PayloadT], TurnContext)
            if artifact_type is None
            else artifact_type,
            select=select or Select(artifact_type=user_type),
            name=name,
        )
        self.ensure = ensure
        self.include_current = include_current
        self.id_prefix = id_prefix
        self.id_of = id_of
        #: Marks the per-turn artifact as scratch; `Pipeline.validate()` warns
        #: when nothing deletes it. Pair it with `cleanup(...)`.
        self.scratch = scratch
        self.user_type = user_type
        self.assistant_type = assistant_type
        self.specs = list(specs) if specs is not None else None
        self.digest_type = digest_type
        self.digest_id = digest_id
        self.window = window
        self.render = render or (lambda data: getattr(data, "text", str(data)))
        self._follow_up = follow_up or (lambda text, _prev: looks_like_follow_up(text))
        self._resolve = resolve
        self._build = build

    def _message_specs(self) -> list[MessageSpec]:
        if self.specs is not None:
            return self.specs
        specs = [MessageSpec(self.user_type, "user")]
        if self.assistant_type is not None:
            specs.append(MessageSpec(self.assistant_type, "assistant"))
        return specs

    async def run(
        self,
        context: Context,
        trigger: Artifact[Any] | None,
        effects: Effects,
    ) -> Artifact[Any] | None:
        if trigger is None or not isinstance(trigger.data, self.user_type):
            return None
        query = self.render(trigger.data)
        view = Transcript(self._message_specs())
        entries = view.entries(context)
        current_index = next(
            (
                index
                for index, entry in enumerate(entries)
                if entry.artifact.id == trigger.id
            ),
            None,
        )
        if current_index is None:
            return None
        prior = entries[:current_index]
        previous_artifact = next(
            (
                entry.artifact
                for entry in reversed(prior)
                if entry.spec.type is self.user_type
            ),
            None,
        )
        previous_answer: Artifact[AssistantT] | None = next(
            (
                entry.artifact
                for entry in reversed(prior)
                if entry.spec.role == "assistant"
            ),
            None,
        )
        current_end = current_index + (1 if self.include_current else 0)
        window_entries = _windowed(entries[:current_end], self.window)
        previous_entries = _windowed(entries[:current_index], self.window)
        history = [
            ConversationMessage(
                role=entry.spec.role,
                text=entry.spec.text_of(entry.artifact.data),
                turn=getattr(entry.artifact.data, "turn", 0),
                session_id=getattr(entry.artifact.data, "session_id", ""),
            )
            for entry in window_entries
        ]
        previous_history = [
            ConversationMessage(
                role=entry.spec.role,
                text=entry.spec.text_of(entry.artifact.data),
                turn=getattr(entry.artifact.data, "turn", 0),
                session_id=getattr(entry.artifact.data, "session_id", ""),
            )
            for entry in previous_entries
        ]
        previous: str | None = (
            self.render(previous_artifact.data)
            if previous_artifact is not None
            else None
        )
        digest = ""
        digest_artifact = context.get(self.digest_id)
        if digest_artifact is not None and (
            self.digest_type is None
            or isinstance(digest_artifact.data, self.digest_type)
        ):
            digest = str(getattr(digest_artifact.data, "text", ""))
        is_follow_up = bool(self._follow_up(query, previous))
        resolved = (
            self._resolve(query, previous, is_follow_up)
            if self._resolve is not None
            else query
        )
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
            self._build(facts)
            if self._build is not None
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
        artifact_id = (
            self.id_of(facts)
            if self.id_of is not None
            else f"{self.id_prefix}:{trigger.id}"
        )
        if not artifact_id:
            raise ValueError("TurnContextStep id_of returned an empty id")
        if self.ensure:
            effects.create_once(payload, id=artifact_id)
            return None
        return Artifact(payload, id=artifact_id)

    def cleanup(
        self,
        terminal: ArtifactKey[Any] | type[BaseModel],
        *,
        scope: Scope | str = "query_id",
        name: str = "turn-context-cleanup",
    ) -> Any:
        """A `CleanupPlan` that deletes this recipe's per-turn artifact.

        `terminal` is the artifact that ends the turn (often an `ArtifactKey`).
        `scope` must name the correlation field shared by the terminal and the
        payload (default `query_id`). Use `scratch=True` on the step so
        `Pipeline.validate()` checks that the cleanup exists.
        """
        from ..cleanup import add_cleanup_plan

        payload_type = self.artifact_type
        if payload_type is None:
            raise TypeError("TurnContextStep has no artifact_type")
        scoped = (payload_type,)
        keyed: tuple[ArtifactKey[Any], ...] = (
            (terminal,) if isinstance(terminal, ArtifactKey) else ()
        )

        def mount(flow: Any, source: Any) -> Any:
            return add_cleanup_plan(
                flow,
                source=source,
                scoped=scoped,
                keyed=keyed,
                scope=scope,
                name=name,
            )

        return mount
