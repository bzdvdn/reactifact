"""recipes — deterministic artifact status lifecycles on typed Flow (§67, §69)."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any, Generic, TypeVar, cast

from pydantic import BaseModel

from ..artifacts import Artifact
from ..context import Context
from ..flow import Flow, FlowStage, NodeHandle, Port, Updated

StatusT = TypeVar("StatusT", bound=BaseModel)
T = TypeVar("T", bound=BaseModel)


@dataclass(frozen=True)
class StatusState(Generic[StatusT]):
    """The scoped snapshot `next_status` decides from."""

    context: Context
    key: str
    target: Artifact[StatusT]
    inputs: tuple[Artifact[Any], ...] = ()
    status_field: str = "status"

    @property
    def status(self) -> str | None:
        value = getattr(self.target.data, self.status_field, None)
        return value if isinstance(value, str) else None

    def all(self, artifact_type: type[T]) -> list[Artifact[T]]:
        return [
            cast(Artifact[T], artifact)
            for artifact in self.inputs
            if isinstance(artifact.data, artifact_type)
        ]

    def any(self, artifact_type: type[Any]) -> bool:
        return any(isinstance(artifact.data, artifact_type) for artifact in self.inputs)

    def latest(self, artifact_type: type[T]) -> Artifact[T] | None:
        found = self.all(artifact_type)
        return found[-1] if found else None


NextStatus = Callable[[StatusState[Any]], str | None]
TransitionHook = Callable[[Context, str, str, str], None]


def add_status_transition(
    flow: Flow | FlowStage,
    *,
    source: Port[StatusT] | NodeHandle[StatusT],
    next_status: NextStatus,
    terminal: Iterable[str] = (),
    on_transition: TransitionHook | None = None,
    query_id_field: str = "query_id",
    status_field: str = "status",
    name: str = "status",
) -> Port[StatusT]:
    """Mount a deterministic status transition node and return its target port."""
    source_port = source.created if isinstance(source, NodeHandle) else source
    target_model = source_port.base_model
    terminal_set = frozenset(terminal)

    def owner_key(artifact: Artifact[Any]) -> str | None:
        data = artifact.data
        if isinstance(data, BaseModel):
            key = getattr(data, query_id_field, None)
            if isinstance(key, str):
                return key
        return artifact.id

    async def transition(
        context: Context,
        source_art: Artifact[Any] | None,
    ) -> Updated[Any] | None:
        if source_art is None:
            return None
        key = owner_key(source_art)
        if key is None:
            return None
        targets = [
            artifact
            for artifact in context.list_artifacts(target_model)
            if owner_key(artifact) == key
        ]
        if not targets:
            return None
        target = max(targets, key=lambda item: item.updated_at)
        inputs = tuple(
            artifact
            for artifact in context.list_artifacts()
            if owner_key(artifact) == key
        )
        state: StatusState[Any] = StatusState(
            context=context,
            key=key,
            target=target,
            inputs=inputs,
            status_field=status_field,
        )
        current = state.status
        if current in terminal_set:
            return None
        expected = next_status(state)
        if expected is None or expected == current:
            return None
        if on_transition is not None:
            on_transition(context, key, str(current), expected)
        updated = target.data.model_copy(update={status_field: expected})
        return Updated(updated, id=target.id)

    transition.__annotations__ = {
        "context": Context,
        "source_art": Artifact[target_model],  # type: ignore[valid-type]
        "return": Updated[target_model] | None,  # type: ignore[valid-type]
    }
    node = flow.node(
        transition,
        name=name,
        inputs={"source_art": source_port},
        provenance=None,
    )
    return node.case(target_model)


__all__ = ["NextStatus", "StatusState", "TransitionHook", "add_status_transition"]
