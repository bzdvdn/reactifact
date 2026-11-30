"""Branch-case helpers: string or `Enum` keys with a stable label."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from enum import Enum
from typing import Any

Case = str | Enum


def case_label(case: Case) -> str:
    """The human/JSON label for a case: `.value` for an enum, else `str`."""
    if isinstance(case, Enum):
        return str(case.value)
    return str(case)


def case_matches(value: Any, case: Case) -> bool:
    """Whether a branch key result matches a case.

    Compares enum members directly and falls back to `.value`, so a key may
    return either `Domain.RAG` or `"rag"`.
    """
    if value == case:
        return True
    if isinstance(value, Enum):
        value = value.value
    if isinstance(case, Enum):
        case = case.value
    return bool(value == case)


def validate_cases(cases: Mapping[Case, Any]) -> None:
    """Reject a mix of several enum classes (or enum + string keys)."""
    enum_types = {type(case) for case in cases if isinstance(case, Enum)}
    if len(enum_types) > 1:
        names = ", ".join(sorted(item.__name__ for item in enum_types))
        raise ValueError(f"branch cases must use one Enum type, got: {names}")
    if enum_types and any(not isinstance(case, Enum) for case in cases):
        raise ValueError(
            "branch cases must be all strings or all members of one Enum; "
            "do not mix them"
        )


def resolve_default(default: Case | None, cases: Iterable[Case]) -> Case | None:
    """Normalize `default` to the matching case key (enum member or string)."""
    if default is None:
        return None
    for case in cases:
        if case == default or case_matches(default, case):
            return case
    raise ValueError(f"Pipeline.branch default {default!r} must name one of cases")


__all__ = ["Case", "case_label", "case_matches", "resolve_default", "validate_cases"]
