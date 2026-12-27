"""Shared type-reference helpers for expectations.

Kept private so the public expectation API stays in the package facade.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Annotated, Any

from pydantic import BaseModel, BeforeValidator, WithJsonSchema

from ..types import TypeNotFoundError, resolve, type_id_of

if TYPE_CHECKING:
    from .models import AggregateExpectation, Expectation


def _artifact_type_name(value: str | type[BaseModel]) -> str:
    if isinstance(value, type):
        return value.__name__
    return value


def _artifact_type_matches(
    expected: str | type[BaseModel],
    expected_id: str,
    data: Any,
    *,
    actual_name: str = "",
    actual_id: str = "",
) -> bool:
    """Match one expectation's type reference without breaking legacy names."""
    if expected_id:
        if actual_id and actual_id == expected_id:
            return True
        try:
            resolved = resolve(expected_id)
        except TypeNotFoundError:
            return False
        return type(data) is resolved
    name = _artifact_type_name(expected)
    if name:
        return name == (actual_name or type(data).__name__)
    return True


#: A model class is accepted in Python code; manifests store the name/id strings.
ArtifactTypeField = Annotated[
    str | type[BaseModel],
    BeforeValidator(lambda value: value.__name__ if isinstance(value, type) else value),
    WithJsonSchema({"type": "string"}),
]


def _normalize_artifact_type_input(data: Any) -> Any:
    if not isinstance(data, Mapping):
        return data
    values = dict(data)
    raw = values.get("artifact_type", "")
    if isinstance(raw, type):
        if not issubclass(raw, BaseModel):
            raise ValueError(
                "artifact_type must be a pydantic BaseModel subclass or a string"
            )
        values["artifact_type"] = raw.__name__
        canonical = type_id_of(raw)
        explicit_id = str(values.get("artifact_type_id") or "").strip()
        if explicit_id and explicit_id != canonical:
            raise ValueError(
                f"artifact_type_id {explicit_id!r} conflicts with the canonical "
                f"type id {canonical!r} for {raw.__name__}"
            )
        values["artifact_type_id"] = canonical
    return values


def _canonical_expectation_payload(
    expectation: Expectation | AggregateExpectation,
) -> dict[str, Any]:
    """Digest payload preserving pre-0.47 manifest hashes for default fields."""
    payload = expectation.model_dump(mode="json")
    if payload.get("severity") == "warning":
        payload.pop("severity", None)
    if payload.get("warn_until") is None:
        payload.pop("warn_until", None)
    if not payload.get("owner"):
        payload.pop("owner", None)
    if not payload.get("artifact_type_id"):
        payload.pop("artifact_type_id", None)
    return payload
