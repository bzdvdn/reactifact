"""Native compiled-Flow scheduler.

This module compiles a ``Flow`` into lightweight scheduling units that are
executed by the event runtime. A compiled node resolves its typed parameters
directly from the triggering artifact and the ``Context``, calls the user
callable, and writes typed results into the runtime's effect slot.
"""

from __future__ import annotations

import hashlib
import inspect
import json
import time
import types
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import (
    Annotated,
    Any,
    TypeGuard,
    Union,
    cast,
    get_args,
    get_origin,
    get_type_hints,
)

from pydantic import BaseModel

from ..artifacts import Artifact
from ..consume import AmbiguousJoinError, Consume, CorrelatedConsume
from ..context import Context
from ..decisions import record_decision
from ..di import from_key_of, is_injected
from ..di import is_optional as _annotation_is_optional
from ..di import strip_annotated as _strip_annotated_di
from ..effects import Effects, current_effects
from ..events import Event, EventType
from ..expectations import (
    AggregateExpectation,
    Expectation,
    ExpectationAction,
    ExpectationManifest,
    ExpectationStageAck,
    ExpectationViolation,
    ExpectationWaiver,
    ExpectationWaiverPolicy,
    QuarantineMarker,
    build_expectation_manifest,
    evaluate_aggregate_expectation,
    evaluate_expectation,
    stage_ack_matches,
)
from ..interaction import Progress
from ..interrupt import PendingAction, PendingQuestion
from ..invocation import Invocation, current_invocation
from ..patches import Create, Patch
from ..patches import Update as UpdatePatch
from ..provenance import (
    DERIVED_FROM,
    RelationName,
    RelationRef,
    RelationSpec,
    is_known_relation,
    relation_name,
)
from ..request import CurrentRequest, current_request
from ..runtime.context import (
    StepInvocation,
    record_produce_run,
    reset_step_context,
    reset_step_invocation,
    set_step_context,
    set_step_invocation,
)
from ..runtime.errors import MissingInputError, MissingResourceError
from ..tools.runlog import reset_current_produce, set_current_produce
from ..types import type_id_of
from .annotations import Unscoped
from .primitives import Deleted, Deletion, Human, Linked, Outbox, Updated
from .specs import SelectSpec

_HUMAN_NOTES_KEY = "__reactifact_human__"
_RESERVED_PARAMS = frozenset(
    {"call", "step_call", "trigger", "inputs", "effects", "self"}
)
_MISSING = object()


@dataclass(frozen=True)
class _ReturnInfo:
    produces: tuple[type[BaseModel], ...]
    human_answers: tuple[type[BaseModel], ...]
    deletes: tuple[type[BaseModel], ...] = ()
    #: Lifecycle event each produced/deleted type emits during a run.
    events: tuple[tuple[type[BaseModel], EventType], ...] = ()


def _is_model_type(value: object) -> TypeGuard[type[BaseModel]]:
    return isinstance(value, type) and issubclass(value, BaseModel)


def _unwrap_annotation(annotation: object) -> object:
    while get_origin(annotation) is Annotated:
        annotation = get_args(annotation)[0]
    return annotation


def _generic_arg(annotation: object, wrapper: object) -> object:
    base = _unwrap_annotation(annotation)
    if get_origin(base) is wrapper:
        args = get_args(base)
        return args[0] if args else None
    return None


def _return_info(annotation: object) -> _ReturnInfo | None:
    if annotation in (inspect.Signature.empty, Any, type(None)):
        return None
    origin = get_origin(annotation)
    if origin is Annotated:
        return _return_info(get_args(annotation)[0])
    if origin in (types.UnionType, Union):
        produces: list[type[BaseModel]] = []
        humans: list[type[BaseModel]] = []
        deletes: list[type[BaseModel]] = []
        events: list[tuple[type[BaseModel], EventType]] = []
        for part in get_args(annotation):
            if part is type(None):
                continue
            nested = _return_info(part)
            if nested is None:
                return None
            produces.extend(nested.produces)
            humans.extend(nested.human_answers)
            deletes.extend(nested.deletes)
            events.extend(nested.events)
        return (
            _ReturnInfo(
                tuple(dict.fromkeys(produces)),
                tuple(dict.fromkeys(humans)),
                tuple(dict.fromkeys(deletes)),
                tuple(dict.fromkeys(events)),
            )
            or None
        )
    if origin in (list, tuple, set, frozenset):
        produces = []
        humans = []
        deletes = []
        events = []
        for part in get_args(annotation):
            if part is Ellipsis:
                continue
            nested = _return_info(part)
            if nested is None:
                return None
            produces.extend(nested.produces)
            humans.extend(nested.human_answers)
            deletes.extend(nested.deletes)
            events.extend(nested.events)
        return (
            _ReturnInfo(
                tuple(dict.fromkeys(produces)),
                tuple(dict.fromkeys(humans)),
                tuple(dict.fromkeys(deletes)),
                tuple(dict.fromkeys(events)),
            )
            or None
        )
    if origin is Artifact:
        args = get_args(annotation)
        arg = args[0] if len(args) == 1 else None
        if not _is_model_type(arg):
            return None
        return _ReturnInfo((arg,), (), (), ((arg, EventType.ARTIFACT_CREATED),))
    if origin is Linked:
        args = get_args(annotation)
        return _return_info(args[0]) if len(args) == 1 else None
    if origin is Human:
        args = get_args(annotation)
        arg = args[0] if len(args) == 1 else None
        if not _is_model_type(arg):
            return None
        return _ReturnInfo(
            (PendingQuestion,),
            (arg,),
            (),
            ((PendingQuestion, EventType.ARTIFACT_CREATED),),
        )
    if origin is Updated:
        args = get_args(annotation)
        arg = args[0] if len(args) == 1 else None
        if not _is_model_type(arg):
            return None
        return _ReturnInfo((arg,), (), (), ((arg, EventType.ARTIFACT_UPDATED),))
    if origin is Deleted:
        args = get_args(annotation)
        arg = args[0] if len(args) == 1 else None
        if not _is_model_type(arg):
            return None
        return _ReturnInfo(
            (Deletion,),
            (),
            (arg,),
            (
                (Deletion, EventType.ARTIFACT_CREATED),
                (arg, EventType.ARTIFACT_DELETED),
            ),
        )
    if origin is Outbox:
        args = get_args(annotation)
        arg = args[0] if len(args) == 1 else None
        if not _is_model_type(arg):
            return None
        return _ReturnInfo(
            (PendingAction,),
            (),
            (),
            ((PendingAction, EventType.ARTIFACT_CREATED),),
        )
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return _ReturnInfo(
            (annotation,), (), (), ((annotation, EventType.ARTIFACT_CREATED),)
        )
    return None


def _human_answer_type(result: Human[Any], annotation: object) -> type[BaseModel]:
    candidates: list[object] = [getattr(result, "__orig_class__", None), annotation]
    base = _unwrap_annotation(annotation)
    if get_origin(base) in (types.UnionType, Union):
        candidates.extend(part for part in get_args(base) if part is not type(None))
    for candidate in candidates:
        inner = _generic_arg(candidate, Human)
        if _is_model_type(inner):
            return inner
    raise TypeError(
        "Flow.node: Human requests need a typed answer model; annotate the "
        "node return as -> Human[Answer] or instantiate Human[Answer](...)"
    )


def _result_annotation_parts(annotation: object, count: int) -> list[object]:
    base = _unwrap_annotation(annotation)
    origin = get_origin(base)
    if origin in (tuple, list):
        args = get_args(base)
        if len(args) == 2 and args[1] is Ellipsis:
            return [args[0]] * count
        if len(args) == count:
            return list(args)
    return [None] * count


def _normalize_link_relation(relation: object) -> str:
    if isinstance(relation, (RelationName, RelationSpec)):
        name = relation_name(relation)
        if name:
            return name
    if isinstance(relation, str) and relation:
        return relation
    raise TypeError(
        "Linked.links entries need a non-empty RelationName, RelationSpec or "
        f"string as relation, got {relation!r}"
    )


def _link_target_id(target: object) -> str:
    if isinstance(target, str) and target:
        return target
    value = getattr(target, "id", None)
    if isinstance(value, str) and value:
        return value
    raise TypeError(
        "Linked.links targets must be artifact handles/ids, got "
        f"{type(target).__name__}"
    )


def _normalize_provenance(
    value: RelationRef | bool | None,
) -> str | None:
    if value is None or value is False:
        return None
    if value is True:
        return str(DERIVED_FROM)
    if isinstance(value, (RelationName, RelationSpec)):
        return relation_name(value)
    if isinstance(value, str):
        if not value:
            raise TypeError("Flow.node provenance= must be non-empty")
        return value
    raise TypeError("Flow.node provenance= must be a RelationRef, bool or None")


def _strip_annotated(annotation: Any) -> Any:
    return _strip_annotated_di(annotation)


def _is_optional(annotation: Any) -> bool:
    return _annotation_is_optional(annotation)


def _annotation_types(annotation: Any) -> tuple[list[type], bool, bool]:
    optional = False
    if annotation is inspect.Parameter.empty:
        return [], False, False
    if from_key_of(annotation) is not None or is_injected(annotation):
        return [], False, False
    origin = get_origin(annotation)
    if origin is Annotated:
        return _annotation_types(get_args(annotation)[0])
    if origin is list:
        args = get_args(annotation)
        inner = args[0] if args else Any
        types_, _, _ = _annotation_types(inner)
        return types_, True, False
    if origin in (types.UnionType, Union):
        union_args = [a for a in get_args(annotation) if a is not type(None)]
        optional = len(union_args) != len(get_args(annotation))
        found: list[type] = []
        for arg in union_args:
            sub, _, _ = _annotation_types(arg)
            found.extend(sub)
        return found, False, optional or not union_args
    if origin is Artifact:
        args = get_args(annotation)
        return _annotation_types(args[0] if args else Any)
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return [annotation], False, False
    return [], False, optional


def _handles_shape(annotation: Any) -> tuple[list[type], bool, bool] | None:
    annotation = _strip_annotated(annotation)
    origin = get_origin(annotation)
    if origin is Artifact:
        return _annotation_types(annotation)
    if origin is list:
        args = get_args(annotation)
        if args and get_origin(args[0]) is Artifact:
            return _annotation_types(annotation)
    if origin in (types.UnionType, Union):
        args = get_args(annotation)
        members = [arg for arg in args if arg is not type(None)]
        optional = len(members) != len(args)
        if len(members) == 1:
            inner = _handles_shape(members[0])
            if inner is not None:
                types_, is_list, inner_optional = inner
                return types_, is_list, optional or inner_optional
    return None


def _is_unscoped(annotation: Any) -> bool:
    if get_origin(annotation) is not Annotated:
        return False
    for meta in get_args(annotation)[1:]:
        if isinstance(meta, Unscoped):
            return True
        if getattr(meta, "cross_turn", False):
            return True
    return False


def _scope_field_value(data: BaseModel, scope: Any) -> Any:
    value = getattr(data, getattr(scope, "field", ""), None)
    if value is not None:
        return value
    for alias in getattr(scope, "aliases", ()):
        value = getattr(data, alias, None)
        if value is not None:
            return value
    return None


def _scope_value(scope: Any, trigger: Artifact[Any] | None) -> Any:
    if scope is None or trigger is None:
        return None
    if isinstance(scope, str):
        return getattr(trigger.data, scope, None)
    owner = getattr(scope, "owner", None)
    if owner is not None and isinstance(trigger.data, owner):
        return trigger.id
    key = getattr(scope, "key", None)
    if key is not None:
        return key(trigger.data)
    return _scope_field_value(trigger.data, scope)


def _scope_matches(scope: Any, value: Any, artifact: Artifact[Any]) -> bool:
    if scope is None or value is None:
        return True
    owner = getattr(scope, "owner", None)
    if owner is not None:
        if isinstance(artifact.data, owner):
            return bool(artifact.id == value)
        return bool(_scope_field_value(artifact.data, scope) == value)
    if isinstance(scope, str):
        return bool(getattr(artifact.data, scope, None) == value)
    return bool(_scope_field_value(artifact.data, scope) == value)


def _missing_service_type(annotation: Any) -> Any | None:
    stripped = _strip_annotated(annotation)
    origin = get_origin(stripped)
    candidates = (
        [_strip_annotated(arg) for arg in get_args(stripped) if arg is not type(None)]
        if origin in (types.UnionType, Union)
        else [stripped]
    )
    injected = is_injected(annotation)
    for candidate in candidates:
        if getattr(candidate, "__supertype__", None) is not None:
            return candidate
        if not isinstance(candidate, type):
            continue
        if issubclass(candidate, BaseModel) and not injected:
            continue
        return candidate
    return None


@dataclass(frozen=True)
class _ServicePlan:
    special: str | None
    key: Any | None
    candidates: tuple[Any, ...]
    injected: bool
    optional: bool


@dataclass(frozen=True)
class _ArtifactParam:
    name: str
    types: tuple[type, ...]
    names: tuple[str, ...]
    is_list: bool
    optional: bool
    handles: bool
    unscoped: bool


@dataclass(frozen=True)
class _ParamPlan:
    name: str
    is_context: bool
    service: _ServicePlan
    missing_service_type: Any | None
    optional: bool
    artifact: _ArtifactParam


def _service_plan(annotation: Any) -> _ServicePlan:
    stripped = _strip_annotated(annotation)
    origin = get_origin(stripped)
    members = (
        [_strip_annotated(arg) for arg in get_args(stripped) if arg is not type(None)]
        if origin in (types.UnionType, Union)
        else [stripped]
    )
    special: str | None = None
    for member in members:
        if member is Progress:
            special = "progress"
            break
        if member is CurrentRequest:
            special = "request"
            break
        if member is Invocation:
            special = "invocation"
            break
    optional = _is_optional(annotation)
    injected = is_injected(annotation)
    key = from_key_of(annotation)
    if key is not None:
        candidates: tuple[Any, ...] = ()
    else:
        annotation = _strip_annotated(annotation)
        origin = get_origin(annotation)
        if origin in (types.UnionType, Union):
            candidates = tuple(
                _strip_annotated(arg)
                for arg in get_args(annotation)
                if arg is not type(None)
            )
        else:
            candidates = (_strip_annotated(annotation),)
    return _ServicePlan(
        special=special,
        key=key,
        candidates=candidates,
        injected=injected,
        optional=optional,
    )


def _resolve_service_plan(context: Context, plan: _ServicePlan) -> Any:
    if plan.special == "progress":
        return Progress(context.announce)
    if plan.special == "request":
        return current_request()
    if plan.special == "invocation":
        return current_invocation()
    if plan.key is not None:
        value = context.resources.get(plan.key)
        if value is not None:
            return value
        if plan.optional:
            return None
        return context.resources.require(plan.key)
    for candidate in plan.candidates:
        if candidate is Context:
            return context
        registered = context.resources.get(candidate)
        if registered is not None:
            return registered
        if not isinstance(candidate, type):
            continue
        if issubclass(candidate, BaseModel) and not plan.injected:
            continue
        service = context.resources.resolve(candidate)
        if service is not None:
            return service
    if plan.injected and plan.optional:
        return None
    return _MISSING


def _service_for(context: Context, annotation: Any) -> Any:
    return _resolve_service_plan(context, _service_plan(annotation))


def _build_param_plan(name: str, annotation: Any) -> _ParamPlan:
    shape = _handles_shape(annotation)
    handles = shape is not None
    types_, is_list, optional = shape or _annotation_types(annotation)
    artifact = _ArtifactParam(
        name=name,
        types=tuple(types_),
        names=tuple(t.__name__ for t in types_),
        is_list=is_list,
        optional=optional,
        handles=handles,
        unscoped=_is_unscoped(annotation),
    )
    return _ParamPlan(
        name=name,
        is_context=annotation is Context,
        service=_service_plan(annotation),
        missing_service_type=_missing_service_type(annotation),
        optional=_is_optional(annotation),
        artifact=artifact,
    )


@dataclass
class _Call:
    trigger: Artifact[Any] | None
    resolved_params: dict[str, list[Artifact[Any]]] = field(default_factory=dict)


def _annotation_relation(annotation: Any) -> str | None:
    if get_origin(annotation) is not Annotated:
        return None
    for meta in get_args(annotation)[1:]:
        if isinstance(meta, (RelationName, RelationSpec)):
            return relation_name(meta)
        if isinstance(meta, str):
            return meta
    return None


def _annotation_gated(annotation: Any) -> bool:
    if get_origin(annotation) is Annotated:
        for meta in get_args(annotation)[1:]:
            if hasattr(meta, "gate"):
                return bool(meta.gate)
    return True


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

    def _return_id(self, data: Any, call: _Call) -> str | None:
        if not self.once or call.trigger is None:
            return None
        payload = json.dumps(
            data.model_dump(mode="json"), sort_keys=True, default=str
        ).encode("utf-8")
        digest = hashlib.sha256(payload).hexdigest()[:12]
        return f"{type(data).__name__.lower()}:{call.trigger.id}:{digest}"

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
                from ..audit import context_hash
                from ..logging import current_context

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
            self._apply_result(result, effects, call)
            if input_markers and self.quarantine_policy == "propagate":
                self._propagate_quarantine(effects, before_operations, input_markers)
            self._evaluate_expectations(context, effects, before_operations)
            self._evaluate_aggregate_expectations(context, effects, before_operations)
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

    def _evaluate_expectations(
        self,
        context: Context,
        effects: Effects,
        before_operations: int,
    ) -> None:
        if not self.expectations:
            return
        produced: list[tuple[str, Any, int]] = []
        for op in effects.operations[before_operations:]:
            if isinstance(op, Create):
                artifact_id = op.id or op.artifact_id or ""
                existing = context.get(artifact_id) if artifact_id else None
                version = existing.version + 1 if existing is not None else 0
                produced.append((artifact_id, op.data, version))
            elif isinstance(op, UpdatePatch):
                artifact_id = op.artifact_id
                existing = context.get(artifact_id)
                version = existing.version + 1 if existing is not None else 0
                produced.append((artifact_id, op.new_data, version))
        for expectation in self.expectations:
            for artifact_id, data, version in produced:
                result = evaluate_expectation(
                    expectation,
                    data,
                    artifact_id=artifact_id,
                    artifact_version=version,
                    manifest_sha256=self.expectation_manifest_sha256,
                )
                if result is None or result.passed:
                    continue
                record_decision(
                    "expectation_failed",
                    agent=self.name,
                    step=self.name,
                    reason=result.message,
                    detail={
                        "expectation_id": result.expectation_id,
                        "artifact_id": result.artifact_id,
                        "artifact_type": result.artifact_type,
                        "op": result.op.value,
                        "field": result.field,
                        "action": self.on_expectation_violation.value,
                        "manifest_sha256": result.manifest_sha256,
                    },
                )
                if self.on_expectation_violation is ExpectationAction.BLOCK:
                    raise ExpectationViolation(result)
                result_id = (
                    f"expectation-result:{self.name}:{result.expectation_id}:"
                    f"{result.artifact_id}:{result.artifact_version}"
                )
                effects.create_once(result, id=result_id)
                if self.on_expectation_violation is ExpectationAction.QUARANTINE:
                    marker = QuarantineMarker(
                        expectation_id=result.expectation_id,
                        artifact_id=result.artifact_id,
                        artifact_type=result.artifact_type,
                        artifact_type_id=result.artifact_type_id,
                        artifact_version=result.artifact_version,
                        reason=result.message,
                        manifest_sha256=result.manifest_sha256,
                    )
                    effects.create_once(
                        marker,
                        id=(
                            f"quarantine:{self.name}:{result.expectation_id}:"
                            f"{result.artifact_id}:{result.artifact_version}"
                        ),
                    )

    def _propagate_quarantine(
        self,
        effects: Effects,
        before_operations: int,
        input_markers: Sequence[Artifact[QuarantineMarker]],
    ) -> None:
        produced: list[tuple[str, Any, int]] = []
        context = effects.context if hasattr(effects, "context") else None
        for op in effects.operations[before_operations:]:
            if isinstance(op, Create):
                artifact_id = op.id or op.artifact_id or ""
                existing = context.get(artifact_id) if context and artifact_id else None
                version = existing.version + 1 if existing is not None else 0
                produced.append((artifact_id, op.data, version))
            elif isinstance(op, UpdatePatch):
                artifact_id = op.artifact_id
                existing = context.get(artifact_id) if context else None
                version = existing.version + 1 if existing is not None else 0
                produced.append((artifact_id, op.new_data, version))
        for artifact_id, data, version in produced:
            for marker_artifact in input_markers:
                source = marker_artifact.data
                marker = QuarantineMarker(
                    expectation_id=source.expectation_id,
                    artifact_id=artifact_id,
                    artifact_type=type(data).__name__,
                    artifact_type_id=type_id_of(type(data)),
                    artifact_version=version,
                    reason=f"propagated from quarantined {source.artifact_id}",
                    manifest_sha256=source.manifest_sha256,
                    propagated_from=source.artifact_id or marker_artifact.id,
                )
                effects.create_once(
                    marker,
                    id=(
                        f"quarantine:{self.name}:{source.expectation_id}:"
                        f"{artifact_id}:{marker_artifact.id}"
                    ),
                )

    def _evaluate_aggregate_expectations(
        self,
        context: Context,
        effects: Effects,
        before_operations: int,
    ) -> None:
        if not self.aggregate_expectations:
            return
        produced: list[tuple[str, Any]] = []
        for op in effects.operations[before_operations:]:
            if isinstance(op, Create):
                produced.append((op.id or op.artifact_id or "", op.data))
            elif isinstance(op, UpdatePatch):
                produced.append((op.artifact_id, op.new_data))
        produced_ids = {artifact_id for artifact_id, _ in produced if artifact_id}
        candidates = [
            artifact.data
            for artifact in context.list_artifacts()
            if artifact.id not in produced_ids
        ]
        candidates.extend(data for _, data in produced)
        for expectation in self.aggregate_expectations:
            result = evaluate_aggregate_expectation(
                expectation,
                candidates,
                manifest_sha256=self.expectation_manifest_sha256,
            )
            if result.passed:
                continue
            record_decision(
                "expectation_failed",
                agent=self.name,
                step=self.name,
                reason=result.message,
                detail={
                    "expectation_id": result.expectation_id,
                    "artifact_type": result.artifact_type,
                    "aggregate": result.aggregate,
                    "op": result.op.value,
                    "field": result.field,
                    "action": self.on_expectation_violation.value,
                    "manifest_sha256": result.manifest_sha256,
                },
            )
            if self.on_expectation_violation is ExpectationAction.BLOCK:
                raise ExpectationViolation(result)
            result_id = (
                f"expectation-result:{self.name}:{result.expectation_id}:aggregate"
            )
            effects.create_once(result, id=result_id)
            if self.on_expectation_violation is ExpectationAction.QUARANTINE:
                marker = QuarantineMarker(
                    expectation_id=result.expectation_id,
                    artifact_type=result.artifact_type,
                    artifact_type_id=result.artifact_type_id,
                    reason=result.message,
                    manifest_sha256=result.manifest_sha256,
                    aggregate=result.aggregate,
                )
                effects.create_once(
                    marker,
                    id=(f"quarantine:{self.name}:{result.expectation_id}:aggregate"),
                )

    @staticmethod
    def _created_ids_since(effects: Effects, before: int) -> list[str]:
        ids: list[str] = []
        for operation in effects.operations[before:]:
            if isinstance(operation, Create):
                operation_id = operation.id or operation.artifact_id
                if operation_id:
                    ids.append(operation_id)
        return ids

    def _apply_human(
        self,
        result: Human[Any],
        annotation: object,
        effects: Effects,
        call: _Call,
        created: list[str],
    ) -> None:
        answer_type = _human_answer_type(result, annotation)
        marker = f"{self._marker_base}:{type_id_of(answer_type)}"
        notes = dict(result.notes)
        notes[_HUMAN_NOTES_KEY] = marker
        data = PendingQuestion(
            question=result.question,
            kind=result.kind,
            notes=notes,
            resolution_schema=answer_type.model_json_schema(),
        )
        artifact_id = result.id or self._return_id(data, call)
        if artifact_id is not None:
            handle = effects.create_once(data, id=artifact_id)
        else:
            handle = effects.create(data)
        if handle is not None:
            created.append(handle.id)

    def _apply_outbox(
        self, result: Outbox[Any], effects: Effects, created: list[str]
    ) -> None:
        payload = result.payload
        if not isinstance(payload, BaseModel):
            raise TypeError(
                f"Outbox payload must be a Pydantic model, got {type(payload).__name__}"
            )
        kind = result.kind or type(payload).__name__.lower()
        if not kind:
            raise TypeError("Outbox kind must be a non-empty string")
        action = PendingAction(
            kind=kind,
            idempotency_key=result.idempotency_key,
            payload=payload.model_dump(mode="json"),
        )
        artifact_id = result.id or f"action:{result.idempotency_key}"
        handle = effects.create_once(action, id=artifact_id)
        if handle is not None:
            created.append(handle.id)

    def _apply_deleted(
        self,
        result: Deleted[Any],
        annotation: object,
        effects: Effects,
        created: list[str],
        deleted: list[str],
    ) -> None:
        target = result.target
        target_id = target.id if isinstance(target, Artifact) else target
        current = effects.context.get(target_id)
        if current is None:
            return
        expected_type = _generic_arg(annotation, Deleted)
        if _is_model_type(expected_type) and not isinstance(
            current.data, expected_type
        ):
            raise TypeError(
                f"Deleted[{expected_type.__name__}] target {target_id!r} is "
                f"{type(current.data).__name__}"
            )
        effects.delete(target_id)
        deleted.append(target_id)
        marker = Deletion(
            artifact_id=target_id,
            artifact_type=type_id_of(type(current.data)),
            version=current.version,
            content_hash=current.content_hash,
            reason=result.reason,
        )
        marker_id = f"deleted:{target_id}:{current.version}:{current.content_hash[:12]}"
        handle = effects.create_once(marker, id=marker_id)
        if handle is not None:
            created.append(handle.id)

    def _apply_node_result(
        self,
        result: object,
        effects: Effects,
        call: _Call,
        created: list[str],
        deleted: list[str],
        *,
        annotation: object | None = None,
    ) -> None:
        if result is None:
            return
        if isinstance(result, (list, tuple)):
            parts = _result_annotation_parts(annotation, len(result))
            for index, item in enumerate(result):
                self._apply_node_result(
                    item, effects, call, created, deleted, annotation=parts[index]
                )
            return
        if isinstance(result, Linked):
            before = len(created)
            inner = _generic_arg(annotation, Linked)
            self._apply_node_result(
                result.value, effects, call, created, deleted, annotation=inner
            )
            new_ids = created[before:]
            for relation, target in result.links:
                relation_name = _normalize_link_relation(relation)
                if not is_known_relation(relation_name):
                    record_decision(
                        "unregistered_relation",
                        agent=self.name,
                        step=self.name,
                        reason=(
                            f"Linked.links uses unregistered relation "
                            f"{relation_name!r}; register it with register_relation()"
                        ),
                        detail={"relation": relation_name, "source": "linked"},
                    )
                target_id = _link_target_id(target)
                for artifact_id in new_ids:
                    if artifact_id == target_id:
                        continue
                    effects.link(artifact_id, relation_name, target_id)
            return
        if isinstance(result, Human):
            self._apply_human(result, annotation, effects, call, created)
            return
        if isinstance(result, Outbox):
            self._apply_outbox(result, effects, created)
            return
        if isinstance(result, Updated):
            effects.operations.append(
                UpdatePatch(
                    result.id,
                    result.data,
                    expected_version=result.expected_version,
                )
            )
            created.append(result.id)
            return
        if isinstance(result, Deleted):
            self._apply_deleted(result, annotation, effects, created, deleted)
            return
        if isinstance(result, Artifact):
            if not isinstance(result.data, BaseModel):
                raise TypeError(
                    "Flow.node: returning Artifact requires a Pydantic model "
                    f"payload, got {type(result.data).__name__}"
                )
            if isinstance(result.data, (PendingAction, PendingQuestion)):
                handle = effects.create_once(result.data, id=result.id)
                if handle is not None:
                    created.append(handle.id)
                return
            handle = effects.create(cast(Any, result.data), id=result.id)
            created.append(handle.id)
            return
        if isinstance(result, BaseModel):
            if isinstance(result, PendingAction):
                action_id = f"action:{result.idempotency_key}"
                handle = effects.create_once(result, id=action_id)
                if handle is not None:
                    created.append(handle.id)
                return
            if isinstance(result, PendingQuestion):
                question_id = self._return_id(result, call)
                if question_id is not None:
                    handle = effects.create_once(result, id=question_id)
                else:
                    handle = effects.create(result)
                if handle is not None:
                    created.append(handle.id)
                return
            handle = effects.create(cast(Any, result), id=self._return_id(result, call))
            created.append(handle.id)
            return
        raise TypeError(
            "Flow.node: nodes must return an artifact model, Artifact, "
            f"Linked, Human, Outbox, Deleted or Updated, got {type(result).__name__}"
        )

    def _apply_provenance(
        self,
        effects: Effects,
        created: list[str],
        call: _Call,
        *,
        skip_ids: set[str] | None = None,
    ) -> None:
        if not created:
            return
        skipped = skip_ids or set()
        seen: set[tuple[str, str, str]] = set()
        warned: set[str] = set()
        for param_name, artifacts in call.resolved_params.items():
            relation = self._param_relations.get(param_name)
            if relation is None:
                if not self._param_gated.get(param_name, True):
                    continue
                relation = self._default_relation
                if relation is None:
                    continue
            if relation not in warned and not is_known_relation(relation):
                warned.add(relation)
                record_decision(
                    "unregistered_relation",
                    agent=self.name,
                    step=self.name,
                    reason=(
                        f"node provenance uses unregistered relation "
                        f"{relation!r}; register it with register_relation()"
                    ),
                    detail={"relation": relation, "source": "provenance"},
                )
            for artifact in artifacts:
                if artifact.id in skipped:
                    continue
                for artifact_id in created:
                    if artifact_id == artifact.id:
                        continue
                    key = (artifact_id, relation, artifact.id)
                    if key in seen:
                        continue
                    seen.add(key)
                    effects.link(artifact_id, relation, artifact.id)

    def _apply_result(self, result: object, effects: Effects, call: _Call) -> None:
        created: list[str] = []
        deleted: list[str] = []
        self._apply_node_result(
            result,
            effects,
            call,
            created,
            deleted,
            annotation=self._return_annotation,
        )
        self._apply_provenance(effects, created, call, skip_ids=set(deleted))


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


def _make_bridge_node(
    answer_type: type[BaseModel],
    marker: str,
    name: str,
) -> CompiledNode:
    async def bridge(question: Artifact[PendingQuestion]) -> Any:
        if not question.data.answered:
            return None
        answer = answer_type.model_validate(question.data.resolution_data or {})
        return Linked(
            Artifact(answer, id=f"human:{question.id}"),
            links=((DERIVED_FROM, question),),
        )

    linked_any: Any = Linked
    artifact_any: Any = Artifact
    bridge.__annotations__ = {
        "question": artifact_any[PendingQuestion],
        "return": linked_any[artifact_any[answer_type]] | None,
    }
    return CompiledNode(
        bridge,
        name=name,
        provenance=None,
        marker_base=marker,
    )


def _compile_flow(flow: Any) -> CompiledFlow:
    """Build the native compiled Flow for ``flow``."""

    extra_seeds: list[type | str] = []
    for input_port in flow._inputs:
        from ..flow.flow import _union_parts

        extra_seeds.extend(_union_parts(input_port.base_model))

    groups: list[Any] = []
    groups_by_stage: dict[str, list[Any]] = {}
    registered = 0
    expectation_manifest = build_expectation_manifest(
        [expectation for spec in flow._nodes for expectation in spec.expectations],
        [
            expectation
            for spec in flow._nodes
            for expectation in spec.aggregate_expectations
        ],
    )
    expectation_waivers = tuple(flow._expectation_waivers)
    expectation_stage_acks = tuple(flow._stage_acks)
    waiver_policy = flow._waiver_policy
    expectation_manifest_sha256 = (
        expectation_manifest.manifest_sha256
        if expectation_manifest.expectations or expectation_manifest.aggregates
        else ""
    )

    def append_group(group: CompiledGroup, stage_name: str) -> None:
        group.stage = stage_name
        groups.append(group)
        if stage_name:
            groups_by_stage.setdefault(stage_name, []).append(group)

    def register_bridges(node: CompiledNode, group_name: str, stage_name: str) -> None:
        nonlocal registered
        marker_base = f"{flow.name}:{group_name}:{registered}"
        registered += 1
        node._marker_base = marker_base
        for index, answer_type in enumerate(node.human_answers):
            marker = f"{marker_base}:{type_id_of(answer_type)}"
            bridge_name = f"{group_name}:human:{answer_type.__name__}:{index}"

            def bridge_condition(artifact: Artifact[Any], _m: str = marker) -> bool:
                return (
                    isinstance(artifact.data, PendingQuestion)
                    and artifact.data.answered
                    and artifact.data.notes.get(_HUMAN_NOTES_KEY) == _m
                )

            bridge_consume = Consume(PendingQuestion, condition=bridge_condition)
            bridge_node = _make_bridge_node(answer_type, marker, bridge_name)
            append_group(
                CompiledGroup(bridge_node, consumes=[bridge_consume]), stage_name
            )

    for spec in flow._nodes:
        wake = flow._wake_for_spec(spec)
        node = CompiledNode(
            spec.fn,
            name=spec.name,
            bindings=spec.bindings,
            priority=spec.priority,
            concurrency_limit=spec.concurrency_limit,
            capabilities=spec.capabilities,
            retry=spec.retry,
            timeout=spec.timeout,
            scope=spec.scope,
            provenance=spec.provenance,
            expectations=spec.expectations,
            aggregate_expectations=spec.aggregate_expectations,
            on_expectation_violation=spec.on_expectation_violation,
            quarantine_policy=spec.quarantine_policy,
            expectation_manifest_sha256=expectation_manifest_sha256,
            expectation_waivers=[
                waiver
                for waiver in expectation_waivers
                if waiver.consumer in {spec.name, "*"}
            ],
        )
        consumes = list(wake or (node.gate_specs() or ()))
        group = CompiledGroup(node, consumes=consumes)
        group.name = spec.name
        append_group(group, spec.stage)
        register_bridges(node, group.name, spec.stage)

    start_spec = flow._start_spec()
    if start_spec is not None:
        seed_model = flow._seed_model(start_spec)
    else:
        seed = flow._input_seed_model()
        if seed is None:
            raise TypeError(f"Flow {flow.name!r}: no nodes to start")
        seed_model = seed

    answer_model, finish_spec = flow._finish_target()
    if finish_spec is None and not any(
        answer_model in tuple(getattr(step, "produces", None) or ())
        for group in groups
        for step in tuple(getattr(group, "steps", None) or ())
    ):
        raise TypeError(
            f"Flow {flow.name!r}: no node produces output {answer_model.__name__}"
        )

    from ..runtime.schedule import Stage

    stages: list[Stage] = []
    for stage_spec in flow._stages:
        stage_groups = groups_by_stage.get(stage_spec.name, [])
        if not stage_groups:
            raise ValueError(
                f"Flow {flow.name!r}: stage {stage_spec.name!r} has no nodes"
            )
        stages.append(
            Stage(
                stage_spec.name,
                stage_groups,
                reopen=stage_spec.reopen,
                wake=stage_spec.wake,
            )
        )
    if stages:
        groups = [group for stage in stages for group in stage.groups]

    compiled = CompiledFlow(
        name=flow.name,
        seed_type=seed_model,
        answer_type=answer_model,
        allow_cycles=flow.allow_cycles,
        extra_seed_types=tuple(dict.fromkeys(extra_seeds)),
        extra_terminal_types=flow._terminal_models(),
        groups=groups,
        stages=stages,
        expectation_manifest=expectation_manifest,
        expectation_waivers=expectation_waivers,
        expectation_stage_acks=expectation_stage_acks,
        waiver_policy=waiver_policy,
    )
    return compiled


class CompiledFlow:
    """Compiled typed Flow: a pipeline definition backed by compiled groups."""

    def __init__(
        self,
        *,
        name: str,
        seed_type: type[BaseModel] | None,
        answer_type: type[BaseModel] | None,
        allow_cycles: bool | Sequence[type | str] = False,
        extra_seed_types: Sequence[type | str] = (),
        extra_terminal_types: Sequence[type | str] = (),
        groups: Sequence[Any],
        stages: Sequence[Any] = (),
        expectation_manifest: ExpectationManifest | None = None,
        expectation_waivers: Sequence[ExpectationWaiver] = (),
        expectation_stage_acks: Sequence[ExpectationStageAck] = (),
        waiver_policy: ExpectationWaiverPolicy | None = None,
    ) -> None:
        self.name = name
        self.seed_type = seed_type
        self.seed_field = "text"
        self.answer_type = answer_type
        self.allow_cycles = allow_cycles
        self._extra_seed_types = tuple(extra_seed_types)
        self._extra_terminal_types = tuple(extra_terminal_types)
        self._groups = list(groups)
        self._groups_view: list[Any] | None = None
        self._stages = tuple(stages)
        self.expectation_manifest = expectation_manifest or ExpectationManifest()
        self.expectation_waivers = tuple(expectation_waivers)
        self.expectation_stage_acks = tuple(expectation_stage_acks)
        self.waiver_policy = waiver_policy or ExpectationWaiverPolicy()
        from ..runtime.schedule import ReactiveSchedule, StagedSchedule

        self._turn_schedule: Any = (
            StagedSchedule(self._stages) if self._stages else ReactiveSchedule()
        )
        self._frozen = False
        self._wiring_cache: Any = None

    @property
    def steps(self) -> None:
        return None

    @property
    def groups(self) -> list[Any]:
        if self._groups_view is None:
            seen: set[int] = set()
            out: list[Any] = []
            for group in self._groups:
                if id(group) in seen:
                    continue
                seen.add(id(group))
                out.append(group)
            self._groups_view = out
        return self._groups_view

    @property
    def branches(self) -> tuple[Any, ...]:
        return ()

    @property
    def seed_types(self) -> tuple[type | str, ...]:
        values: list[type | str] = (
            [self.seed_type] if self.seed_type is not None else []
        )
        return tuple(dict.fromkeys([*values, *self._extra_seed_types]))

    @property
    def terminal_types(self) -> tuple[type | str, ...]:
        values: list[type | str] = (
            [self.answer_type] if self.answer_type is not None else []
        )
        return tuple(dict.fromkeys([*values, *self._extra_terminal_types]))

    @property
    def stages(self) -> tuple[Any, ...]:
        return self._stages

    @property
    def turn_schedule(self) -> Any:
        return self._turn_schedule

    def _reported_groups(self) -> list[Any]:
        return self.groups

    def validate(
        self,
        *,
        budget: Any = None,
        extra_seed_types: Sequence[type | str] = (),
        extra_terminal_types: Sequence[type | str] = (),
        resource_types: Sequence[type] = (),
        allow_cycles: bool | Sequence[type | str] | None = None,
    ) -> Any:
        from ..validate import validate_contracts

        seeds = [*self.seed_types, *extra_seed_types, *resource_types]
        terminal = [*self.terminal_types, *extra_terminal_types]
        report = validate_contracts(
            groups=self.groups,
            seeds=seeds,
            terminal=terminal,
            resource_types=resource_types,
            budget=budget,
            allow_cycles=(self.allow_cycles if allow_cycles is None else allow_cycles),
            expectation_waivers=self.expectation_waivers,
            expectation_stage_acks=self.expectation_stage_acks,
            waiver_policy=self.waiver_policy,
        )
        if self._stages:
            from ..validate import _staged_issues

            _staged_issues(
                report,
                self._stages,
                terminal=terminal,
                agents=self.groups,
            )
        return report

    def describe(self) -> Any:
        from ..contracts.models import ContractReport, ExpectationContract
        from ..contracts.report import describe_contracts
        from ..expectations.stages import stage_ack_summary

        base = describe_contracts(
            self.groups, branches=self.branches, stages=self.stages
        )
        now = datetime.now(UTC)
        expectation_rows: list[ExpectationContract] = []
        expectations: list[Expectation | AggregateExpectation] = []
        expectations.extend(self.expectation_manifest.expectations)
        expectations.extend(self.expectation_manifest.aggregates)
        for expectation in expectations:
            acknowledged = any(
                stage_ack_matches(ack, expectation) and ack.is_active(now=now)
                for ack in self.expectation_stage_acks
            )
            is_aggregate = isinstance(expectation, AggregateExpectation)
            aggregate_name = (
                expectation.aggregate.value
                if isinstance(expectation, AggregateExpectation)
                else ""
            )
            expectation_rows.append(
                ExpectationContract(
                    id=expectation.id,
                    kind="aggregate" if is_aggregate else "artifact",
                    artifact_type=cast(str, expectation.artifact_type),
                    artifact_type_id=expectation.artifact_type_id,
                    aggregate=aggregate_name,
                    severity=expectation.severity,
                    effective_severity=expectation.effective_severity(now=now),
                    warn_until=(
                        expectation.warn_until.isoformat()
                        if expectation.warn_until is not None
                        else ""
                    ),
                    owner=expectation.owner,
                    promoted=expectation.is_promoted(now=now),
                    acknowledged=acknowledged,
                )
            )
        return ContractReport(
            agents=base.agents,
            branches=base.branches,
            wiring=self.wiring(validate=True),
            stages=base.stages,
            seed_schema=(
                self.seed_type.model_json_schema()
                if self.seed_type is not None
                else None
            ),
            answer_schema=(
                self.answer_type.model_json_schema()
                if self.answer_type is not None
                else None
            ),
            expectation_waivers=self.expectation_waivers,
            expectation_manifest_sha256=(
                self.expectation_manifest.manifest_sha256
                if self.expectation_manifest.expectations
                or self.expectation_manifest.aggregates
                else ""
            ),
            waiver_policy=self.waiver_policy,
            expectations=tuple(expectation_rows),
            expectation_stage_acks=self.expectation_stage_acks,
            expectation_stage_ack_summary=stage_ack_summary(
                self.expectation_stage_acks, now=now
            ),
        )

    def wiring(self, *, validate: bool = True) -> Any:
        from ..contracts.wiring import build_wiring

        if (
            validate
            and getattr(self, "_frozen", False)
            and self._wiring_cache is not None
        ):
            return self._wiring_cache
        report = self.validate() if validate else None
        result = build_wiring(
            self.groups,
            seeds=self.seed_types,
            terminal=self.terminal_types,
            validation=report,
        )
        if validate and getattr(self, "_frozen", False):
            self._wiring_cache = result
        return result

    def artifacts(self) -> tuple[Any, ...]:
        return cast(tuple[Any, ...], self.wiring(validate=False).artifacts)

    def artifact_mermaid(self) -> str:
        return cast(str, self.wiring(validate=False).to_mermaid())

    def mermaid(self, *, with_stages: bool = True) -> str:
        from ..viz import blueprint

        return blueprint(
            self.groups,
            with_stages=with_stages,
            title=self.name,
            branches=self.branches,
        )

    def _finalize(
        self,
        *,
        budget: Any = None,
        validate: bool = True,
        strict: bool = False,
        resource_types: Sequence[type] = (),
    ) -> Any:
        if not self.groups:
            raise ValueError(f"Pipeline {self.name!r} has no groups")
        report: Any = None
        if validate:
            from ..validate import ValidationError

            report = self.validate(budget=budget, resource_types=resource_types)
            if strict and report.warnings:
                raise ValidationError(report)
            report.raise_for_errors()
        self._frozen = True
        return report

    def to_application(self, config: Any | None = None, **kwargs: Any) -> Any:
        from ..application import Application

        return Application(self, config, **kwargs)


def compile_flow(flow: Any) -> CompiledFlow:
    return _compile_flow(flow)


__all__ = ["CompiledFlow", "CompiledGroup", "CompiledNode"]
