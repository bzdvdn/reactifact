"""Correlation-scope helpers shared by Step and the runtime."""

from __future__ import annotations

import warnings
from typing import Any

from pydantic import BaseModel

from ...artifacts import Artifact
from ..annotations import Scope


def _scope_value(scope: Scope | str | None, trigger: Artifact[Any] | None) -> Any:
    """The correlation key carried by `trigger` (owner-typed artifacts use id)."""
    if scope is None or trigger is None:
        return None
    if isinstance(scope, str):
        return getattr(trigger.data, scope, None)
    if scope.owner is not None and isinstance(trigger.data, scope.owner):
        return trigger.id
    if scope.key is not None:
        return scope.key(trigger.data)
    return _scope_field_value(trigger.data, scope)


def _scope_field_value(data: BaseModel, scope: Scope) -> Any:
    value = getattr(data, scope.field, None)
    if value is not None:
        return value
    for alias in scope.aliases:
        value = getattr(data, alias, None)
        if value is not None:
            warnings.warn(
                f"Scope field {scope.field!r} is missing on "
                f"{type(data).__name__}; using alias {alias!r}",
                UserWarning,
                stacklevel=3,
            )
            return value
    return None


def _scope_matches(
    scope: Scope | str | None, value: Any, artifact: Artifact[Any]
) -> bool:
    """Whether `artifact` belongs to the scope `value`."""
    if scope is None or value is None:
        return True
    if isinstance(scope, Scope) and scope.owner is not None:
        if isinstance(artifact.data, scope.owner):
            return bool(artifact.id == value)
        return bool(_scope_field_value(artifact.data, scope) == value)
    if isinstance(scope, str):
        return bool(getattr(artifact.data, scope, None) == value)
    return bool(_scope_field_value(artifact.data, scope) == value)


__all__ = ["_scope_field_value", "_scope_matches", "_scope_value"]
