"""Shared vector math for index backends."""

from __future__ import annotations

import math
from collections.abc import Callable
from typing import cast

_sumprod = cast(
    Callable[[list[float], list[float]], float] | None,
    getattr(math, "sumprod", None),
)


def _dot(left: list[float], right: list[float]) -> float:
    if _sumprod is not None:
        return float(_sumprod(left, right))
    return float(sum(a * b for a, b in zip(left, right, strict=True)))


def _vector_norm(vector: list[float]) -> float:
    """Euclidean norm of a vector."""
    return math.sqrt(_dot(vector, vector))


def cosine_similarity(left: list[float], right: list[float]) -> float:
    """Cosine similarity in `[-1, 1]`; zero vectors score `0.0`."""
    if len(left) != len(right):
        raise ValueError("cosine_similarity requires vectors of equal length")
    dot = _dot(left, right)
    left_norm = _vector_norm(left)
    right_norm = _vector_norm(right)
    if left_norm == 0.0 or right_norm == 0.0:
        return 0.0
    return dot / (left_norm * right_norm)


def clamp(value: float) -> float:
    """Clamp a similarity score into `[-1, 1]`."""
    return max(-1.0, min(1.0, value))


__all__ = ["clamp", "cosine_similarity"]
