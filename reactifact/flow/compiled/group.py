"""Compiled scheduling group wrapping a single compiled node."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, cast

from ...artifacts import Artifact
from ...consume import Consume
from ...context import Context
from ...decisions import record_decision
from ...effects import Effects, current_effects
from ...events import Event, EventType
from ...patches import Patch
from .node import CompiledNode


class CompiledGroup:
    """Runtime scheduling unit for one compiled Flow node."""

    def __init__(
        self,
        node: CompiledNode,
        *,
        consumes: Sequence[Consume],
    ) -> None:
        self.name = node.name
        self.steps = cast(Any, [node])
        self.consumes = list(consumes)
        self.stage = ""
        node._effective_consumes = tuple(consumes)
        self.triggers = [
            trigger for consume in self.consumes for trigger in consume.to_triggers()
        ]
        self.priority = node.priority
        self.retry = node.retry
        self.timeout = node.timeout
        self.concurrency_limit = node.concurrency_limit
        self.capabilities = node.capabilities
        self.wakes = True
        self.fallback_step = None
        self.fallback_on: tuple[type[BaseException], ...] = ()
        self.fallback_skip: tuple[type[BaseException], ...] = ()
        self._explicit_wake = True
        self._gate_override = None
        self.tools = ()
        node._group = self

    def matching_triggers(
        self, event: Event, context: Context | None = None
    ) -> list[Any]:
        return [trigger for trigger in self.triggers if trigger.matches(event, context)]

    def matches(self, event: Event, context: Context | None = None) -> bool:
        if callable(self.wakes):
            if not self.wakes(event, context):
                return False
        elif not self.wakes:
            return False
        return bool(self.matching_triggers(event, context))

    def collect_inputs(self, context: Context) -> list[Artifact[Any]]:
        inputs: list[Artifact[Any]] = []
        seen: set[str] = set()
        for consume in self.consumes:
            for artifact in consume.collect(context):
                if artifact.id in seen:
                    continue
                seen.add(artifact.id)
                inputs.append(artifact)
        builder = context.resources.context_builder
        if builder is not None:
            inputs = builder.build(context, self, inputs)
        return inputs

    def collect_event_inputs(
        self, context: Context, event: Event
    ) -> list[Artifact[Any]]:
        """Event-scoped inputs actually resolved by the compiled node."""
        node = cast(Any, self.steps[0]) if self.steps else None
        if node is None or not hasattr(node, "collect_event_inputs"):
            return self.collect_inputs(context)
        return cast(list[Artifact[Any]], node.collect_event_inputs(context, event))

    @property
    def produces(self) -> tuple[Any, ...]:
        result: list[Any] = []
        for step in self.steps or ():
            for artifact_type in step.produces or ():
                if artifact_type not in result:
                    result.append(artifact_type)
        return tuple(result)

    def branch_unmatched(
        self, event: Event, context: Context | None
    ) -> tuple[str, Any] | None:
        return None

    def should_fallback(self, error: BaseException) -> bool:
        return False

    async def run_fallback(self, context: Context, event: Event | None) -> None:
        return None

    @property
    def wake_source(self) -> str:
        return "explicit" if self.consumes else "none"

    @property
    def on(self) -> tuple[Consume, ...]:
        return tuple(self.consumes)

    def _should_run(self, node: CompiledNode, event: Event, context: Context) -> bool:
        reads = node.gate_specs()
        if reads is None:
            return (
                context.get(event.artifact_id) is not None
                or event.type is EventType.ARTIFACT_DELETED
            )
        matched = any(
            trigger.matches(event, context)
            for consume in reads
            for trigger in consume.to_triggers()
        )
        required = [
            consume
            for consume in reads
            if getattr(consume, "required", True)
            and consume.artifact_type is not None
            and consume.artifact_type
            not in set(getattr(context.resources, "registered_types", ()))
        ]
        if not matched and required:
            record_decision(
                "skipped_gate",
                agent=self.name,
                step=node.name,
                reason="event_mismatch",
                event=event,
            )
            return False
        if event.type is not EventType.ARTIFACT_DELETED:
            for consume in required:
                if not consume.collect(context):
                    record_decision(
                        "skipped_gate",
                        agent=self.name,
                        step=node.name,
                        reason="missing_input",
                        event=event,
                    )
                    return False
        if (
            event.type is not EventType.ARTIFACT_DELETED
            and context.get(event.artifact_id) is None
        ):
            record_decision(
                "skipped_gate",
                agent=self.name,
                step=node.name,
                reason="stale_event",
                event=event,
            )
            return False
        return True

    async def run(self, event: Event, context: Context) -> Patch | None:
        node = cast(Any, cast(Any, self.steps)[0])
        if not self._should_run(node, event, context):
            return None
        slot = current_effects()
        if slot is None:
            slot = Effects(context)
            await node.execute(context, event, slot)
            return slot.to_patch()
        await node.execute(context, event, slot)
        return None

    async def execute(self, context: Context, event: Event | None = None) -> None:
        if event is None:
            return
        node = cast(Any, cast(Any, self.steps)[0])
        if not self._should_run(node, event, context):
            return
        slot = current_effects()
        if slot is None:
            slot = Effects(context)
        await node.execute(context, event, slot)
