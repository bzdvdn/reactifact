"""recipes — bounded conversation memory: pick the model that fits.

Long-running chat memory is just state (§27, §37): message artifacts
accumulate, and a summarizer condenses the ones falling out of the window.
The shapes are *not* interchangeable:

- `add_window_summarizer` — periodic checkpoints. Every `every` messages, snapshot
  the current window into a fresh summary artifact (one per round, all of them
  kept). This is a checkpoint recipe, not a bounded-window recipe: do not pair
  it with `add_window_pruner`, because deleting old messages makes the message count
  stop growing and the next checkpoint never arrives.
- `add_window_pruner` — delete messages older than `keep`, on its own. Useful when
  the app wants a bounded raw transcript and does not need summaries.
- `add_rolling_digest_summarizer` — one growing digest, and the right choice when the
  raw window must stay bounded. Once the conversation passes `trigger`
  messages, fold everything older than `window` into a single digest artifact
  that keeps accumulating (each fold rewrites it from the previous digest text
  plus the newly stale messages), deleting the folded messages itself. A
  separate `add_window_pruner` cannot do this: it deletes without folding first, so
  using it in place of this recipe loses content instead of condensing it.

All are typed `Flow` builders — mount them next to whatever else reacts to
the message type and wire the returned port or node handle onward.

Domain owns *how* to summarize (the `summarize` callback) and *what* the
summary/digest artifact looks like (`build`); the recipe only owns window
size, cadence/trigger, and idempotency bookkeeping — the same split as
`add_materialize_doc` owning provenance while the caller owns the document
factory.
"""

from __future__ import annotations

import types
from collections.abc import Awaitable, Callable, Sequence
from functools import reduce
from operator import or_
from typing import Any, TypeVar, Union, get_args, get_origin

from pydantic import BaseModel

from ..artifacts import Artifact
from ..context import Context
from ..flow import Deleted, Flow, FlowStage, NodeHandle, Port
from ..prompts import PromptTemplate
from ..provenance import RelationName
from ..resources import RuntimeResources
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


PortSource = Port[Any] | NodeHandle[Any]


def _source_ports(source: PortSource | Sequence[PortSource]) -> list[Port[Any]]:
    items = [source] if isinstance(source, (Port, NodeHandle)) else list(source)
    if not items:
        raise ValueError("source must name at least one port")
    if not all(isinstance(item, (Port, NodeHandle)) for item in items):
        raise TypeError("source must be a Port, NodeHandle or a sequence of them")
    return [item.created if isinstance(item, NodeHandle) else item for item in items]


def _union_parts(model: Any) -> tuple[type[Any], ...]:
    origin = get_origin(model)
    if origin in (types.UnionType, Union):
        out: list[type[Any]] = []
        for part in get_args(model):
            if part is not type(None):
                out.extend(_union_parts(part))
        return tuple(dict.fromkeys(out))
    if isinstance(model, type):
        return (model,)
    return ()


def _message_types_from_ports(ports: Sequence[Port[Any]]) -> tuple[type[Any], ...]:
    found: list[type[Any]] = []
    for port in ports:
        found.extend(_union_parts(port.base_model))
    return _message_types(found)


def _resolve_collect_types(
    source: PortSource | Sequence[PortSource],
    message_types: type[Any] | Sequence[type[Any]] | None,
) -> tuple[tuple[type[Any], ...], tuple[type[Any], ...]]:
    """Return ``(wake_types, collect_types)`` for a memory recipe."""
    wake_types = _message_types_from_ports(_source_ports(source))
    collect_types = (
        wake_types if message_types is None else _message_types(message_types)
    )
    return wake_types, collect_types


def _source_port(
    flow: Flow | FlowStage, source: PortSource | Sequence[PortSource]
) -> Any:
    ports = _source_ports(source)
    if len(ports) == 1:
        return ports[0]
    return flow.any_of(*ports)


def _source_annotation(message_types: Sequence[type[Any]]) -> Any:
    model: Any = (
        reduce(or_, message_types) if len(message_types) > 1 else message_types[0]
    )
    artifact: Any = Artifact
    return artifact[model] | None


def _deleted_result_annotation(message_types: Sequence[type[Any]]) -> Any:
    deleted_type: Any = Deleted
    deleted: list[Any] = [deleted_type[model] for model in message_types]
    item: Any = reduce(or_, deleted) if len(deleted) > 1 else deleted[0]
    list_type: Any = list
    return list_type[item] | None


def _digest_result_annotation(
    artifact_type: type[BaseModel], message_types: Sequence[type[Any]]
) -> Any:
    deleted_type: Any = Deleted
    deleted: list[Any] = [deleted_type[model] for model in message_types]
    deleted_item: Any = reduce(or_, deleted) if len(deleted) > 1 else deleted[0]
    artifact: Any = Artifact
    item: Any = artifact[artifact_type] | deleted_item
    list_type: Any = list
    return list_type[item] | None


def _artifact_annotation(artifact_type: type[BaseModel]) -> Any:
    artifact: Any = Artifact
    return artifact[artifact_type] | None


def add_window_summarizer(
    flow: Flow | FlowStage,
    *,
    source: PortSource | Sequence[PortSource],
    artifact_type: type[SummaryT],
    message_types: type[Any] | Sequence[type[Any]] | None = None,
    summarize: Callable[[RuntimeResources, str], Awaitable[str | None]],
    build: Callable[[int, str], SummaryT],
    window: int = 8,
    every: int = 4,
    render: Callable[[list[Artifact[MsgT]]], str] = _default_render,
    fallback: Callable[[str], str] = _default_fallback,
    order_key: Callable[[Artifact[MsgT]], Any] = lambda a: a.created_at,
    id_of: Callable[[int], str] = lambda round_no: f"summary:{round_no}",
    provenance: RelationName | str | bool | None = None,
    name: str = "window-summarizer",
) -> Port[SummaryT]:
    """Mount periodic window checkpoint summarization on a typed ``Flow``.

    Wakes on ``source`` port(s); every ``every`` messages it snapshots the
    latest ``window`` messages from ``message_types`` (default: types bound to
    ``source``) into a summary artifact keyed by ``id_of``.
    """
    if window < 1:
        raise ValueError("window must be >= 1")
    if every < 1:
        raise ValueError("every must be >= 1")
    if not (isinstance(artifact_type, type) and issubclass(artifact_type, BaseModel)):
        raise TypeError("artifact_type must be a BaseModel subclass")
    source_port = _source_port(flow, source)
    wake_types, collect_types = _resolve_collect_types(source, message_types)

    async def summarize_window(
        context: Context,
        source_art: Artifact[Any] | None,
    ) -> Artifact[Any] | None:
        del source_art
        messages = _collect_messages(context, collect_types)
        count = len(messages)
        round_no = count // every
        if round_no == 0:
            return None
        summary_id = id_of(round_no)
        if context.get(summary_id) is not None:
            return None
        recent = sorted(messages, key=order_key)[-window:]
        history = render(recent)
        text = await summarize(context.resources, history)
        if text is None:
            text = fallback(history)
        return Artifact(build(round_no, text), id=summary_id)

    summarize_window.__annotations__ = {
        "context": Context,
        "source_art": _source_annotation(wake_types),
        "return": _artifact_annotation(artifact_type),
    }
    node = flow.node(
        summarize_window,
        name=name,
        inputs={"source_art": source_port},
        provenance=provenance,
    )
    return node.case(artifact_type)


def add_window_pruner(
    flow: Flow | FlowStage,
    *,
    source: PortSource | Sequence[PortSource],
    message_types: type[Any] | Sequence[type[Any]] | None = None,
    keep: int = 8,
    order_key: Callable[[Artifact[MsgT]], Any] = lambda a: a.created_at,
    provenance: RelationName | str | bool | None = None,
    name: str = "window-pruner",
) -> NodeHandle[Any]:
    """Mount standalone pruning of ``message_types`` beyond ``keep``.

    Wakes on ``source``; ``message_types`` defaults to the types bound to
    ``source``.
    """
    if keep < 0:
        raise ValueError("keep must be >= 0")
    source_port = _source_port(flow, source)
    wake_types, collect_types = _resolve_collect_types(source, message_types)

    async def prune_window(
        context: Context,
        source_art: Artifact[Any] | None,
    ) -> list[Deleted[Any]] | None:
        del source_art
        messages = sorted(_collect_messages(context, collect_types), key=order_key)
        old = messages[: max(0, len(messages) - keep)]
        if not old:
            return None
        return [Deleted(message, reason="window-pruned") for message in old]

    prune_window.__annotations__ = {
        "context": Context,
        "source_art": _source_annotation(wake_types),
        "return": _deleted_result_annotation(collect_types),
    }
    return flow.node(
        prune_window,
        name=name,
        inputs={"source_art": source_port},
        provenance=provenance,
    )


def add_rolling_digest_summarizer(
    flow: Flow | FlowStage,
    *,
    source: PortSource | Sequence[PortSource],
    artifact_type: type[SummaryT],
    message_types: type[Any] | Sequence[type[Any]] | None = None,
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
    provenance: RelationName | str | bool | None = None,
    name: str = "rolling-digest",
) -> Port[SummaryT]:
    """Mount a growing digest fold + stale-message pruning on a typed ``Flow``.

    Wakes on ``source``; ``message_types`` selects the artifact types folded
    into the digest and pruned (default: types bound to ``source``).
    """
    if window < 0:
        raise ValueError("window must be >= 0")
    if trigger < 1:
        raise ValueError("trigger must be >= 1")
    if trigger < window:
        raise ValueError("trigger must be >= window")
    if not digest_id:
        raise ValueError("digest_id must be a non-empty string")
    if not (isinstance(artifact_type, type) and issubclass(artifact_type, BaseModel)):
        raise TypeError("artifact_type must be a BaseModel subclass")
    source_port = _source_port(flow, source)
    wake_types, collect_types = _resolve_collect_types(source, message_types)

    async def fold_digest(
        context: Context,
        source_art: Artifact[Any] | None,
    ) -> list[Any] | None:
        del source_art
        messages = sorted(_collect_messages(context, collect_types), key=order_key)
        if len(messages) <= trigger:
            return None
        stale = messages[: max(0, len(messages) - window)]
        if not stale:
            return None
        previous = context.get(digest_id)
        previous_text = digest_text(previous) if previous is not None else ""
        text = await summarize(context.resources, previous_text, stale)
        if text is None:
            text = fallback(previous_text, stale)
        return [
            Artifact(build(text), id=digest_id),
            *(Deleted(message, reason="digest-fold") for message in stale),
        ]

    fold_digest.__annotations__ = {
        "context": Context,
        "source_art": _source_annotation(wake_types),
        "return": _digest_result_annotation(artifact_type, collect_types),
    }
    node = flow.node(
        fold_digest,
        name=name,
        inputs={"source_art": source_port},
        provenance=provenance,
    )
    return node.case(artifact_type)


def llm_summarizer(
    system: str,
    *,
    attempts: int = 2,
    temperature: float | None = None,
    max_tokens: int | None = None,
    on_error: OnStructuredError | None = None,
) -> Callable[[RuntimeResources, str], Awaitable[str | None]]:
    """Builds an `add_window_summarizer(summarize=...)` callback from a system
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
    """Builds an `add_rolling_digest_summarizer(summarize=...)` callback.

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
    "add_rolling_digest_summarizer",
    "add_window_pruner",
    "add_window_summarizer",
    "llm_digest_summarizer",
    "llm_summarizer",
]
