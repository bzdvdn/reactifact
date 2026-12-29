"""Compiled node: parameter resolution, lifecycle metadata and execution."""

from __future__ import annotations

import inspect
import time
import types
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from typing import (
    Annotated,
    Any,
    Union,
    get_args,
    get_origin,
    get_type_hints,
)

from ...artifacts import Artifact
from ...consume import AmbiguousJoinError, Consume, CorrelatedConsume
from ...context import Context
from ...decisions import record_decision
from ...di import from_key_of, is_injected
from ...effects import Effects
from ...events import Event, EventType
from ...expectations import (
    AggregateExpectation,
    Expectation,
    ExpectationAction,
    ExpectationWaiver,
    QuarantineMarker,
)
from ...provenance import DERIVED_FROM, RelationRef
from ...runtime.context import (
    StepInvocation,
    record_produce_run,
    reset_step_context,
    reset_step_invocation,
    set_step_context,
    set_step_invocation,
)
from ...runtime.errors import MissingInputError, MissingResourceError
from ...tools.runlog import reset_current_produce, set_current_produce
from ..specs import SelectSpec
from .node_expectations import (
    evaluate_aggregate_expectations,
    evaluate_expectations,
    propagate_quarantine,
)
from .params import (
    _MISSING,
    _annotation_gated,
    _annotation_relation,
    _annotation_types,
    _ArtifactParam,
    _build_param_plan,
    _Call,
    _is_unscoped,
    _ParamPlan,
    _resolve_service_plan,
    _scope_matches,
    _scope_value,
)
from .results import apply_result
from .signature import (
    _normalize_provenance,
    _return_info,
)

_RESERVED_PARAMS = frozenset(
    {"call", "step_call", "trigger", "inputs", "effects", "self"}
)


class CompiledNode:
    """A typed Flow node executed directly by the event runtime."""

    def __init__(
        self,
        fn: Callable[..., Any],
        *,
        name: str,
        bindings: Mapping[str, Any] | None = None,
        priority: int | None = None,
        concurrency_limit: int | None = None,
        capabilities: Sequence[str] | None = None,
        retry: Any = None,
        timeout: float | None = None,
        scope: Any = None,
        provenance: RelationRef | bool | None = DERIVED_FROM,
        marker_base: str = "",
        expectations: Sequence[Expectation] = (),
        aggregate_expectations: Sequence[AggregateExpectation] = (),
        on_expectation_violation: ExpectationAction = ExpectationAction.BLOCK,
        quarantine_policy: str = "ignore",
        expectation_manifest_sha256: str = "",
        expectation_waivers: Sequence[ExpectationWaiver] = (),
    ) -> None:
        if inspect.isclass(fn):
            raise TypeError("Flow.node: pass a callable, not a class")
        try:
            self._hints = get_type_hints(fn, include_extras=True)
        except Exception as exc:  # noqa: BLE001
            raise TypeError(
                f"Flow.node: cannot resolve annotations for {fn!r}: {exc}"
            ) from exc
        self._signature = inspect.signature(fn)
        self._fn = fn
        self.name = name
        self.bindings = dict(bindings or {})
        self.priority = priority or 0
        self.concurrency_limit = concurrency_limit
        self.capabilities = tuple(capabilities or ())
        self.retry = retry
        self.timeout = timeout
        self.scope = scope
        raw_tools = getattr(fn, "_reactifact_tools", None)
        self._tool_registry = raw_tools if isinstance(raw_tools, dict) else None
        self.tools: tuple[Any, ...] = (
            tuple(raw_tools.values()) if isinstance(raw_tools, dict) else ()
        )
        self.scratch = False
        self._gate_override: tuple[Consume, ...] | None = None
        self._explicit_inputs = False
        self._func = fn
        self._param_relations: dict[str, str | None] = {}
        self._param_gated: dict[str, bool] = {}
        plans: list[_ParamPlan] = []
        for param_name, param in self._signature.parameters.items():
            if param_name in _RESERVED_PARAMS:
                raise TypeError(
                    f"Flow.node: parameter name {param_name!r} is reserved; "
                    "name the typed input explicitly (artifact type + parameter name)"
                )
            if param.kind in (
                inspect.Parameter.VAR_POSITIONAL,
                inspect.Parameter.VAR_KEYWORD,
            ):
                raise TypeError(
                    "Flow.node: node callables cannot use *args/**kwargs; "
                    "declare typed artifact/resource parameters explicitly"
                )
            annotation = self._hints.get(param_name, param.annotation)
            if annotation is inspect.Parameter.empty or annotation is Any:
                raise TypeError(
                    f"Flow.node: parameter {param_name!r} on {fn!r} needs "
                    "a type annotation (artifact or resource type)"
                )
            if annotation is Artifact:
                raise TypeError(
                    f"Flow.node: parameter {param_name!r} on {fn!r} uses bare "
                    "Artifact; annotate the artifact type as Artifact[Model]"
                )
            _base, metadata = (
                (get_args(annotation)[0], get_args(annotation)[1:])
                if get_origin(annotation) is Annotated
                else (annotation, ())
            )
            self._param_relations[param_name] = _annotation_relation(annotation)
            self._param_gated[param_name] = _annotation_gated(annotation)
            plans.append(_build_param_plan(param_name, annotation))

        return_annotation = self._hints.get("return", self._signature.return_annotation)
        if return_annotation is inspect.Signature.empty or return_annotation is Any:
            raise TypeError(
                f"Flow.node: {fn!r} needs a return annotation naming the "
                "artifact model(s) it produces (or Artifact/Human/Linked/Outbox)"
            )
        info = _return_info(return_annotation)
        if info is None or not info.produces:
            raise TypeError(
                f"Flow.node: {fn!r} must return a Pydantic artifact model "
                "(or tuple/list/optional of them, or Artifact[T], Linked[T], "
                "Human[Answer], Outbox[Payload])"
            )
        self._return_annotation = return_annotation
        self._return_info = info
        self.produces = info.produces
        self.deletes = info.deletes
        self.return_events = info.events
        self.artifact_type = self.produces[0] if self.produces else None
        self.human_answers = info.human_answers
        self._effective_consumes: tuple[Consume, ...] | None = None
        self._default_relation = _normalize_provenance(provenance)
        self._marker_base = marker_base
        self.expectations = tuple(expectations)
        self.aggregate_expectations = tuple(aggregate_expectations)
        self.on_expectation_violation = ExpectationAction(on_expectation_violation)
        if quarantine_policy not in {"ignore", "skip", "propagate"}:
            raise ValueError(
                "quarantine_policy must be 'ignore', 'skip' or 'propagate'"
            )
        self.quarantine_policy = quarantine_policy
        self.expectation_manifest_sha256 = expectation_manifest_sha256
        self.expectation_waivers = tuple(expectation_waivers)
        self._group: Any = None
        self.once = True
        self._param_plans: tuple[_ParamPlan, ...] = tuple(plans)
        self._artifact_plans: tuple[_ArtifactParam, ...] = tuple(
            plan.artifact for plan in self._param_plans if plan.artifact.types
        )
        self._wake_specs_cache: tuple[Consume, ...] | None = self._compute_wake_specs()
        self._selects: tuple[SelectSpec, ...] = self._derive_input_specs()

    def _derive_input_specs(self) -> tuple[SelectSpec, ...]:
        specs: list[SelectSpec] = []
        skipped = {"self", "call", "step_call", "context", "effects", "inputs"}
        for param_name, param in self._signature.parameters.items():
            if param_name in skipped:
                continue
            annotation = self._hints.get(param_name, param.annotation)
            unscoped = _is_unscoped(annotation)
            if get_origin(annotation) is Annotated:
                base = get_args(annotation)[0]
                if type(base).__name__ == "Latest":
                    continue
                annotation = base
            if from_key_of(annotation) is not None or is_injected(annotation):
                continue
            types_, is_collection, is_optional = _annotation_types(annotation)
            origin = get_origin(annotation)
            is_union = origin in (types.UnionType, Union)
            required = (
                not is_collection
                and not is_optional
                and not is_union
                and len(types_) == 1
            )
            for artifact_type in types_:
                specs.append(
                    SelectSpec(
                        artifact=artifact_type.__name__,
                        required=required,
                        collection=is_collection,
                        unscoped=unscoped,
                        gate_source="implicit",
                    )
                )
        return tuple(specs)

    def input_specs(self) -> tuple[SelectSpec, ...]:
        return self._selects

    def _compute_wake_specs(self) -> tuple[Consume, ...] | None:
        specs: list[Consume] = []
        skipped = {"self", "call", "step_call", "context", "effects", "inputs"}
        for param_name, param in self._signature.parameters.items():
            if param_name in skipped:
                continue
            annotation = self._hints.get(param_name, param.annotation)
            if from_key_of(annotation) is not None or is_injected(annotation):
                continue
            types_, is_collection, is_optional = _annotation_types(annotation)
            origin = get_origin(annotation)
            is_union = origin in (types.UnionType, Union)
            required = (
                not is_collection
                and not is_optional
                and not is_union
                and len(types_) == 1
            )
            for artifact_type in types_:
                specs.append(
                    Consume(
                        artifact_type,
                        required=required,
                        collection=is_collection,
                    )
                )
        return tuple(specs) or None

    def wake_specs(self) -> tuple[Consume, ...] | None:
        return self._wake_specs_cache

    def gate_specs(self) -> tuple[Consume, ...] | None:
        return self._wake_specs_cache

    def signature_text(self) -> str:
        reads = ", ".join(spec.artifact for spec in self._selects)
        produces = ", ".join(
            getattr(item, "__name__", str(item)) for item in self.produces
        )
        return f"{self.name}: {reads or '—'} -> {produces or '—'}"

    def _resolve_artifact_param(
        self,
        context: Context,
        event: Event,
        trigger: Artifact[Any] | None,
        join: CorrelatedConsume | None,
        plan: _ArtifactParam,
        *,
        missing_ok: bool = False,
    ) -> tuple[Any, list[Artifact[Any]]]:
        types_ = plan.types
        names = list(plan.names)
        if not types_:
            if missing_ok:
                return None, []
            raise MissingInputError(plan.name, names, [], step_name=self.name)
        scope = None if plan.unscoped else self.scope
        scope_value = _scope_value(scope, trigger)

        joined_map: dict[type, Artifact[Any]] = {}
        join_used = False
        if join is not None and trigger is not None:
            required = set(join.require)
            if any(t in required for t in types_):
                joined_map = join.group_for(context, join.key(trigger.data))
                if joined_map:
                    join_used = True

        candidates: list[Artifact[Any]] = []
        if join_used:
            for expected in types_:
                artifact = joined_map.get(expected)
                if artifact is not None and _scope_matches(
                    scope, scope_value, artifact
                ):
                    candidates.append(artifact)
        else:
            seen: set[str] = set()
            for expected in types_:
                for artifact in context.list_artifacts(expected):
                    if type(artifact.data) not in types_:
                        continue
                    if artifact.id in seen:
                        continue
                    if not _scope_matches(scope, scope_value, artifact):
                        continue
                    seen.add(artifact.id)
                    candidates.append(artifact)

        if plan.is_list:
            chosen = candidates
            if (
                trigger is not None
                and type(trigger.data) in types_
                and trigger.id not in {a.id for a in chosen}
                and _scope_matches(scope, scope_value, trigger)
            ):
                chosen.append(trigger)
            return (chosen if plan.handles else [a.data for a in chosen]), chosen

        chosen_artifact: Artifact[Any] | None = None
        if (
            trigger is not None
            and type(trigger.data) in types_
            and _scope_matches(scope, scope_value, trigger)
        ):
            chosen_artifact = trigger
        elif candidates:
            chosen_artifact = candidates[-1]
        if chosen_artifact is None:
            if plan.optional or missing_ok:
                return None, []
            raise MissingInputError(
                plan.name,
                names,
                [type(a.data).__name__ for a in context.list_artifacts()],
                step_name=self.name,
            )
        return (chosen_artifact if plan.handles else chosen_artifact.data), [
            chosen_artifact
        ]

    def _trigger_and_join(
        self,
        context: Context,
        event: Event,
    ) -> tuple[Artifact[Any] | None, CorrelatedConsume | None]:
        trigger = (
            context.get(event.artifact_id)
            if event.type is not EventType.ARTIFACT_DELETED
            else None
        )
        join: CorrelatedConsume | None = None
        group = getattr(self, "_group", None)
        if trigger is not None and group is not None:
            trigger_type = type(trigger.data)
            for consume in group.consumes or ():
                if (
                    isinstance(consume, CorrelatedConsume)
                    and trigger_type in consume.require
                ):
                    join = consume
                    break
        return trigger, join

    def collect_event_inputs(
        self,
        context: Context,
        event: Event,
    ) -> list[Artifact[Any]]:
        """Artifacts this node's typed parameters actually resolve for `event`.

        Used by the runtime for span/commit reads instead of collecting every
        historical artifact that matches a consume type. A scalar parameter
        reads the triggering artifact (or the latest matching one); a list
        parameter still reads every matching candidate.
        """
        trigger, join = self._trigger_and_join(context, event)
        out: list[Artifact[Any]] = []
        seen: set[str] = set()
        for plan in self._artifact_plans:
            try:
                _, resolved = self._resolve_artifact_param(
                    context,
                    event,
                    trigger,
                    join,
                    plan,
                    missing_ok=True,
                )
            except AmbiguousJoinError:
                # Surface the typed error during node execution so
                # isolate_errors/on_agent_error can handle it; read collection
                # must not abort before dispatch.
                continue
            for artifact in resolved:
                if artifact.id in seen:
                    continue
                seen.add(artifact.id)
                out.append(artifact)
        return out

    async def execute(
        self,
        context: Context,
        event: Event,
        effects: Effects,
    ) -> None:
        trigger, join = self._trigger_and_join(context, event)

        args: dict[str, Any] = {}
        call = _Call(trigger=trigger)
        for param_plan in self._param_plans:
            param_name = param_plan.name
            if param_plan.is_context:
                args[param_name] = context
                continue
            service = _resolve_service_plan(context, param_plan.service)
            if service is not _MISSING:
                args[param_name] = service
                continue
            missing = param_plan.missing_service_type
            if missing is not None:
                if param_plan.optional:
                    args[param_name] = None
                    continue
                raise MissingResourceError(param_name, missing, step_name=self.name)
            try:
                value, resolved = self._resolve_artifact_param(
                    context, event, trigger, join, param_plan.artifact
                )
            except AmbiguousJoinError as exc:
                from ...audit import context_hash
                from ...logging import current_context

                correlation = current_context()
                enriched = exc.with_context(
                    agent=self.name,
                    event_type=str(getattr(event.type, "value", event.type)),
                    event_artifact_id=event.artifact_id,
                    run_id=str(
                        correlation.get("run_id")
                        or getattr(context.resources, "run_id", "")
                        or ""
                    ),
                    generation=int(correlation.get("generation") or 0),
                    context_version=context.version,
                    context_sha256=context_hash(context),
                )
                record_decision(
                    "join_ambiguous",
                    agent=self.name,
                    step=self.name,
                    reason=str(enriched),
                    event=event,
                    detail={
                        "key": str(enriched.to_dict()["key"]),
                        "type": enriched.artifact_type,
                        "candidate_ids": ", ".join(enriched.candidate_ids),
                        "policy": enriched.policy,
                        "run_id": enriched.run_id,
                        "generation": str(enriched.generation),
                        "context_version": str(enriched.context_version or ""),
                        "context_sha256": enriched.context_sha256,
                    },
                )
                raise enriched from None
            args[param_name] = value
            if resolved:
                call.resolved_params[param_name] = resolved

        input_ids = {
            artifact.id
            for artifacts in call.resolved_params.values()
            for artifact in artifacts
        }
        input_markers = [
            marker_artifact
            for marker_artifact in context.list_artifacts(QuarantineMarker)
            if marker_artifact.data.artifact_id in input_ids
        ]
        if input_markers and self.quarantine_policy == "skip":
            record_decision(
                "skipped_quarantined",
                agent=self.name,
                step=self.name,
                reason="input artifact is quarantined",
                event=event,
                detail={
                    "marker_ids": ", ".join(artifact.id for artifact in input_markers),
                    "artifact_ids": ", ".join(
                        sorted(
                            {artifact.data.artifact_id for artifact in input_markers}
                        )
                    ),
                },
            )
            return

        invocation = StepInvocation(
            context=context,
            inputs=[
                artifact
                for artifacts in call.resolved_params.values()
                for artifact in artifacts
            ],
            event=event,
            trigger=trigger,
            resolved_params=call.resolved_params,
        )
        for waiver in self.expectation_waivers:
            waived = waiver.is_active()
            record_decision(
                "expectation_waived" if waived else "expectation_waiver_expired",
                agent=self.name,
                step=self.name,
                reason=waiver.reason,
                event=event,
                detail={
                    "waiver_id": waiver.id,
                    "expectation_id": waiver.expectation_id,
                    "consumer": waiver.consumer,
                    "actor": waiver.actor,
                    "status": waiver.status(),
                },
            )
        context_token = set_step_context(context)
        invocation_token = set_step_invocation(invocation)
        produce_token = set_current_produce(self.name)
        started_at = datetime.now(UTC)
        started = time.monotonic()
        before_operations = len(effects.operations)
        try:
            result = self._fn(**args)
            if inspect.isawaitable(result):
                result = await result
            apply_result(self, result, effects, call)
            if input_markers and self.quarantine_policy == "propagate":
                propagate_quarantine(self, effects, before_operations, input_markers)
            evaluate_expectations(self, context, effects, before_operations)
            evaluate_aggregate_expectations(self, context, effects, before_operations)
        finally:
            record_produce_run(
                self.name,
                max(0, len(effects.operations) - before_operations),
                (time.monotonic() - started) * 1000.0,
                started_at,
            )
            reset_current_produce(produce_token)
            reset_step_invocation(invocation_token)
            reset_step_context(context_token)
