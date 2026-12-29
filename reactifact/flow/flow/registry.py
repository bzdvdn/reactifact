"""Flow type registry and deletion event vocabulary."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Generic, TypeVar

from pydantic import BaseModel

from ...types import type_id_of

T = TypeVar("T")
U = TypeVar("U", bound=BaseModel)


class DeletionEvent(Generic[T]):
    """Typed deletion notification carrying identity, not payload."""

    def __init__(
        self,
        artifact_id: str,
        *,
        artifact_type: str = "",
        version: int = 0,
        reason: str = "",
    ) -> None:
        self.artifact_id = artifact_id
        self.artifact_type = artifact_type
        self.version = version
        self.reason = reason

    def __repr__(self) -> str:
        return (
            f"DeletionEvent({self.artifact_id!r}, version={self.version}, "
            f"reason={self.reason!r})"
        )


@dataclass(frozen=True)
class TypeInfo:
    model: type[BaseModel]
    name: str
    type_id: str


class TypeRegistry:
    """Per-flow registry of artifact models used by nodes and ports."""

    def __init__(self) -> None:
        self._by_model: dict[type[BaseModel], TypeInfo] = {}

    def register(
        self,
        model: type[U],
        *,
        name: str | None = None,
        type_id: str | None = None,
    ) -> type[U]:
        if not isinstance(model, type) or not issubclass(model, BaseModel):
            raise TypeError(f"flow type must be a pydantic model, got {model!r}")
        existing = self._by_model.get(model)
        if existing is None:
            self._by_model[model] = TypeInfo(
                model=model,
                name=name or model.__name__,
                type_id=type_id or str(type_id_of(model)),
            )
        elif name is not None and existing.name != name:
            self._by_model[model] = replace(existing, name=name)
        return model

    def get(self, model: type[BaseModel]) -> TypeInfo | None:
        return self._by_model.get(model)

    def models(self) -> tuple[type[BaseModel], ...]:
        return tuple(self._by_model)

    def descriptions(self) -> tuple[TypeInfo, ...]:
        return tuple(self._by_model.values())
