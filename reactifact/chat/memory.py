"""Bounded multi-turn memory policy (`ChatMemory`)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel

from ..context_builder import TokenCounter
from ..resources import RuntimeResources


def _digest_build(
    summary_type: type[BaseModel], build: Callable[[str], BaseModel] | None
) -> Callable[[str], BaseModel]:
    """How `ChatMemory` turns digest text into the `summary_type` artifact.

    Uses the explicit `build` when given, else `summary_type(text=…)` if the
    model has a `text` field — otherwise it's a configuration error.
    """
    if build is not None:
        return build
    if "text" not in set(getattr(summary_type, "model_fields", {})):
        raise ValueError(
            f"{summary_type.__name__} has no `text` field; pass "
            "ChatMemory.build_summary"
        )

    def _build(text: str) -> BaseModel:
        return summary_type(text=text)

    return _build


#: The summarizer callback `ChatMemory.summarize` expects: the active
#: resources, the previous digest text, and the stale artifacts.
SummarizeFn = Callable[[RuntimeResources, str, list[Any]], Awaitable[str | None]]


@dataclass
class ChatMemory:
    """Bounded multi-turn memory policy for `Chat` (optional).

    Each field is independent; set at least one.

    - `keep`: raw `message_type` artifacts beyond the last N are pruned
      (`add_window_pruner`).
    - `summarize` + `summary_type`: instead of dropping the pruned messages,
      fold them into one growing digest (`add_rolling_digest_summarizer`) — the
      callback is `(resources, previous_digest_text, stale_artifacts) -> str | None`.
      `build_summary` builds the digest artifact from that text; it defaults to
      `summary_type(text=…)` when the model has a `text` field.
    - `compact_commits`: after each turn, `Context.compact(keep_commits=…)`
      bounds the commit log (the history, not the working artifacts). This is
      the safe choice when messages are correlated/typed rather than a plain
      role/text log (e.g. a `query_id`-linked user/assistant pair): it never
      removes an artifact, so it can't desync the transcript.

    `message_type` (needed for `keep`/`summarize`) is any model with
    `role`/`text`; for compaction-only it isn't needed at all, so
    `ChatMemory(compact_commits=…)` is a complete policy on its own.

    `message_types` (or a sequence passed as `message_type`) bounds a
    heterogeneous conversation — the natural `UserQuery`/`Answer` pair, or a
    marker base like `ChatMessage` whose concrete types inherit from it. The
    memory agent wakes on every listed type (and, for a marker base, on its
    subclasses), so one window covers the whole thread.

    `max_tokens` switches the summarizer from a fixed message count to the
    token-budget compactor (`add_token_budget_compactor`): the digest text plus
    the newest `keep` raw messages (default 1) must fit the estimated budget
    under `token_counter` (default `HeuristicTokenCounter`). It requires
    `summarize` + `summary_type`, like message-count summarization.
    """

    message_type: type[BaseModel] | Sequence[type[BaseModel]] | None = None
    message_types: Sequence[type[BaseModel]] | None = None
    keep: int | None = None
    summarize: SummarizeFn | None = None
    summary_type: type[BaseModel] | None = None
    build_summary: Callable[[str], BaseModel] | None = None
    digest_id: str = "digest"
    max_tokens: int | None = None
    token_counter: TokenCounter | None = None
    compact_commits: int | None = None

    def __post_init__(self) -> None:
        """Validate the policy at construction, not on the first chat turn."""
        if self.message_type is not None and self.message_types is not None:
            raise ValueError(
                "ChatMemory: pass message_type= or message_types=, not both"
            )
        if self.keep is not None and self.keep < 0:
            raise ValueError("ChatMemory.keep must be >= 0")
        if self.compact_commits is not None and self.compact_commits < 1:
            raise ValueError("ChatMemory.compact_commits must be >= 1")
        if not self.digest_id:
            raise ValueError("ChatMemory.digest_id must be a non-empty string")
        if self.max_tokens is not None and self.max_tokens < 1:
            raise ValueError("ChatMemory.max_tokens must be >= 1")
        if self.token_counter is not None and self.max_tokens is None:
            raise ValueError("ChatMemory.token_counter requires max_tokens")
        if self.max_tokens is not None and self.summarize is None:
            raise ValueError("ChatMemory.max_tokens requires summarize")
        message_types = self.resolved_message_types()
        if self.summarize is not None:
            if self.summary_type is None:
                raise ValueError(
                    "ChatMemory.summarize needs message_type and summary_type"
                )
            if not message_types:
                raise ValueError(
                    "ChatMemory.summarize needs message_type and summary_type"
                )
            _digest_build(self.summary_type, self.build_summary)
        elif self.keep is not None:
            if not message_types:
                raise ValueError("ChatMemory.keep needs message_type")
        elif self.summary_type is not None or self.build_summary is not None:
            raise ValueError("ChatMemory.summary_type/build_summary require summarize=")

    @classmethod
    def from_transcript(cls, transcript: Any, **kwargs: Any) -> ChatMemory:
        """Builds a policy bound to every type in a `Transcript`.

        `ChatMemory.from_transcript(transcript, keep=..., summarize=...,
        summary_type=...)` removes the hand-maintained `message_type=`
        duplication; `Transcript.types` is the source of truth.
        """
        return cls(message_types=tuple(transcript.types), **kwargs)

    def resolved_message_types(self) -> tuple[type[BaseModel], ...]:
        """The message types to bound, normalized from the two fields."""
        if self.message_types is not None:
            types = tuple(self.message_types)
        elif self.message_type is None:
            return ()
        elif isinstance(self.message_type, type):
            types = (self.message_type,)
        else:
            types = tuple(self.message_type)
        if not types:
            raise ValueError("message_type must name at least one artifact type")
        return types


__all__ = ["ChatMemory", "SummarizeFn"]
