"""Native compiled-Flow scheduler.

This module compiles a ``Flow`` into lightweight scheduling units that are
executed by the existing event runtime without the legacy ``Pipeline`` /
``BaseNode`` / ``Step`` compiler path. A compiled node resolves its typed
parameters directly from the triggering artifact and the ``Context``, calls the
user callable, and writes typed results into the runtime's effect slot.
"""

from __future__ import annotations

import hashlib
import inspect
import json
import types
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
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

from .._group import Group
from .._pipeline.definition import PipelineDefinition
from .._step.invocation import (
    StepInvocation,
    reset_step_context,
    reset_step_invocation,
    set_step_context,
    set_step_invocation,
)
from .._step.resolve import MissingInputError, MissingResourceError
from .._step.select import SelectSpec
from ..artifacts import Artifact
from ..consume import Consume, CorrelatedConsume
from ..context import Context
from ..decisions import record_decision
from ..di import from_key_of, is_injected
from ..effects import Effects, current_effects
from ..events import Event, EventType
from ..interaction import Progress
from ..interrupt import PendingAction, PendingQuestion
from ..invocation import Invocation, current_invocation
from ..patches import Create, Patch
from ..patches import Update as UpdatePatch
from ..provenance import DERIVED_FROM, RelationName
from ..request import CurrentRequest, current_request
from ..types import type_id_of
from .primitives import Deleted, Deletion, Human, Linked, Outbox, Updated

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
        for part in get_args(annotation):
            if part is type(None):
                continue
            nested = _return_info(part)
            if nested is None:
                return None
            produces.extend(nested.produces)
            humans.extend(nested.human_answers)
            deletes.extend(nested.deletes)
        return (
            _ReturnInfo(
                tuple(dict.fromkeys(produces)),
                tuple(dict.fromkeys(humans)),
                tuple(dict.fromkeys(deletes)),
            )
            or None
        )
    if origin in (list, tuple, set, frozenset):
        produces = []
        humans = []
        deletes = []
        for part in get_args(annotation):
            if part is Ellipsis:
                continue
            nested = _return_info(part)
            if nested is None:
                return None
            produces.extend(nested.produces)
            humans.extend(nested.human_answers)
            deletes.extend(nested.deletes)
        return (
            _ReturnInfo(
                tuple(dict.fromkeys(produces)),
                tuple(dict.fromkeys(humans)),
                tuple(dict.fromkeys(deletes)),
            )
            or None
        )
    if origin is Artifact:
        args = get_args(annotation)
        arg = args[0] if len(args) == 1 else None
        if not _is_model_type(arg):
            return None
        return _ReturnInfo((arg,), ())
    if origin is Linked:
        args = get_args(annotation)
        return _return_info(args[0]) if len(args) == 1 else None
    if origin is Human:
        args = get_args(annotation)
        arg = args[0] if len(args) == 1 else None
        if not _is_model_type(arg):
            return None
        return _ReturnInfo((PendingQuestion,), (arg,))
    if origin is Updated:
        args = get_args(annotation)
        arg = args[0] if len(args) == 1 else None
        if not _is_model_type(arg):
            return None
        return _ReturnInfo((arg,), ())
    if origin is Deleted:
        args = get_args(annotation)
        arg = args[0] if len(args) == 1 else None
        if not _is_model_type(arg):
            return None
        return _ReturnInfo((Deletion,), (), (arg,))
    if origin is Outbox:
        args = get_args(annotation)
        arg = args[0] if len(args) == 1 else None
        if not _is_model_type(arg):
            return None
        return _ReturnInfo((PendingAction,), ())
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return _ReturnInfo((annotation,), ())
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
    if isinstance(relation, RelationName):
        return str(relation)
    if isinstance(relation, str) and relation:
        return relation
    raise TypeError(
        "Linked.links entries need a non-empty RelationName or string as relation, "
        f"got {relation!r}"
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
    value: RelationName | str | bool | None,
) -> str | None:
    if value is None or value is False:
        return None
    if value is True:
        return str(DERIVED_FROM)
    if isinstance(value, RelationName):
        return str(value)
    if isinstance(value, str):
        if not value:
            raise TypeError("Flow.node provenance= must be non-empty")
        return value
    raise TypeError(
        "Flow.node provenance= must be a RelationName, string, bool or None"
    )


def _strip_annotated(annotation: Any) -> Any:
    while get_origin(annotation) is Annotated:
        annotation = get_args(annotation)[0]
    return annotation


def _is_optional(annotation: Any) -> bool:
    origin = get_origin(annotation)
    if origin in (types.UnionType, Union):
        return any(arg is type(None) for arg in get_args(annotation))
    return False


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
        if type(meta).__name__ == "Unscoped":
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
    for candidate in candidates:
        if getattr(candidate, "__supertype__", None) is not None:
            return candidate
        if not isinstance(candidate, type):
            continue
        if issubclass(candidate, BaseModel):
            continue
        return candidate
    return None


def _service_for(context: Context, annotation: Any) -> Any:
    stripped = _strip_annotated(annotation)
    origin = get_origin(stripped)
    members = (
        [_strip_annotated(arg) for arg in get_args(stripped) if arg is not type(None)]
        if origin in (types.UnionType, Union)
        else [stripped]
    )
    for member in members:
        if member is Progress:
            return Progress(context.announce)
        if member is CurrentRequest:
            return current_request()
        if member is Invocation:
            return current_invocation()
    key = from_key_of(annotation)
    if key is not None:
        value = context.resources.get(key)
        if value is not None:
            return value
        if _is_optional(annotation):
            return None
        return context.resources.require(key)
    annotation = _strip_annotated(annotation)
    origin = get_origin(annotation)
    if origin in (types.UnionType, Union):
        candidates = [
            _strip_annotated(arg)
            for arg in get_args(annotation)
            if arg is not type(None)
        ]
    else:
        candidates = [_strip_annotated(annotation)]
    for candidate in candidates:
        if candidate is Context:
            return context
        registered = context.resources.get(candidate)
        if registered is not None:
            return registered
        if not isinstance(candidate, type):
            continue
        if issubclass(candidate, BaseModel):
            continue
        service = context.resources.resolve(candidate)
        if service is not None:
            return service
    return _MISSING


@dataclass
class _Call:
    trigger: Artifact[Any] | None
    resolved_params: dict[str, list[Artifact[Any]]] = field(default_factory=dict)


def _annotation_relation(annotation: Any) -> str | None:
    if get_origin(annotation) is not Annotated:
        return None
    for meta in get_args(annotation)[1:]:
        if isinstance(meta, RelationName):
            return str(meta)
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
        provenance: RelationName | str | bool | None = DERIVED_FROM,
        marker_base: str = "",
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
        self.tools: tuple[Any, ...] = ()
        self.scratch = False
        self._gate_override: tuple[Consume, ...] | None = None
        self._explicit_inputs = False
        self._func = fn
        self._param_relations: dict[str, str | None] = {}
        self._param_gated: dict[str, bool] = {}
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
        self.artifact_type = self.produces[0] if self.produces else None
        self.human_answers = info.human_answers
        self._default_relation = _normalize_provenance(provenance)
        self._marker_base = marker_base
        self._group: Any = None
        self.once = True
        self._selects: tuple[SelectSpec, ...] = self._derive_input_specs()

    def _derive_input_specs(self) -> tuple[SelectSpec, ...]:
        specs: list[SelectSpec] = []
        skipped = {"self", "call", "step_call", "context", "effects", "inputs"}
        for param_name, param in self._signature.parameters.items():
            if param_name in skipped:
                continue
            annotation = self._hints.get(param_name, param.annotation)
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
                        gate_source="implicit",
                    )
                )
        return tuple(specs)

    def input_specs(self) -> tuple[SelectSpec, ...]:
        return self._selects

    def wake_specs(self) -> tuple[Consume, ...] | None:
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

    def gate_specs(self) -> tuple[Consume, ...] | None:
        return self.wake_specs()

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
        param_name: str,
        annotation: Any,
    ) -> tuple[Any, list[Artifact[Any]]]:
        shape = _handles_shape(annotation)
        handles = shape is not None
        types_, is_list, optional = shape or _annotation_types(annotation)
        names = [t.__name__ for t in types_]
        if not types_:
            raise MissingInputError(param_name, names, [], step_name=self.name)
        scope = self.scope
        if _is_unscoped(annotation):
            scope = None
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

        if is_list:
            chosen = candidates
            if (
                trigger is not None
                and type(trigger.data) in types_
                and trigger.id not in {a.id for a in chosen}
                and _scope_matches(scope, scope_value, trigger)
            ):
                chosen.append(trigger)
            return (chosen if handles else [a.data for a in chosen]), chosen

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
            if optional:
                return None, []
            raise MissingInputError(
                param_name,
                names,
                [type(a.data).__name__ for a in context.list_artifacts()],
                step_name=self.name,
            )
        return (chosen_artifact if handles else chosen_artifact.data), [chosen_artifact]

    async def execute(
        self,
        context: Context,
        event: Event,
        effects: Effects,
    ) -> None:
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

        args: dict[str, Any] = {}
        call = _Call(trigger=trigger)
        for param_name, param in self._signature.parameters.items():
            annotation = self._hints.get(param_name, param.annotation)
            if annotation is Context:
                args[param_name] = context
                continue
            service = _service_for(context, annotation)
            if service is not _MISSING:
                args[param_name] = service
                continue
            missing = _missing_service_type(annotation)
            if missing is not None:
                if _is_optional(annotation):
                    args[param_name] = None
                    continue
                raise MissingResourceError(param_name, missing, step_name=self.name)
            value, resolved = self._resolve_artifact_param(
                context, event, trigger, join, param_name, annotation
            )
            args[param_name] = value
            if resolved:
                call.resolved_params[param_name] = resolved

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
        context_token = set_step_context(context)
        invocation_token = set_step_invocation(invocation)
        try:
            result = self._fn(**args)
            if inspect.isawaitable(result):
                result = await result
        finally:
            reset_step_invocation(invocation_token)
            reset_step_context(context_token)
        self._apply_result(result, effects, call)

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
        for param_name, artifacts in call.resolved_params.items():
            relation = self._param_relations.get(param_name)
            if relation is None:
                if not self._param_gated.get(param_name, True):
                    continue
                relation = self._default_relation
                if relation is None:
                    continue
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


class CompiledGroup(Group):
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


def _legacy_mount_recipe(
    flow: Any,
    recipe: Any,
    groups: list[Group],
) -> list[Any]:
    """Mount a legacy recipe fragment via its groups (compatibility only)."""
    from ..flow.groups import NodeGroup
    from ..flow.nodes import BaseNode

    source = recipe.source
    if source.event == "deleted":
        raise NotImplementedError(
            "Flow prototype: deleted recipe inputs are not wired on the "
            "reactive runtime yet"
        )
    condition = None
    if source.condition is not None:
        predicate = source.condition

        def condition(artifact: Any, _p: Callable[[Any], bool] = predicate) -> bool:
            return bool(_p(artifact.data))

    from ..flow.flow import _event_types, _union_parts

    wake = [
        Consume(
            model,
            condition=condition,
            event_types=_event_types(source.event),
            debounce=source.debounced,
        )
        for model in _union_parts(source.base_model)
        if isinstance(model, type) and issubclass(model, BaseModel)
    ]
    unit = recipe.unit
    raw_groups: list[Any]
    provider = getattr(unit, "flow_groups", None)
    if callable(provider):
        provider_name = recipe.name or str(getattr(unit, "name", "recipe"))
        try:
            raw_groups = list(provider(name=provider_name, consumes=wake))
        except TypeError:
            raw_groups = list(provider(name=provider_name))
    elif isinstance(unit, BaseNode):
        raw_groups = [
            NodeGroup(
                nodes=[unit],
                on=list(unit.gate_specs() or ()),
                name=recipe.name or f"{unit.name}_group",
            )
        ]
    elif isinstance(unit, NodeGroup):
        raw_groups = [unit]
    elif isinstance(unit, (list, tuple)):
        raw_groups = []
        for item in unit:
            raw_groups.extend(
                _legacy_mount_recipe(
                    flow,
                    type(
                        "R", (), {"source": source, "unit": item, "name": recipe.name}
                    )(),
                    [],
                )
            )
    else:
        raise TypeError(
            "Flow.recipe expects a BaseNode, NodeGroup, recipe with "
            f"flow_groups(), or a sequence; got {type(unit).__name__}"
        )
    mounted: list[Any] = []
    for raw in raw_groups:
        if isinstance(raw, BaseNode):
            group: Any = NodeGroup(
                nodes=[raw],
                on=list(raw.gate_specs() or ()),
                name=f"{raw.name}_group",
            )
        else:
            group = raw
        groups.append(group)
        mounted.append(group)
    return mounted


def _compile_flow(flow: Any) -> CompiledFlow:
    """Build the native compiled Flow for ``flow``."""

    extra_seeds: list[type | str] = []
    for input_port in flow._inputs:
        from ..flow.flow import _union_parts

        extra_seeds.extend(_union_parts(input_port.base_model))

    groups: list[Group] = []
    mounted_steps: list[Any] = []
    registered = 0

    def register_bridges(node: CompiledNode, group_name: str) -> None:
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
            groups.append(CompiledGroup(bridge_node, consumes=[bridge_consume]))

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
        )
        consumes = list(wake or (node.gate_specs() or ()))
        group = CompiledGroup(node, consumes=consumes)
        group.name = spec.name
        groups.append(group)
        register_bridges(node, group.name)

    for recipe in flow._recipes:
        mounted = _legacy_mount_recipe(flow, recipe, groups)
        for group in mounted:
            mounted_steps.extend(step for step in (getattr(group, "steps", None) or ()))

    start_spec = flow._start_spec()
    if start_spec is not None:
        seed_model = flow._seed_model(start_spec)
    elif mounted_steps:
        from ..flow.nodes import infer_seed

        seed = flow._input_seed_model()
        seed_model = seed if seed is not None else infer_seed(mounted_steps[0])
    else:
        raise TypeError(f"Flow {flow.name!r}: no nodes to start")

    answer_model, finish_spec = flow._finish_target()
    if finish_spec is None and not any(
        answer_model in tuple(getattr(step, "produces", None) or ())
        for group in groups
        for step in tuple(getattr(group, "steps", None) or ())
    ):
        raise TypeError(
            f"Flow {flow.name!r}: no node produces output {answer_model.__name__}"
        )

    compiled = CompiledFlow(
        name=flow.name,
        seed_type=seed_model,
        answer_type=answer_model,
        allow_cycles=flow.allow_cycles,
        extra_seed_types=tuple(dict.fromkeys(extra_seeds)),
        extra_terminal_types=flow._terminal_models(),
        groups=groups,
    )
    return compiled


class CompiledFlow(PipelineDefinition):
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
        groups: Sequence[Group],
    ) -> None:
        self.name = name
        self.seed_type = seed_type
        self.seed_field = "text"
        self.answer_type = answer_type
        self.allow_cycles = allow_cycles
        self._extra_seed_types = tuple(extra_seed_types)
        self._extra_terminal_types = tuple(extra_terminal_types)
        self._groups = list(groups)
        self._frozen = False
        self._wiring_cache = None

    @property
    def steps(self) -> None:
        return None

    @property
    def groups(self) -> list[Group]:
        seen: set[int] = set()
        out: list[Group] = []
        for group in self._groups:
            if id(group) in seen:
                continue
            seen.add(id(group))
            out.append(group)
        return out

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

    def to_application(self, config: Any | None = None, **kwargs: Any) -> Any:
        from ..application import Application

        return Application(self, config, **kwargs)


def compile_flow(flow: Any) -> CompiledFlow:
    return _compile_flow(flow)


__all__ = ["CompiledFlow", "CompiledGroup", "CompiledNode"]
