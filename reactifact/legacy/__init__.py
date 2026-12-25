"""Frozen compatibility helpers for verifying older persisted evidence."""

from .canonical_json_v1 import CANONICALIZATION_VERSION, canonical_json_v1

__all__ = ["CANONICALIZATION_VERSION", "canonical_json_v1"]
