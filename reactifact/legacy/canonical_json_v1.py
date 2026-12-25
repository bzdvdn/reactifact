"""Frozen pre-0.46 canonicalization: ``canonical-json-v1``.

DO NOT EDIT this module. It is the verifier for legacy approval hashes and
older receipts. If the canonical form ever needs to change, add a new versioned
module and register that new tag instead; keep this implementation and its
test vector unchanged forever.
"""

from __future__ import annotations

import json
from typing import Any

from pydantic import BaseModel

CANONICALIZATION_VERSION = "canonical-json-v1"


def _transient_fields(model: type[BaseModel]) -> set[str]:
    names = getattr(model, "transient_fields", ())
    return set(names) if names else set()


def canonical_json_v1(value: Any) -> str:
    """Canonical JSON v1 (sorted keys; UTF-8; pydantic models dumped)."""
    if isinstance(value, BaseModel):
        payload: Any = value.model_dump(
            mode="json", exclude=_transient_fields(type(value)) or None
        )
    else:
        payload = value
    return json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)


__all__ = ["CANONICALIZATION_VERSION", "canonical_json_v1"]
