"""Token-aware history compaction for `ToolLoop`.

`ObservationStoreCompactor` (recipe) folds older tool messages by count;
`TokenBudgetHistoryCompactor` bounds the *whole* OpenAI-format transcript
(system/user/assistant/tool messages) by an estimated token budget. Tool-call
groups (an assistant message with `tool_calls` plus its tool responses) are
kept or dropped together so the provider never sees an orphaned tool message.

Inspectable helpers (`history_tokens`, `message_tokens`, `truncate_to_tokens`)
use the same `TokenCounter` protocol as `TokenBudgetContextBuilder`.
"""

from __future__ import annotations

import inspect
import json
from collections.abc import Awaitable, Callable, Sequence
from typing import Any

from ...context_builder import HeuristicTokenCounter, TokenCounter

SummarizeHistory = Callable[[str, str], str | Awaitable[str]]


def message_tokens(
    message: dict[str, Any],
    token_counter: TokenCounter | None = None,
) -> int:
    """Estimated token cost of one OpenAI-format message."""
    counter = token_counter or HeuristicTokenCounter()
    return counter.count(json.dumps(message, ensure_ascii=False, default=str))


def history_tokens(
    history: Sequence[dict[str, Any]],
    token_counter: TokenCounter | None = None,
) -> int:
    """Estimated token cost of a whole transcript."""
    counter = token_counter or HeuristicTokenCounter()
    return sum(
        counter.count(json.dumps(message, ensure_ascii=False, default=str))
        for message in history
    )


def truncate_to_tokens(
    text: str,
    max_tokens: int,
    token_counter: TokenCounter | None = None,
) -> str:
    """Longest prefix of `text` that fits `max_tokens` (plus an ellipsis marker).

    Binary search over the character prefix because `TokenCounter` only
    promises a monotonic estimate. `TokenCounter` implementations that count
    empty text as 0 are handled; at least one character is returned for a
    non-empty input when `max_tokens >= 1`.
    """
    counter = token_counter or HeuristicTokenCounter()
    if max_tokens <= 0 or not text:
        return ""
    if counter.count(text) <= max_tokens:
        return text
    low, high = 0, len(text)
    while low < high:
        mid = (low + high + 1) // 2
        if counter.count(text[:mid] + "…") <= max_tokens:
            low = mid
        else:
            high = mid - 1
    if low == 0:
        return ""
    return text[:low] + "…"


def _message_text(message: dict[str, Any]) -> str:
    content = message.get("content")
    return (
        content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
    )


def _group_messages(
    messages: Sequence[dict[str, Any]],
) -> list[list[dict[str, Any]]]:
    """Group assistant tool calls with their following tool messages."""
    groups: list[list[dict[str, Any]]] = []
    index = 0
    while index < len(messages):
        message = messages[index]
        if message.get("role") == "assistant" and message.get("tool_calls"):
            group = [message]
            index += 1
            while index < len(messages) and messages[index].get("role") == "tool":
                group.append(messages[index])
                index += 1
            groups.append(group)
            continue
        groups.append([message])
        index += 1
    return groups


class TokenBudgetHistoryCompactor:
    """`ToolLoop.compact_history` policy that bounds history by tokens.

    The newest `keep_recent` message groups are always preserved (at least one
    newest group, even if it alone exceeds `max_tokens` — a soft cap, like
    `TokenBudgetContextBuilder`). Older groups are replaced by a single summary
    message (`role=summary_role`, content prefixed with `summary_prefix`), so
    repeated rounds replace rather than accumulate the summary.

    `summarize(previous, transcript)` may be sync or async; without it the
    deterministic fallback keeps the compacted transcript truncated to
    `max_summary_tokens`. Call it as a `ToolLoop` hook:

    ```python
    compactor = TokenBudgetHistoryCompactor(max_tokens=3000)
    class BoundedLoop(ToolLoop):
        async def compact_history(self, history, observations, round_no):
            await compactor(history, observations, round_no)
    ```

    Or simply pass `history_max_tokens=3000` to `ToolLoop`, which wires this
    compactor into the base hook.
    """

    def __init__(
        self,
        *,
        max_tokens: int,
        token_counter: TokenCounter | None = None,
        summarize: SummarizeHistory | None = None,
        keep_recent: int = 1,
        max_summary_tokens: int | None = None,
        summary_role: str = "system",
        summary_prefix: str = "[compacted history] ",
        preserve_system: bool = True,
    ) -> None:
        if max_tokens < 1:
            raise ValueError("TokenBudgetHistoryCompactor: max_tokens must be >= 1")
        if keep_recent < 1:
            raise ValueError("TokenBudgetHistoryCompactor: keep_recent must be >= 1")
        if max_summary_tokens is not None and max_summary_tokens < 0:
            raise ValueError(
                "TokenBudgetHistoryCompactor: max_summary_tokens must be >= 0"
            )
        if not summary_prefix:
            raise ValueError("TokenBudgetHistoryCompactor: summary_prefix is required")
        self.max_tokens = max_tokens
        self.token_counter = token_counter or HeuristicTokenCounter()
        self.summarize = summarize
        self.keep_recent = keep_recent
        self.max_summary_tokens = (
            max_summary_tokens
            if max_summary_tokens is not None
            else max(32, max_tokens // 3)
        )
        self.summary_role = summary_role
        self.summary_prefix = summary_prefix
        self.preserve_system = preserve_system

    def measure(self, history: Sequence[dict[str, Any]]) -> int:
        """Estimated token count of `history` under this compactor's counter."""
        return history_tokens(history, self.token_counter)

    def _is_summary(self, message: dict[str, Any]) -> bool:
        return (
            message.get("role") == self.summary_role
            and isinstance(message.get("content"), str)
            and str(message["content"]).startswith(self.summary_prefix)
        )

    def _fallback_summary(self, previous: str, dropped: list[dict[str, Any]]) -> str:
        lines = [
            f"{message.get('role', '')}: {_message_text(message)}"
            for message in dropped
        ]
        parts = [part for part in (previous, "\n".join(lines)) if part]
        text = "\n".join(parts)
        if not dropped and previous:
            return previous
        note = f"({len(dropped)} earlier message(s) compacted)"
        return f"{note}\n{text}".strip()

    async def __call__(
        self,
        history: list[dict[str, Any]],
        observations: Sequence[Any] | None = None,
        round_no: int = 0,
    ) -> None:
        del observations, round_no
        counter = self.token_counter
        system_messages: list[dict[str, Any]] = []
        existing_summary = ""
        conversation: list[dict[str, Any]] = []
        for message in history:
            if (
                self.preserve_system
                and message.get("role") == "system"
                and not (self._is_summary(message))
            ):
                system_messages.append(message)
                continue
            if self._is_summary(message):
                existing_summary = str(message.get("content", ""))[
                    len(self.summary_prefix) :
                ]
                continue
            conversation.append(message)
        if not conversation:
            return

        groups = _group_messages(conversation)
        total_before = history_tokens(history, counter)
        if total_before <= self.max_tokens:
            return

        system_cost = sum(message_tokens(m, counter) for m in system_messages)
        reserve = counter.count(self.summary_prefix) + self.max_summary_tokens
        used = system_cost
        kept_reversed: list[list[dict[str, Any]]] = []
        for group in reversed(groups):
            group_cost = sum(message_tokens(m, counter) for m in group)
            must_keep = len(kept_reversed) < self.keep_recent
            if not must_keep and used + group_cost + reserve > self.max_tokens:
                break
            kept_reversed.append(group)
            used += group_cost
        kept_groups = list(reversed(kept_reversed))
        dropped = [
            message
            for group in groups[: len(groups) - len(kept_groups)]
            for message in group
        ]
        kept_messages = [message for group in kept_groups for message in group]

        if not dropped and not existing_summary:
            return

        dropped_text = "\n".join(
            f"{message.get('role', '')}: {_message_text(message)}"
            for message in dropped
        )
        summary_text = ""
        if self.summarize is not None and dropped:
            result = self.summarize(existing_summary, dropped_text)
            if inspect.isawaitable(result):
                result = await result
            summary_text = str(result) if result is not None else ""
        elif existing_summary:
            summary_text = existing_summary
        if not summary_text.strip():
            summary_text = self._fallback_summary(existing_summary, dropped)
        remaining = max(self.max_tokens - used, 0)
        cap = min(self.max_summary_tokens, max(remaining, 0))
        if cap > 0 and counter.count(summary_text) > cap:
            summary_text = truncate_to_tokens(summary_text, cap, counter)
        elif cap == 0:
            summary_text = ""

        rebuilt: list[dict[str, Any]] = list(system_messages)
        if summary_text:
            rebuilt.append(
                {
                    "role": self.summary_role,
                    "content": f"{self.summary_prefix}{summary_text}",
                }
            )
        rebuilt.extend(kept_messages)
        if len(rebuilt) == len(history) and all(
            left is right for left, right in zip(rebuilt, history, strict=False)
        ):
            return
        history[:] = rebuilt


__all__ = [
    "SummarizeHistory",
    "TokenBudgetHistoryCompactor",
    "history_tokens",
    "message_tokens",
    "truncate_to_tokens",
]
