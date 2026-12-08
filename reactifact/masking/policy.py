"""Policy: what to do with a detected kind, and overlap resolution."""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal

from .errors import MaskingError
from .placeholders import Detector, Span, strip_placeholders

MaskAction = Literal["allow", "mask", "block"]


@dataclass(frozen=True)
class MaskEvent:
    """What one call masked, for audit. Never contains a value."""

    action: Literal["mask"] = "mask"
    scope_hash: str = ""
    counts: Mapping[str, int] = field(default_factory=dict)
    unknown_placeholders: int = 0
    repaired_placeholders: int = 0


@dataclass(frozen=True)
class MaskingPolicy:
    """What to do with a detected kind, and which roles to mask.

    `default` applies to every kind not in `actions`. `system` is excluded by
    default: instruction prompts often contain placeholder examples, and
    masking them would corrupt the prompt. A limit breach always raises
    (`MaskLimitExceeded`), so nothing is ever partially masked by accident.
    """

    default: MaskAction = "mask"
    actions: Mapping[str, MaskAction] = field(default_factory=dict)
    roles: frozenset[str] = frozenset({"user", "assistant", "tool"})
    max_placeholders: int = 50_000

    def action_for(self, kind: str) -> MaskAction:
        return self.actions.get(kind, self.default)


def resolve_spans(spans: Sequence[tuple[Span, str]]) -> list[tuple[Span, str]]:
    """Longest match wins, then earliest; overlaps are dropped."""
    ordered = sorted(
        spans, key=lambda item: (-(item[0].end - item[0].start), item[0].start)
    )
    accepted: list[tuple[Span, str]] = []
    starts: list[int] = []
    for item in ordered:
        span = item[0]
        index = bisect_right(starts, span.start)
        if index and accepted[index - 1][0].end > span.start:
            continue
        if index < len(accepted) and span.end > accepted[index][0].start:
            continue
        accepted.insert(index, item)
        starts.insert(index, span.start)
    return accepted


def verify_masked(
    masked: str,
    detectors: Sequence[Detector],
    policy: MaskingPolicy,
) -> None:
    """Re-scan masked text (placeholders blanked) and fail on a leftover span."""
    stripped = strip_placeholders(masked)
    for detector in detectors:
        for span in detector.find(stripped):
            if policy.action_for(span.kind) != "allow":
                raise MaskingError(
                    f"detector {detector.name!r} still matches after masking "
                    f"(kind {span.kind!r})"
                )


__all__ = [
    "MaskAction",
    "MaskEvent",
    "MaskingPolicy",
    "resolve_spans",
    "verify_masked",
]
