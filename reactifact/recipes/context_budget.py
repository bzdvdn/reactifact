"""Token-aware context/memory compaction recipes.

`add_token_budget_compactor` is the token-budget sibling of
`add_rolling_digest_summarizer`: instead of a fixed message count, it keeps
the latest messages and a growing digest while their combined estimated token
cost exceeds `max_tokens`. The domain still owns the summarizer callback and
the digest artifact shape; this module owns measurement, budgeting and
idempotent digest/prune bookkeeping.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from typing import Any, TypeVar

from pydantic import BaseModel

from ..artifacts import Artifact
from ..context import Context
from ..context_builder import HeuristicTokenCounter, TokenCounter
from ..flow import Deleted, Flow, FlowStage, Port
from ..provenance import RelationName
from ..resources import RuntimeResources
from ..tools.loop.compaction import (
    TokenBudgetHistoryCompactor,
    history_tokens,
    message_tokens,
    truncate_to_tokens,
)
from .memory import (
    PortSource,
    _collect_messages,
    _default_digest_fallback,
    _default_digest_text,
    _default_render,
    _digest_result_annotation,
    _resolve_collect_types,
    _source_annotation,
    _source_port,
)

SummaryT = TypeVar("SummaryT", bound=BaseModel)


def add_token_budget_compactor(
    flow: Flow | FlowStage,
    *,
    source: PortSource | Sequence[PortSource],
    artifact_type: type[SummaryT],
    max_tokens: int,
    summarize: Callable[
        [RuntimeResources, str, list[Artifact[Any]]], Awaitable[str | None]
    ],
    build: Callable[[str], SummaryT],
    message_types: type[Any] | list[type[Any]] | tuple[type[Any], ...] | None = None,
    keep_recent: int = 1,
    token_counter: TokenCounter | None = None,
    render: Callable[[list[Artifact[Any]]], str] = _default_render,
    fallback: Callable[[str, list[Artifact[Any]]], str] = _default_digest_fallback,
    digest_text: Callable[[Artifact[SummaryT]], str] = _default_digest_text,
    order_key: Callable[[Artifact[Any]], Any] = lambda a: a.created_at,
    digest_id: str = "digest",
    provenance: RelationName | str | bool | None = None,
    name: str = "token-budget-compactor",
) -> Port[SummaryT]:
    """Fold old messages into a digest when estimated tokens exceed `max_tokens`.

    Wakes on `source`. Measures the previous digest text plus every collected
    message with `token_counter` (default `HeuristicTokenCounter`) and, when
    over budget, keeps the newest `keep_recent` messages raw (at least the
    newest one) and folds the older prefix into the digest artifact
    (`id=digest_id`) while deleting the folded messages. If the newest prefix
    already fits the budget the node is a no-op. `max_tokens` is a soft cap:
    the newest message is always kept even if it alone exceeds the budget.
    """
    if max_tokens < 1:
        raise ValueError("add_token_budget_compactor: max_tokens must be >= 1")
    if keep_recent < 0:
        raise ValueError("add_token_budget_compactor: keep_recent must be >= 0")
    if not digest_id:
        raise ValueError("add_token_budget_compactor: digest_id must be non-empty")
    if not (isinstance(artifact_type, type) and issubclass(artifact_type, BaseModel)):
        raise TypeError("add_token_budget_compactor: artifact_type must be a model")
    source_port = _source_port(flow, source)
    wake_types, collect_types = _resolve_collect_types(source, message_types)
    counter = token_counter or HeuristicTokenCounter()

    async def fold_budget(
        context: Context,
        source_art: Artifact[Any] | None,
    ) -> list[Any] | None:
        del source_art
        messages = sorted(_collect_messages(context, collect_types), key=order_key)
        if not messages:
            return None
        previous = context.get(digest_id)
        previous_text = digest_text(previous) if previous is not None else ""
        digest_cost = counter.count(previous_text) if previous_text else 0
        message_costs = [counter.count(render([message])) for message in messages]
        if digest_cost + sum(message_costs) <= max_tokens:
            return None
        keep_n = min(len(messages), max(keep_recent, 1))
        while keep_n > 1 and (digest_cost + sum(message_costs[-keep_n:]) > max_tokens):
            keep_n -= 1
        stale = messages[:-keep_n]
        if not stale:
            return None
        text = await summarize(context.resources, previous_text, stale)
        if text is None:
            text = fallback(previous_text, stale)
        return [
            Artifact(build(text), id=digest_id),
            *(Deleted(message, reason="token-budget-fold") for message in stale),
        ]

    fold_budget.__annotations__ = {
        "context": Context,
        "source_art": _source_annotation(wake_types),
        "return": _digest_result_annotation(artifact_type, collect_types),
    }
    node = flow.node(
        fold_budget,
        name=name,
        inputs={"source_art": source_port},
        provenance=provenance,
    )
    return node.case(artifact_type)


__all__ = [
    "HeuristicTokenCounter",
    "TokenBudgetHistoryCompactor",
    "TokenCounter",
    "add_token_budget_compactor",
    "history_tokens",
    "message_tokens",
    "truncate_to_tokens",
]
