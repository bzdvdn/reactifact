"""recipes — bounded conversation memory: pick the model that fits.

Long-running chat memory is just state (§27, §37): message artifacts
accumulate, and a summarizer condenses the ones falling out of the window.
The shapes are *not* interchangeable:

- `WindowSummarizer` — periodic checkpoints. Every `every` messages, snapshot
  the current window into a fresh summary artifact (one per round, all of them
  kept). This is a checkpoint recipe, not a bounded-window recipe: do not pair
  it with `WindowPruner`, because deleting old messages makes the message count
  stop growing and the next checkpoint never arrives.
- `WindowPruner` — delete messages older than `keep`, on its own. Useful when
  the app wants a bounded raw transcript and does not need summaries.
- `RollingDigestSummarizer` — one growing digest, and the right choice when the
  raw window must stay bounded. Once the conversation passes `trigger`
  messages, fold everything older than `window` into a single digest artifact
  that keeps accumulating (each fold rewrites it from the previous digest text
  plus the newly stale messages), deleting the folded messages itself. A
  separate `WindowPruner` cannot do this: it deletes without folding first, so
  using it in place of this recipe loses content instead of condensing it.

All are plain `Step`s — put them in a `Binding`'s `steps` list next to
whatever else reacts to the message type.

Domain owns *how* to summarize (the `summarize` callback) and *what* the
summary/digest artifact looks like (`build`); the recipe only owns window
size, cadence/trigger, and idempotency bookkeeping — the same split as
`materialize_doc` owning provenance while the caller owns the document
factory.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from typing import Any, Generic, TypeVar

from pydantic import BaseModel

from ..artifacts import Artifact
from ..consume import Consume
from ..context import Context
from ..prompts import PromptTemplate
from ..resources import RuntimeResources
from ..step import Drop, Emit, Step
from ..step.select import Select
from ..structured import OnStructuredError, llm_reply

MsgT = TypeVar("MsgT", bound=BaseModel)
SummaryT = TypeVar("SummaryT", bound=BaseModel)


def _message_types(
    message_type: type[Any] | Sequence[type[Any]],
) -> tuple[type[Any], ...]:
    """Normalizes a single message type or a sequence of them into a tuple."""
    types = (message_type,) if isinstance(message_type, type) else tuple(message_type)
    if not types:
        raise ValueError("message_type must name at least one artifact type")
    if not all(isinstance(t, type) and issubclass(t, BaseModel) for t in types):
        raise TypeError(
            "message_type must be a BaseModel subclass or a sequence of them"
        )
    return types


def _collect_messages(
    context: Context, message_types: Sequence[type[Any]]
) -> list[Artifact[Any]]:
    """Every artifact of the given types, de-duplicated by id.

    De-duplication matters when a caller passes both a marker base and one of
    its concrete types (`[ChatMessage, UserQuery]`): `list_artifacts` is
    subclass-aware, so the concrete artifact would otherwise appear twice.
    """
    seen: dict[str, Artifact[Any]] = {}
    for message_type in message_types:
        for artifact in context.list_artifacts(message_type):
            seen.setdefault(artifact.id, artifact)
    return list(seen.values())


def _default_render(messages: list[Artifact[Any]]) -> str:
    lines = []
    for a in messages:
        role = getattr(a.data, "role", None)
        text = getattr(a.data, "text", None)
        lines.append(
            f"{role}: {text}" if role is not None and text is not None else str(a.data)
        )
    return "\n".join(lines)


def _default_fallback(history: str) -> str:
    return f"(offline memory) {history[:140]}"


def _default_digest_fallback(previous: str, stale: list[Artifact[Any]]) -> str:
    return f"{previous}\n(offline memory) {_default_render(stale)[:140]}".strip()


def _default_digest_text(artifact: Artifact[Any]) -> str:
    return str(getattr(artifact.data, "text", artifact.data))


class WindowSummarizer(Step[SummaryT], Generic[MsgT, SummaryT]):
    """Condenses the recent window of `message_type` artifacts into a summary
    artifact every `every` messages (§27).

    `message_type` accepts a single type or a sequence of types (e.g. a
    `UserQuery`/`Answer` pair), merged and ordered by `order_key` before the
    window/round math runs — same shape `RollingDigestSummarizer` already
    supports.

    The summary id is derived from the message count, so re-running the same
    generation never produces a duplicate. Batched creation is handled: the
    latest completed round is produced even when several messages arrive in
    one generation (earlier missed rounds are not backfilled, because the
    historical window is no longer available).

    Keep this step away from `WindowPruner`: pruning makes the message count
    stop growing, so the checkpoint cadence stalls. Use
    `RollingDigestSummarizer` when the raw window must be bounded, or use
    `WindowPruner` alone when no summaries are needed.
    """

    def __init__(
        self,
        message_type: type[MsgT] | Sequence[type[MsgT]],
        artifact_type: type[SummaryT],
        *,
        summarize: Callable[[RuntimeResources, str], Awaitable[str | None]],
        build: Callable[[int, str], SummaryT],
        window: int = 8,
        every: int = 4,
        render: Callable[[list[Artifact[MsgT]]], str] = _default_render,
        fallback: Callable[[str], str] = _default_fallback,
        order_key: Callable[[Artifact[MsgT]], Any] = lambda a: a.created_at,
        id_of: Callable[[int], str] = lambda round_no: f"summary:{round_no}",
    ):
        if window < 1:
            raise ValueError("window must be >= 1")
        if every < 1:
            raise ValueError("every must be >= 1")
        super().__init__(artifact_type=artifact_type)
        self.message_types = _message_types(message_type)
        self.message_type = message_type
        self.summarize = summarize
        self.build = build
        self.window = window
        self.every = every
        self.render = render
        self.fallback = fallback
        self.order_key = order_key
        self.id_of = id_of

    async def run(self, context: Context) -> Emit | None:
        messages = _collect_messages(context, self.message_types)
        count = len(messages)
        round_no = count // self.every
        if round_no == 0:
            return None
        summary_id = self.id_of(round_no)
        # The id is derived from the message count, not from one trigger
        # artifact; Select.idempotent cannot gate on a count.
        if context.get(summary_id) is not None:
            return None  # this round's summary already exists (§42)
        recent = sorted(messages, key=self.order_key)[-self.window :]
        history = self.render(recent)
        text = await self.summarize(context.resources, history)
        if text is None:
            text = self.fallback(history)
        return Emit(self.build(round_no, text), id=summary_id)


class WindowPruner(Step[MsgT], Generic[MsgT]):
    """Deletes `message_type` artifacts older than `keep` (ordered by
    `order_key`, default `created_at`). Standalone-useful for bounding how
    many raw messages a context keeps.

    Do not pair it with `WindowSummarizer`: the summarizer's cadence is based
    on the message count, and pruning stops that count from growing. Use
    `RollingDigestSummarizer` when the window must be both bounded and
    summarized.

    `message_type` accepts a single type or a sequence of types (e.g. a
    `UserQuery`/`Answer` pair), so one window can bound a heterogeneous
    conversation.
    """

    def __init__(
        self,
        message_type: type[MsgT] | Sequence[type[MsgT]],
        *,
        keep: int = 8,
        order_key: Callable[[Artifact[MsgT]], Any] = lambda a: a.created_at,
    ):
        if keep < 0:
            raise ValueError("keep must be >= 0")
        message_types = _message_types(message_type)
        super().__init__(produces=(), deletes=message_types)
        self.message_types = message_types
        self.message_type = message_type
        self.keep = keep
        self.order_key = order_key

    async def run(self, context: Context) -> list[Drop] | None:
        messages = sorted(
            _collect_messages(context, self.message_types), key=self.order_key
        )
        # `max(0, ...)`: a plain negative slice bound wraps from the end in
        # Python (`messages[:-1]` means "all but the last"), which would prune
        # the wrong messages while the window hasn't filled up yet.
        old = messages[: max(0, len(messages) - self.keep)]
        if not old:
            return None
        return [Drop(message.id) for message in old]


class RollingDigestSummarizer(Step[SummaryT], Generic[MsgT, SummaryT]):
    """Folds everything older than `window` into one growing digest, once the
    conversation exceeds `trigger` messages (§27, §37).

    Different memory model from `WindowSummarizer`: that one snapshots the
    *current* window into a fresh artifact every `every` messages, keeping
    every past window around. This one keeps a single digest artifact that
    accumulates — each fold rewrites it from the previous digest text plus
    whatever just fell out of the window — and deletes the folded messages,
    so the window it manages stays raw and bounded without a separate
    `WindowPruner` (folding into the digest and deleting the source messages
    have to happen together, or the content is lost instead of condensed).

    `message_type` accepts a single type or a sequence of types (e.g. a
    `Question`/`FinalResponse` pair that aren't one model), merged and
    ordered by `order_key` before the window/trigger math runs.

    `summarize`/`fallback` receive the stale artifacts as a raw list, not a
    pre-rendered string — the recipe never flattens messages into text on
    your behalf. That's deliberate: a caller with an existing role/content
    prompt builder (or a two-type interleave that a `role`+`text` string
    can't represent) writes its own rendering inside `summarize` instead of
    round-tripping through this recipe's string format. `llm_digest_summarizer`
    below is the opt-in default renderer for callers who *do* want a plain
    text-in/text-out prompt.
    """

    def __init__(
        self,
        message_type: type[MsgT] | Sequence[type[MsgT]],
        artifact_type: type[SummaryT],
        *,
        summarize: Callable[
            [RuntimeResources, str, list[Artifact[MsgT]]], Awaitable[str | None]
        ],
        build: Callable[[str], SummaryT],
        window: int = 8,
        trigger: int = 12,
        fallback: Callable[[str, list[Artifact[MsgT]]], str] = _default_digest_fallback,
        digest_text: Callable[[Artifact[SummaryT]], str] = _default_digest_text,
        order_key: Callable[[Artifact[MsgT]], Any] = lambda a: a.created_at,
        digest_id: str = "digest",
        needs: (
            Select
            | Consume
            | type[BaseModel]
            | Sequence[Select | Consume | type[BaseModel]]
            | None
        ) = None,
        reads: (
            Select
            | Consume
            | type[BaseModel]
            | Sequence[Select | Consume | type[BaseModel]]
            | None
        ) = None,
    ):
        if window < 0:
            raise ValueError("window must be >= 0")
        if trigger < 1:
            raise ValueError("trigger must be >= 1")
        if trigger < window:
            raise ValueError("trigger must be >= window")
        if not digest_id:
            raise ValueError("digest_id must be a non-empty string")
        message_types = _message_types(message_type)
        if needs is not None and reads is not None:
            raise TypeError("Pass needs= or reads=, not both")
        resolved_needs = needs if needs is not None else reads
        super().__init__(
            artifact_type=artifact_type,
            deletes=message_types,
            needs=resolved_needs,
        )
        self.message_types = message_types
        self.message_type = message_type
        self.summarize = summarize
        self.build = build
        self.window = window
        self.trigger = trigger
        self.fallback = fallback
        self.digest_text = digest_text
        self.order_key = order_key
        self.digest_id = digest_id

    async def run(self, context: Context) -> list[Emit | Drop] | None:
        messages = sorted(
            _collect_messages(context, self.message_types), key=self.order_key
        )
        if len(messages) <= self.trigger:
            return None
        stale = messages[: max(0, len(messages) - self.window)]
        if not stale:
            return None
        previous = context.get(self.digest_id)
        previous_text = self.digest_text(previous) if previous is not None else ""
        text = await self.summarize(context.resources, previous_text, stale)
        if text is None:
            text = self.fallback(previous_text, stale)
        # `Emit` with an existing id refreshes it (§42/§43), so one instruction
        # covers both the first fold and every later one.
        return [
            Emit(self.build(text), id=self.digest_id),
            *(Drop(message.id) for message in stale),
        ]


def llm_summarizer(
    system: str,
    *,
    attempts: int = 2,
    temperature: float | None = None,
    max_tokens: int | None = None,
    on_error: OnStructuredError | None = None,
) -> Callable[[RuntimeResources, str], Awaitable[str | None]]:
    """Builds a `WindowSummarizer(summarize=...)` callback from a system
    prompt, via `llm_reply` — the common case, no custom schema class needed.
    """

    async def _summarize(resources: RuntimeResources, history: str) -> str | None:
        return await llm_reply(
            resources.llm,
            system=system,
            user=history,
            attempts=attempts,
            temperature=temperature,
            max_tokens=max_tokens,
            on_error=on_error,
        )

    return _summarize


def _prompt_text(prompt: str | PromptTemplate) -> str:
    return prompt.render() if isinstance(prompt, PromptTemplate) else prompt


def _fallback_digest(
    previous: str,
    history: str,
    max_chars: int | None,
) -> str | None:
    text = "\n".join(part for part in (previous, history) if part)
    if max_chars is not None and max_chars >= 0:
        text = text[-max_chars:] if max_chars else ""
    return text or None


def llm_digest_summarizer(
    system: str | PromptTemplate,
    *,
    user: str | PromptTemplate | None = None,
    render: Callable[[list[Artifact[Any]]], str] = _default_render,
    schema: type[BaseModel] | None = None,
    extract: Callable[[Any], str | None] = lambda value: getattr(value, "text", None),
    fallback: Callable[[str, str], str | None] | None = None,
    max_fallback_chars: int | None = 4000,
    empty_previous: str = "(empty)",
    attempts: int = 2,
    temperature: float | None = None,
    max_tokens: int | None = None,
    on_error: OnStructuredError | None = None,
) -> Callable[[RuntimeResources, str, list[Artifact[Any]]], Awaitable[str | None]]:
    """Builds a `RollingDigestSummarizer(summarize=...)` callback.

    The common case covers the whole "fold stale turns into a digest" loop:

    - `render(stale)` turns the old artifacts into text (pass
      `Transcript.render` to get typed role lines);
    - `system`/`user` are `str` or `PromptTemplate`; `user` receives
      `previous` and `history`, defaulting to the English section labels;
    - `schema=` switches to a structured call (e.g. a `{text: ...}` model);
      without it the helper uses `llm_reply` and expects plain text;
    - no LLM, provider error, a blank answer or an exception falls back to
      `previous + history`, truncated to `max_fallback_chars` (`None` keeps
      all, `0` returns `None`). Pass `fallback=` to override that.
    """
    fallback_fn = fallback or (
        lambda previous, history: _fallback_digest(
            previous, history, max_fallback_chars
        )
    )

    async def _summarize(
        resources: RuntimeResources, previous: str, stale: list[Artifact[Any]]
    ) -> str | None:
        history = render(stale)
        if not history:
            return fallback_fn(previous, "")
        fallback_text = fallback_fn(previous, history)
        if resources.llm is None:
            return fallback_text
        if user is None:
            user_text = (
                f"Previous memory:\n{previous}\n\nNew messages to fold in:\n{history}"
                if previous
                else history
            )
        elif isinstance(user, PromptTemplate):
            user_text = user.render(
                previous=previous or empty_previous,
                history=history,
            )
        else:
            user_text = user
        try:
            if schema is not None:
                body = await resources.llm.structured(
                    schema,
                    system=_prompt_text(system),
                    user=user_text,
                    attempts=attempts,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    on_error=on_error,
                )
                text = extract(body) if body is not None else None
            else:
                text = await llm_reply(
                    resources.llm,
                    system=_prompt_text(system),
                    user=user_text,
                    attempts=attempts,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    on_error=on_error,
                )
        except Exception as exc:  # noqa: BLE001 — digest failure is not fatal
            if on_error is not None:
                on_error("provider_error", exc)
            return fallback_text
        if text is None or not text.strip():
            return fallback_text
        return text.strip()

    return _summarize


__all__ = [
    "RollingDigestSummarizer",
    "WindowSummarizer",
    "WindowPruner",
    "llm_digest_summarizer",
    "llm_summarizer",
]
