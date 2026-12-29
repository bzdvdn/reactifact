"""Typed parameter plans, annotation shapes, scope matching and DI resolution."""

from __future__ import annotations

import inspect
import types
from dataclasses import dataclass, field
from typing import (
    Annotated,
    Any,
    Union,
    get_args,
    get_origin,
)

from pydantic import BaseModel

from ...artifacts import Artifact
from ...context import Context
from ...di import from_key_of, is_injected
from ...di import is_optional as _annotation_is_optional
from ...di import strip_annotated as _strip_annotated_di
from ...interaction import Progress
from ...invocation import Invocation, current_invocation
from ...provenance import RelationName, RelationSpec, relation_name
from ...request import CurrentRequest, current_request
from ..annotations import Unscoped

_MISSING = object()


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
