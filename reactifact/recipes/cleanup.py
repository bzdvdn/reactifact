"""recipes.cleanup — typed Flow builders that delete scratch artifacts (§24, §42).

Scratch artifacts are tied to a turn/thread by a correlation key and are no
longer needed once a terminal artifact exists. These builders mount one node
onto a Flow; each returns ``Deleted`` instructions and declares no produced
artifact models beyond the built-in deletion marker.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from functools import reduce
from operator import or_
from typing import Any, TypeVar

from pydantic import BaseModel

from ..artifacts import Artifact, ArtifactKey
from ..context import Context
from ..flow import Deleted, Flow, FlowStage, NodeHandle, Port

T = TypeVar("T", bound=BaseModel)


def _source_port(source: Port[T] | NodeHandle[T]) -> Port[T]:
    return source.created if isinstance(source, NodeHandle) else source


def _scope_value(data: Any, scope: Any) -> Any:
    if callable(scope):
        return scope(data)
    key_fn = getattr(scope, "key", None)
    if callable(key_fn):
        return key_fn(data)
    field = scope if isinstance(scope, str) else getattr(scope, "field", "")
    return getattr(data, field, None)


def _deleted_annotation(types: Sequence[type[BaseModel]]) -> Any:
    chosen = tuple(dict.fromkeys(types)) or (BaseModel,)
    deleted_type: Any = Deleted
    items = [deleted_type[model] for model in chosen]
    list_type: Any = list
    return list_type[reduce(or_, items)]


def _mount(
    flow: Flow | FlowStage,
    *,
    source: Port[T] | NodeHandle[T],
    terminal_model: type[BaseModel],
    deleted_types: Sequence[type[BaseModel]],
    name: str,
    body: Callable[[Context, Artifact[Any]], Any],
) -> NodeHandle[Any]:
    async def cleanup(context: Context, terminal: Artifact[Any]) -> Any:
        return body(context, terminal)

    cleanup.__annotations__ = {
        "context": Context,
        "terminal": Artifact[terminal_model],  # type: ignore[valid-type]
        "return": _deleted_annotation(deleted_types),
    }
    node = flow.node(
        cleanup,
        name=name,
        inputs={"terminal": _source_port(source)},
        provenance=None,
    )
    return node


def add_scoped_cleanup(
    flow: Flow | FlowStage,
    *,
    source: Port[T] | NodeHandle[T],
    scratch_types: Sequence[type[BaseModel]],
    scope: Any = "query_id",
    name: str = "cleanup",
) -> NodeHandle[Any]:
    """Delete every scratch artifact sharing the terminal's scope value."""
    if not scratch_types:
        raise ValueError("ScopedCleanup needs at least one scratch type")

    def body(context: Context, terminal: Artifact[Any]) -> list[Deleted[Any]] | None:
        key = _scope_value(terminal.data, scope)
        if key is None:
            return None
        return [
            Deleted(artifact, reason="scoped-cleanup")
            for artifact_type in scratch_types
            for artifact in context.list_artifacts(artifact_type)
            if artifact.id != terminal.id and _scope_value(artifact.data, scope) == key
        ] or None

    return _mount(
        flow,
        source=source,
        terminal_model=_terminal_model(source, scratch_types),
        deleted_types=scratch_types,
        name=name,
        body=body,
    )


def add_keyed_cleanup(
    flow: Flow | FlowStage,
    *,
    source: Port[T] | NodeHandle[T],
    scratch_keys: Sequence[ArtifactKey[Any]],
    name: str = "keyed-cleanup",
) -> NodeHandle[Any]:
    """Delete scratch artifacts addressed by stable ``ArtifactKey`` ids."""
    if not scratch_keys:
        raise ValueError("KeyedCleanup needs at least one scratch key")

    def body(context: Context, terminal: Artifact[Any]) -> list[Deleted[Any]] | None:
        drops: list[Deleted[Any]] = []
        for key in scratch_keys:
            artifact_id = key.from_artifact(terminal)
            if artifact_id is None or artifact_id == terminal.id:
                continue
            if context.get(artifact_id) is not None:
                drops.append(Deleted(artifact_id, reason="cleanup"))
        return drops or None

    return _mount(
        flow,
        source=source,
        terminal_model=_terminal_model(
            source, [key.artifact_type for key in scratch_keys]
        ),
        deleted_types=[key.artifact_type for key in scratch_keys],
        name=name,
        body=body,
    )


def add_cleanup_plan(
    flow: Flow | FlowStage,
    *,
    source: Port[T] | NodeHandle[T],
    scoped: Sequence[type[BaseModel]] = (),
    keyed: Sequence[ArtifactKey[Any]] = (),
    scope: Any = "query_id",
    name: str = "cleanup-plan",
) -> NodeHandle[Any]:
    """Combine scoped and keyed cleanup from one terminal trigger."""
    if not scoped and not keyed:
        raise ValueError("CleanupPlan needs scoped= or keyed= entries")

    def body(context: Context, terminal: Artifact[Any]) -> list[Deleted[Any]] | None:
        drops: list[Deleted[Any]] = []
        key = _scope_value(terminal.data, scope) if scoped else None
        if scoped and key is not None:
            for artifact_type in scoped:
                drops.extend(
                    Deleted(artifact, reason="scoped-cleanup")
                    for artifact in context.list_artifacts(artifact_type)
                    if artifact.id != terminal.id
                    and _scope_value(artifact.data, scope) == key
                )
        for scratch_key in keyed:
            artifact_id = scratch_key.from_artifact(terminal)
            if artifact_id is None or artifact_id == terminal.id:
                continue
            if context.get(artifact_id) is not None:
                drops.append(Deleted(artifact_id, reason="cleanup"))
        return drops or None

    deleted_types = [*scoped, *(key.artifact_type for key in keyed)]
    return _mount(
        flow,
        source=source,
        terminal_model=_terminal_model(source, deleted_types),
        deleted_types=deleted_types,
        name=name,
        body=body,
    )


def add_ephemeral_cleanup(
    flow: Flow | FlowStage,
    *,
    source: Port[T] | NodeHandle[T],
    correlation_of: Callable[[str], str | None],
    scratch_ids: Callable[[str], Sequence[str]],
    scratch_types: Sequence[type[BaseModel]] = (),
    name: str = "ephemeral-cleanup",
) -> NodeHandle[Any]:
    """Delete scratch ids derived from the terminal artifact id."""

    def body(context: Context, terminal: Artifact[Any]) -> list[Deleted[Any]] | None:
        correlation = correlation_of(terminal.id)
        if not correlation:
            return None
        return [
            Deleted(artifact_id, reason="cleanup")
            for artifact_id in scratch_ids(correlation)
            if context.get(artifact_id) is not None
        ] or None

    return _mount(
        flow,
        source=source,
        terminal_model=_terminal_model(source, scratch_types),
        deleted_types=scratch_types,
        name=name,
        body=body,
    )


def add_prefixed_cleanup(
    flow: Flow | FlowStage,
    *,
    source: Port[T] | NodeHandle[T],
    scratch_prefixes: Sequence[str],
    correlation_of: Callable[[str], str | None],
    scratch_types: Sequence[type[BaseModel]] = (),
    name: str = "prefixed-cleanup",
) -> NodeHandle[Any]:
    """Ephemeral cleanup for ids of the shape ``f"{prefix}:{key}"``."""
    return add_ephemeral_cleanup(
        flow,
        source=source,
        correlation_of=correlation_of,
        scratch_ids=lambda key: [f"{prefix}:{key}" for prefix in scratch_prefixes],
        scratch_types=scratch_types,
        name=name,
    )


def _terminal_model(
    source: Port[T] | NodeHandle[T],
    fallback: Sequence[type[BaseModel]],
) -> type[BaseModel]:
    model = _source_port(source).base_model
    if isinstance(model, type) and issubclass(model, BaseModel):
        return model
    return fallback[0] if fallback else BaseModel


__all__ = [
    "add_cleanup_plan",
    "add_ephemeral_cleanup",
    "add_keyed_cleanup",
    "add_prefixed_cleanup",
    "add_scoped_cleanup",
]
