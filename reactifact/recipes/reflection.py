"""recipes.reflection — generate → critique → regenerate (§24, §42, §69).

Ported from `examples/reflection`, generalized the same way as
`recipes.plan_execute`/`recipes.supervisor`: the recipe owns the control
flow (round-capping, the accept threshold, idempotent re-entry, completion
detection), the domain owns the three decisions that actually need
judgement — `draft`, `critique`, `rewrite` — plus `finish`.

Unlike `PlanExecute` (immutable, indexed step artifacts), the working state
here is *one mutable draft artifact per topic*, updated in place each round
— matching the ported example's own model (`Edit(draft, ...)`,
not a new artifact per round); `Review` artifacts still accumulate one per
round, as an audit trail the loop itself never re-reads past the latest one.

    class MyLoop(ReflectionLoop[Topic, Draft, Review, Final]):
        topic_type, draft_type, review_type, final_type = Topic, Draft, Review, Final
        accept_at = 0.8
        max_rounds = 2

        async def draft(self, context, topic) -> Draft: ...
        async def critique(self, context, draft) -> tuple[float, str]: ...
        async def rewrite(self, context, draft, feedback) -> Draft: ...
        async def finish(self, context, draft) -> Final: ...

    from reactifact import Flow
    from reactifact.recipes import add_reflection_loop

    flow = Flow("reflection")
    topic = flow.input(Topic)
    final = add_reflection_loop(flow, MyLoop(), source=topic)

`draft_type` needs `topic_field`/`round_field`/`status_field` with defaults
(e.g. `topic: str = ""`, `round: int = 0`, `status: str = "draft"`) —
`draft()`/`rewrite()` don't need to fill them in, the recipe stamps the
real values on every create/update. `review_type` needs `topic_field` too
(a `Review` is only ever reached by reacting to *its own* creation, so the
recipe must be able to read the topic straight off it — no draft/relation
lookup happens first) plus `review_score_field`/`review_feedback_field`
(e.g. `topic: str = ""`, `score: float = 0.0`, `feedback: str = ""`) —
`critique()` returns a plain `(score, feedback)` tuple, the recipe builds
the `Review` artifact from it and stamps `topic_field`/`round_field`.
"""

from __future__ import annotations

import inspect
from abc import ABC, abstractmethod
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Generic, TypeVar, cast

from pydantic import BaseModel

from ..artifacts import Artifact
from ..context import Context
from ..flow import Flow, Linked, NodeHandle, Port
from .inputs import correlation_id_of

if TYPE_CHECKING:
    pass

TopicT = TypeVar("TopicT", bound=BaseModel)
DraftT = TypeVar("DraftT", bound=BaseModel)
ReviewT = TypeVar("ReviewT", bound=BaseModel)
FinalT = TypeVar("FinalT", bound=BaseModel)


class ReflectionLoop(Generic[TopicT, DraftT, ReviewT, FinalT], ABC):
    """Subclass with the four domain hooks; mount it with
    `add_reflection_loop(flow, loop, source=...)` (see module docstring)."""

    topic_type: type[TopicT]
    draft_type: type[DraftT]
    review_type: type[ReviewT]
    final_type: type[FinalT]

    accept_at: float = 0.8
    max_rounds: int = 2

    topic_field: str = "topic"
    round_field: str = "round"
    status_field: str = "status"
    draft_status: str = "draft"
    accepted_status: str = "accepted"
    review_score_field: str = "score"
    review_feedback_field: str = "feedback"

    @abstractmethod
    async def draft(self, context: Context, topic: Artifact[TopicT]) -> DraftT:
        """The first draft for `topic` (round 0)."""

    @abstractmethod
    async def critique(
        self, context: Context, draft: Artifact[DraftT]
    ) -> tuple[float, str]:
        """`(score 0..1, feedback)` — accepted once `score >= accept_at`."""

    @abstractmethod
    async def rewrite(
        self, context: Context, draft: Artifact[DraftT], feedback: str
    ) -> DraftT:
        """The improved draft, given the critic's feedback. Every field of
        the returned instance replaces the stored draft's (`round`/`status`/
        `topic_field` are then overwritten by the recipe regardless)."""

    @abstractmethod
    async def finish(self, context: Context, draft: Artifact[DraftT]) -> FinalT:
        """Builds the final artifact once `draft` is accepted or out of rounds."""

    @classmethod
    def from_funcs(
        cls,
        *,
        topic_type: type[TopicT],
        draft_type: type[DraftT],
        review_type: type[ReviewT],
        final_type: type[FinalT],
        draft: Callable[..., Any],
        critique: Callable[..., Any],
        rewrite: Callable[..., Any],
        finish: Callable[..., Any],
        **options: Any,
    ) -> ReflectionLoop[TopicT, DraftT, ReviewT, FinalT]:
        """Builds the loop from plain functions instead of a subclass.

        Hooks may be sync or async. `options` are the class attributes
        (`accept_at`, `max_rounds`, `topic_field`, status fields, …):

        ```python
        loop = ReflectionLoop.from_funcs(
            topic_type=Topic,
            draft_type=Draft,
            review_type=Review,
            final_type=Final,
            draft=draft,
            critique=critique,
            rewrite=rewrite,
            finish=finish,
            accept_at=0.85,
        )
        flow = Flow("reflection")
        topic = flow.input(Topic)
        add_reflection_loop(flow, loop, source=topic)
        ```
        """
        return _FuncReflection(
            topic_type=topic_type,
            draft_type=draft_type,
            review_type=review_type,
            final_type=final_type,
            draft=draft,
            critique=critique,
            rewrite=rewrite,
            finish=finish,
            options=options,
        )

    def _draft_id(self, topic_id: str) -> str:
        return f"draft:{topic_id}"

    def _review_id(self, draft_id: str, round_: int) -> str:
        return f"review:{draft_id}:{round_}"

    def _final_id(self, topic_id: str) -> str:
        return f"final:{topic_id}"

    def _topic_id_of(self, artifact: Artifact[Any]) -> str | None:
        if isinstance(artifact.data, self.topic_type):
            return artifact.id
        value = getattr(artifact.data, self.topic_field, None)
        return value if isinstance(value, str) else None


_REFLECTION_OPTIONS = frozenset(
    {
        "accept_at",
        "max_rounds",
        "topic_field",
        "round_field",
        "status_field",
        "draft_status",
        "accepted_status",
        "review_score_field",
        "review_feedback_field",
    }
)


class _FuncReflection(ReflectionLoop[TopicT, DraftT, ReviewT, FinalT]):
    """`ReflectionLoop.from_funcs` adapter: delegates each hook to a callable."""

    def __init__(
        self,
        *,
        topic_type: type[TopicT],
        draft_type: type[DraftT],
        review_type: type[ReviewT],
        final_type: type[FinalT],
        draft: Callable[..., Any],
        critique: Callable[..., Any],
        rewrite: Callable[..., Any],
        finish: Callable[..., Any],
        options: dict[str, Any],
    ):
        unknown = set(options) - _REFLECTION_OPTIONS
        if unknown:
            raise TypeError(f"unknown ReflectionLoop option(s): {sorted(unknown)}")
        self.topic_type = topic_type
        self.draft_type = draft_type
        self.review_type = review_type
        self.final_type = final_type
        self._draft_hook = draft
        self._critique_hook = critique
        self._rewrite_hook = rewrite
        self._finish_hook = finish
        for name, value in options.items():
            setattr(self, name, value)

    async def draft(self, context: Context, topic: Artifact[TopicT]) -> DraftT:
        result = self._draft_hook(context, topic)
        if inspect.isawaitable(result):
            result = await result
        return cast("DraftT", result)

    async def critique(
        self, context: Context, draft: Artifact[DraftT]
    ) -> tuple[float, str]:
        result = self._critique_hook(context, draft)
        if inspect.isawaitable(result):
            result = await result
        return cast("tuple[float, str]", result)

    async def rewrite(
        self, context: Context, draft: Artifact[DraftT], feedback: str
    ) -> DraftT:
        result = self._rewrite_hook(context, draft, feedback)
        if inspect.isawaitable(result):
            result = await result
        return cast("DraftT", result)

    async def finish(self, context: Context, draft: Artifact[DraftT]) -> FinalT:
        result = self._finish_hook(context, draft)
        if inspect.isawaitable(result):
            result = await result
        return cast("FinalT", result)


def add_reflection_loop(
    flow: Flow,
    loop: ReflectionLoop[Any, Any, Any, Any],
    *,
    source: Port[Any] | NodeHandle[Any],
    name: str = "reflection",
) -> Port[Any]:
    """Mount draft → critic → rewrite → finalize on a typed Flow."""
    source_port = source.created if isinstance(source, NodeHandle) else source
    topic_type = loop.topic_type
    draft_type = loop.draft_type
    review_type = loop.review_type
    final_type = loop.final_type

    async def draft(
        context: Context, topic_art: Artifact[Any] | None
    ) -> Linked[Artifact[Any]] | None:
        if topic_art is None:
            return None
        topic_id = correlation_id_of(topic_art, loop.topic_field, owner=topic_type)
        if topic_id is None or context.get(loop._draft_id(topic_id)) is not None:
            return None
        topic = context.get(topic_id)
        if topic is None:
            return None
        data = await loop.draft(context, topic)
        stamped = data.model_copy(
            update={
                loop.topic_field: topic_id,
                loop.round_field: 0,
                loop.status_field: loop.draft_status,
            }
        )
        return Linked(
            Artifact(stamped, id=loop._draft_id(topic_id)),
            links=(("from_topic", topic_id),),
        )

    draft.__annotations__ = {
        "context": Context,
        "topic_art": Artifact[topic_type] | None,  # type: ignore[valid-type]
        "return": Linked[Artifact[draft_type]] | None,  # type: ignore[valid-type]
    }
    draft_node = flow.node(
        draft, name=f"{name}:draft", inputs={"topic_art": source_port}, provenance=None
    )
    draft_port = draft_node.case(draft_type).changed
    active_draft = draft_port.where(
        lambda d: getattr(d, loop.status_field) == loop.draft_status
    )

    async def critic(
        context: Context, draft_art: Artifact[Any] | None
    ) -> list[Linked[Artifact[Any]] | Artifact[Any]] | None:
        if draft_art is None:
            return None
        topic_id = correlation_id_of(draft_art, loop.topic_field, owner=topic_type)
        if topic_id is None:
            return None
        draft_art = context.get(loop._draft_id(topic_id))
        if (
            draft_art is None
            or getattr(draft_art.data, loop.status_field) != loop.draft_status
        ):
            return None
        round_ = getattr(draft_art.data, loop.round_field)
        review_id = loop._review_id(draft_art.id, round_)
        if context.get(review_id) is not None:
            return None
        score, feedback = await loop.critique(context, draft_art)
        review = review_type(
            **{loop.review_score_field: score, loop.review_feedback_field: feedback}
        )
        stamped = review.model_copy(
            update={loop.round_field: round_, loop.topic_field: topic_id}
        )
        results: list[Linked[Artifact[Any]] | Artifact[Any]] = [
            Linked(Artifact(stamped, id=review_id), links=(("reviews", draft_art),))
        ]
        if score >= loop.accept_at:
            results.append(
                Artifact(
                    draft_art.data.model_copy(
                        update={loop.status_field: loop.accepted_status}
                    ),
                    id=draft_art.id,
                )
            )
        return results

    critic.__annotations__ = {
        "context": Context,
        "draft_art": Artifact[draft_type] | None,  # type: ignore[valid-type]
        "return": list[Linked[Artifact[review_type]] | Artifact[draft_type]] | None,  # type: ignore[valid-type]
    }
    critic_node = flow.node(
        critic,
        name=f"{name}:critic",
        inputs={"draft_art": active_draft},
        provenance=None,
    )
    review_port = critic_node.case(review_type).changed

    join_draft, join_review = flow.join(
        draft_port,
        review_port,
        key=lambda data: (
            getattr(data, loop.topic_field),
            getattr(data, loop.round_field),
        ),
    )

    async def rewrite(
        context: Context,
        draft_art: Artifact[Any] | None,
        review_art: Artifact[Any] | None,
    ) -> Artifact[Any] | None:
        del review_art
        if draft_art is None:
            return None
        topic_id = correlation_id_of(draft_art, loop.topic_field, owner=topic_type)
        if topic_id is None:
            return None
        stored = context.get(loop._draft_id(topic_id))
        if stored is None:
            return None
        status = getattr(stored.data, loop.status_field)
        round_ = getattr(stored.data, loop.round_field)
        if status == loop.accepted_status or round_ + 1 > loop.max_rounds:
            return None
        review = context.get(loop._review_id(stored.id, round_))
        if review is None:
            return None
        feedback = getattr(review.data, loop.review_feedback_field)
        improved = await loop.rewrite(context, stored, feedback)
        fields = improved.model_dump()
        fields.update(
            {
                loop.round_field: round_ + 1,
                loop.status_field: loop.draft_status,
                loop.topic_field: topic_id,
            }
        )
        return Artifact(stored.data.model_copy(update=fields), id=stored.id)

    rewrite.__annotations__ = {
        "context": Context,
        "draft_art": Artifact[draft_type] | None,  # type: ignore[valid-type]
        "review_art": Artifact[review_type] | None,  # type: ignore[valid-type]
        "return": Artifact[draft_type] | None,  # type: ignore[valid-type]
    }
    flow.node(
        rewrite,
        name=f"{name}:rewrite",
        inputs={"draft_art": join_draft, "review_art": join_review},
        provenance=None,
    )

    done_draft = draft_port.where(
        lambda d: (
            getattr(d, loop.status_field) == loop.accepted_status
            or getattr(d, loop.round_field) >= loop.max_rounds
        )
    )

    async def finalize(
        context: Context, draft_art: Artifact[Any] | None
    ) -> Linked[Artifact[Any]] | None:
        if draft_art is None:
            return None
        topic_id = correlation_id_of(draft_art, loop.topic_field, owner=topic_type)
        if topic_id is None:
            return None
        stored = context.get(loop._draft_id(topic_id))
        if stored is None:
            return None
        final_id = loop._final_id(topic_id)
        if context.get(final_id) is not None:
            return None
        status = getattr(stored.data, loop.status_field)
        round_ = getattr(stored.data, loop.round_field)
        if not (status == loop.accepted_status or round_ >= loop.max_rounds):
            return None
        final_data = await loop.finish(context, stored)
        if hasattr(final_data, loop.topic_field):
            final_data = final_data.model_copy(update={loop.topic_field: topic_id})
        return Linked(Artifact(final_data, id=final_id), links=(("based_on", stored),))

    finalize.__annotations__ = {
        "context": Context,
        "draft_art": Artifact[draft_type] | None,  # type: ignore[valid-type]
        "return": Linked[Artifact[final_type]] | None,  # type: ignore[valid-type]
    }
    final_node = flow.node(
        finalize,
        name=f"{name}:finalize",
        inputs={"draft_art": done_draft},
        provenance=None,
    )
    final_port = final_node.case(final_type)
    flow.output(final_port)
    return final_port


__all__ = ["ReflectionLoop", "add_reflection_loop"]
