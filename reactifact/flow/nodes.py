"""Experimental function-first node authoring helpers.

This module backs the additive ``Flow.node`` / ``Flow.start`` /
``Flow.finish`` surface.  Nodes are plain typed callables: typed parameters
declare artifact inputs/resources, return annotations declare artifact models,
``Artifact[T]``/``Human[T]``/``Linked[T]``/``Outbox[T]`` results, and artifact
edges/provenance are derived from those declarations.
"""

from __future__ import annotations

import inspect
import types
from collections.abc import Awaitable
from dataclasses import dataclass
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

from .._step import Step, StepInvocation
from .._step.annotations import Scope
from .._step.core import return_uses_change_instruction
from .._step.core.inputs import (
    _merge_param_selects,
    _normalize_param_selects,
    _param_types,
)
from .._step.core.instructions import Drop, Edit, Emit, Ensure, Relate
from .._step.select import Select
from ..artifacts import Artifact
from ..consume import Consume
from ..effects import Effects, Handle
from ..events import Event
from ..interaction import Act, Ask, Resume
from ..interrupt import PendingAction, PendingQuestion
from ..patches import Create, Patch
from ..patches import Update as UpdatePatch
from ..provenance import DERIVED_FROM, RelationName
from ..request import CurrentRequest
from ..resources import RuntimeResources
from ..types import type_id_of
from .primitives import Deleted, Deletion, Human, Linked, Outbox, Updated
from .types import NodeCallable, ParamSelects

#: Parameter names that the low-level step resolver reserves or treats as
#: ambient runtime services rather than typed node data.
_RESERVED_PARAMS = frozenset(
    {"call", "step_call", "trigger", "inputs", "effects", "self"}
)

#: Low-level state/effect/event objects are intentionally not part of the
#: node surface.  ``Artifact[T]`` is allowed when identity/update is needed.
_FORBIDDEN_PARAM_TYPES: tuple[type[object], ...] = (
    Effects,
    StepInvocation,
    Event,
    CurrentRequest,
    RuntimeResources,
)

_HUMAN_NOTES_KEY = "__reactifact_human__"


@dataclass(frozen=True)
class _ReturnInfo:
    produces: tuple[type[BaseModel], ...]
    human_answers: tuple[type[BaseModel], ...]
    deletes: tuple[type[BaseModel], ...] = ()


@dataclass(frozen=True)
class _PreparedNode:
    wrapped: NodeCallable
    return_annotation: object
    produces: tuple[type[BaseModel], ...]
    human_answers: tuple[type[BaseModel], ...]
    deletes: tuple[type[BaseModel], ...]
    relations: dict[str, str | None]
    gated: dict[str, bool]


def _is_forbidden(annotation: object) -> bool:
    """Whether an annotation mentions a low-level object hidden from nodes."""
    origin = get_origin(annotation)
    if origin is Annotated:
        return _is_forbidden(get_args(annotation)[0])
    if origin in (types.UnionType, Union):
        return any(_is_forbidden(part) for part in get_args(annotation))
    if origin in (list, tuple, set, frozenset):
        return any(_is_forbidden(part) for part in get_args(annotation))
    return isinstance(annotation, type) and any(
        annotation is forbidden or issubclass(annotation, forbidden)
        for forbidden in _FORBIDDEN_PARAM_TYPES
        if isinstance(forbidden, type)
    )


def _is_bare_artifact(annotation: object) -> bool:
    if get_origin(annotation) is Annotated:
        return _is_bare_artifact(get_args(annotation)[0])
    return annotation is Artifact


def _annotation_metadata(
    annotation: object,
) -> tuple[object, tuple[object, ...]]:
    if get_origin(annotation) is Annotated:
        args = get_args(annotation)
        return args[0], tuple(args[1:])
    return annotation, ()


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


def _is_model_type(value: object) -> TypeGuard[type[BaseModel]]:
    return isinstance(value, type) and issubclass(value, BaseModel)


def _return_info(annotation: object) -> _ReturnInfo | None:
    """Artifact outputs and HITL answer types carried by a return annotation.

    Creates are inferred from model returns (``Model``, ``tuple[Model, ...]``),
    explicit id wrappers (``Artifact[Model]``), link wrappers
    (``Linked[Model]``), HITL requests (``Human[Answer]``) and outbox intents
    (``Outbox[Payload]``).
    """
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


def _relation_metadata(metadata: tuple[object, ...]) -> str | None:
    for item in metadata:
        if isinstance(item, RelationName):
            return str(item)
        if isinstance(item, str):
            return item
    return None


def _gate_metadata(metadata: tuple[object, ...]) -> bool:
    select = next((item for item in metadata if isinstance(item, Select)), None)
    return True if select is None else bool(select.gate)


def callable_key(fn: object) -> tuple[int, int] | tuple[int, None]:
    """Stable lookup key for a callable used as a node reference."""
    if inspect.ismethod(fn):
        return (id(fn.__self__), id(fn.__func__))
    return (id(fn), None)


def _target_for_annotations(fn: NodeCallable) -> object:
    if inspect.isfunction(fn) or inspect.ismethod(fn):
        return fn
    return type(fn).__call__


def normalize_provenance(
    value: RelationName | str | bool | None,
) -> str | None:
    """Normalize the node-level ``provenance=`` default relation."""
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


def _make_callable_wrapper(
    fn: NodeCallable,
    target: object,
) -> _PreparedNode:
    """Validate and wrap a typed callable for the node-first surface."""
    try:
        hints = get_type_hints(target, include_extras=True)
    except Exception as exc:  # noqa: BLE001 - surface the annotation problem
        raise TypeError(
            f"Flow.node: cannot resolve annotations for {fn!r}: {exc}"
        ) from exc
    try:
        signature = inspect.signature(fn)
    except (TypeError, ValueError) as exc:
        raise TypeError(f"Flow.node: cannot inspect callable {fn!r}: {exc}") from exc

    relations: dict[str, str | None] = {}
    gated: dict[str, bool] = {}
    for param in signature.parameters.values():
        if param.kind in (
            inspect.Parameter.VAR_POSITIONAL,
            inspect.Parameter.VAR_KEYWORD,
        ):
            raise TypeError(
                "Flow.node: node callables cannot use *args/**kwargs; "
                "declare typed artifact/resource parameters explicitly"
            )
        if param.name in _RESERVED_PARAMS:
            raise TypeError(
                f"Flow.node: parameter name {param.name!r} is reserved; "
                "name the typed input explicitly (artifact type + parameter name)"
            )
        annotation: object = hints.get(param.name, param.annotation)
        if annotation is inspect.Parameter.empty or annotation is Any:
            raise TypeError(
                f"Flow.node: parameter {param.name!r} on {fn!r} needs "
                "a type annotation (artifact or resource type)"
            )
        if _is_bare_artifact(annotation):
            raise TypeError(
                f"Flow.node: parameter {param.name!r} on {fn!r} uses bare "
                "Artifact; annotate the artifact type as Artifact[Model]"
            )
        if _is_forbidden(annotation):
            raise TypeError(
                f"Flow.node: parameter {param.name!r} on {fn!r} uses a "
                "low-level Context/Effects/Event object; nodes are typed "
                "functions over artifacts and injected resources"
            )
        _base, metadata = _annotation_metadata(annotation)
        relations[param.name] = _relation_metadata(metadata)
        gated[param.name] = _gate_metadata(metadata)

    return_annotation: object = hints.get("return", signature.return_annotation)
    if return_annotation is inspect.Signature.empty or return_annotation is Any:
        raise TypeError(
            f"Flow.node: {fn!r} needs a return annotation naming the "
            "artifact model(s) it produces (or Artifact/Human/Linked/Outbox)"
        )

    name = getattr(fn, "__name__", None) or type(fn).__name__

    async def invoke(*args: object, **kwargs: object) -> object:
        result = fn(*args, **kwargs)
        if inspect.isawaitable(result):
            result = await cast(Awaitable[object], result)
        return result

    wrapper = cast(Any, invoke)
    wrapper.__name__ = name
    wrapper.__qualname__ = getattr(fn, "__qualname__", name)
    wrapper.__doc__ = getattr(fn, "__doc__", None)
    wrapper.__module__ = getattr(fn, "__module__", invoke.__module__)
    wrapper.__signature__ = signature
    wrapper.__annotations__ = dict(hints)

    if return_uses_change_instruction(invoke):
        raise TypeError(
            "Flow.node: return instructions (Ensure/Emit/Edit/Drop/Relate/"
            "Ask/Act/Resume/Patch) are not part of the node-first flow API; "
            "return artifact model(s), Artifact, Human, Linked or Outbox"
        )
    info = _return_info(return_annotation)
    if info is None or not info.produces:
        raise TypeError(
            f"Flow.node: {fn!r} must return a Pydantic artifact model "
            "(or tuple/list/optional of them, or Artifact[T], Linked[T], "
            "Human[Answer], Outbox[Payload])"
        )
    return _PreparedNode(
        wrapped=invoke,
        return_annotation=return_annotation,
        produces=info.produces,
        human_answers=info.human_answers,
        deletes=info.deletes,
        relations=relations,
        gated=gated,
    )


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


class BaseNode(Step):
    """A Step whose result application/links come from the node contract."""

    _func: NodeCallable
    _return_annotation: object = None
    _param_relations: dict[str, str | None] = {}
    _param_gated: dict[str, bool] = {}
    _default_relation: str | None = None
    _human_answers: tuple[type[BaseModel], ...] = ()
    _human_marker_base: str = ""

    @classmethod
    def from_callable(
        cls,
        fn: NodeCallable,
        *,
        name: str | None = None,
        selects: ParamSelects | None = None,
        provenance: RelationName | str | bool | None = DERIVED_FROM,
    ) -> BaseNode:
        """Build a reusable BaseNode from a typed callable (recipe helper)."""
        _wrapped, node_step, _gates = build_node_step(
            fn, selects=selects, provenance=provenance
        )
        if name is not None:
            node_step.name = name
        return node_step

    def _apply_result(
        self,
        result: object,
        effects: Effects,
        call: StepInvocation | None = None,
    ) -> None:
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
        self._apply_node_provenance(effects, created, call, skip_ids=set(deleted))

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
        call: StepInvocation | None,
        created: list[str],
    ) -> None:
        answer_type = _human_answer_type(result, annotation)
        marker = f"{self._human_marker_base}:{type_id_of(answer_type)}"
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
        self,
        result: Outbox[Any],
        effects: Effects,
        created: list[str],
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
                f"Deleted[{expected_type.__name__}] target {target_id!r} "
                f"is {type(current.data).__name__}"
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
        call: StepInvocation | None,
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
            expected = result.expected_version
            if expected is None:
                current = effects._context.get(result.id)
                expected = current.version if current is not None else None
            effects.operations.append(
                UpdatePatch(result.id, result.data, expected_version=expected)
            )
            created.append(result.id)
            return
        if isinstance(result, Deleted):
            self._apply_deleted(result, annotation, effects, created, deleted)
            return
        if isinstance(result, Artifact):
            if not isinstance(result.data, BaseModel):
                raise TypeError(
                    "Flow.node: returning Artifact requires a Pydantic "
                    f"model payload, got {type(result.data).__name__}"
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
            before = len(effects.operations)
            super()._apply_result(result, effects, call)
            created.extend(self._created_ids_since(effects, before))
            return
        # Legacy library recipe classes subclass BaseNode and may still use
        # the low-level instruction results internally.  User-authored
        # callables can never reach here with these types: registration
        # rejects instruction return annotations.
        if isinstance(
            result,
            (Emit, Ensure, Edit, Drop, Relate, Ask, Act, Resume, Handle, Patch),
        ):
            before = len(effects.operations)
            super()._apply_result(result, effects, call)
            created.extend(self._created_ids_since(effects, before))
            return
        raise TypeError(
            "Flow.node: nodes must return an artifact model, Artifact, "
            f"Linked, Human, Outbox or Deleted, got {type(result).__name__}; "
            "Ensure/Emit/Edit/Drop/Relate/Ask/Act instructions belong to "
            "the low-level step API"
        )

    def _apply_node_provenance(
        self,
        effects: Effects,
        created: list[str],
        call: StepInvocation | None,
        *,
        skip_ids: set[str] | None = None,
    ) -> None:
        if not created or call is None:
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


class _HumanAnswerStep(Step):
    """Bridge: answered Human PendingQuestion -> typed Answer artifact."""

    def __init__(self, answer_type: type[BaseModel], marker: str) -> None:
        self.answer_type = answer_type
        self.marker = marker
        self._marker = marker
        cond = self._matches
        super().__init__(
            produces=answer_type,
            select=Consume(PendingQuestion, condition=cond),
            provenance=None,
        )
        self.name = f"human-answer:{answer_type.__name__}"

    def _matches(self, artifact: Artifact[Any]) -> bool:
        data = artifact.data
        return (
            isinstance(data, PendingQuestion)
            and data.answered
            and data.notes.get(_HUMAN_NOTES_KEY) == self.marker
        )

    async def run(self, call: StepInvocation) -> None:
        question = call.trigger
        if question is None or not isinstance(question.data, PendingQuestion):
            return None
        answer = self.answer_type.model_validate(question.data.resolution_data or {})
        handle = call.effects.create(answer, id=f"human:{question.id}")
        call.effects.link(handle.id, str(DERIVED_FROM), question.id)
        return None


def make_human_bridge(
    node_step: Step,
    answer_type: type[BaseModel],
    *,
    index: int = 0,
) -> tuple[Consume, Step]:
    """Return ``(consume, bridge_step)`` for one Human answer type."""
    marker_base = getattr(node_step, "_human_marker_base", "")
    marker = f"{marker_base}:{type_id_of(answer_type)}"
    bridge = _HumanAnswerStep(answer_type, marker)
    bridge.name = f"{node_step.name}:human:{answer_type.__name__}:{index}"
    consume = Consume(
        PendingQuestion,
        condition=lambda artifact: (
            isinstance(artifact.data, PendingQuestion)
            and artifact.data.answered
            and artifact.data.notes.get(_HUMAN_NOTES_KEY) == marker
        ),
    )
    return consume, bridge


def prepare_node(fn: object) -> _PreparedNode:
    """Validate a node callable and return wrapper, outputs and metadata."""
    if inspect.isclass(fn):
        raise TypeError(
            "Flow.node: pass a function, bound method or callable instance, "
            "not a class; construct the class and pass the instance or "
            "instance.method instead"
        )
    if isinstance(fn, Step):
        raise TypeError(
            "Flow.node: pass a typed callable, not a low-level Step; "
            "the node contract is derived from its signature"
        )
    if not callable(fn):
        raise TypeError(f"Flow.node: expected a callable node, got {type(fn).__name__}")
    call = cast(NodeCallable, fn)
    target = _target_for_annotations(call)
    return _make_callable_wrapper(call, target)


def build_node_step(
    fn: NodeCallable,
    *,
    selects: ParamSelects | None = None,
    provenance: RelationName | str | bool | None = DERIVED_FROM,
    scope: Scope | str | None = None,
) -> tuple[NodeCallable, BaseNode, tuple[Consume, ...]]:
    """Return the callable wrapper, Step and gate contracts."""
    prepared = prepare_node(fn)
    wrapped = prepared.wrapped
    name = getattr(wrapped, "__name__", "BaseNode")
    node_step = BaseNode(
        produces=prepared.produces,
        deletes=prepared.deletes,
        provenance=None,
        scope=scope,
        once=True,
    )
    node_step.name = name
    node_step._func = wrapped
    node_step._return_annotation = prepared.return_annotation
    node_step._param_relations = prepared.relations
    node_step._param_gated = prepared.gated
    node_step._default_relation = normalize_provenance(provenance)
    node_step._human_answers = prepared.human_answers
    node_step._human_marker_base = ""
    param_selects = _normalize_param_selects(selects)
    if param_selects is not None:
        _param_types(wrapped, param_selects, step_name=name)
        mapped = _merge_param_selects(wrapped, param_selects) or ()
        node_step.param_selects = dict(param_selects)
        node_step.selects = tuple(Select.from_consume(item) for item in mapped)
        for param_name, select in param_selects.items():
            node_step._param_gated[param_name] = bool(select.gate)
    else:
        derived = Step._derive_consumes(wrapped)
        node_step.selects = (
            tuple(Select.from_consume(consume) for consume in derived)
            if derived is not None
            else None
        )
    gates = node_step.gate_specs() or ()
    if not any(consume.artifact_type is not None for consume in gates):
        raise TypeError(
            f"Flow.node: {fn!r} has no typed artifact input; a node needs "
            "at least one artifact parameter to wake on"
        )
    return wrapped, node_step, gates


def infer_seed(step: Step, seed: type[BaseModel] | None = None) -> type[BaseModel]:
    """Infer the pipeline input type from a start node's gated inputs."""
    gates = [
        consume
        for consume in (step.gate_specs() or ())
        if consume.artifact_type is not None
        and getattr(consume, "required", True)
        and not getattr(consume, "collection", False)
    ]
    types_ = tuple(dict.fromkeys(item.artifact_type for item in gates))
    if seed is not None:
        if not isinstance(seed, type) or not issubclass(seed, BaseModel):
            raise TypeError("Flow.start: seed= must be a Pydantic model class")
        all_types = tuple(
            dict.fromkeys(
                item.artifact_type
                for item in (step.gate_specs() or ())
                if item.artifact_type is not None
            )
        )
        if seed not in all_types:
            names = (
                ", ".join(getattr(t, "__name__", str(t)) for t in all_types) or "none"
            )
            raise TypeError(
                f"Flow.start: start node {step.name!r} does not read "
                f"{seed.__name__} (typed inputs: {names})"
            )
        return seed
    if len(types_) == 1:
        return cast(type[BaseModel], types_[0])
    names = ", ".join(getattr(t, "__name__", str(t)) for t in types_) or "none"
    raise TypeError(
        f"Flow.start: cannot infer one seed type for start node "
        f"{step.name!r} (required artifact inputs: {names}); annotate extra "
        "inputs as read-only with Select.read_only() or pass seed=Model"
    )


def infer_answer(step: Step, answer: type[BaseModel] | None = None) -> type[BaseModel]:
    """Infer the pipeline output type from a finish node's produces."""
    produced = tuple(step.produces or ())
    if answer is not None:
        if not isinstance(answer, type) or not issubclass(answer, BaseModel):
            raise TypeError("Flow.finish: answer= must be a Pydantic model class")
        if answer not in produced:
            names = (
                ", ".join(getattr(t, "__name__", str(t)) for t in produced) or "none"
            )
            raise TypeError(
                f"Flow.finish: finish node {step.name!r} does not produce "
                f"{answer.__name__} (produces: {names})"
            )
        return answer
    if len(produced) == 1:
        return produced[0]
    names = ", ".join(getattr(t, "__name__", str(t)) for t in produced) or "none"
    raise TypeError(
        f"Flow.finish: cannot infer one answer type for finish node "
        f"{step.name!r} (produces: {names}); pass answer=Model"
    )


__all__ = [
    "BaseNode",
    "build_node_step",
    "callable_key",
    "infer_answer",
    "infer_seed",
    "make_human_bridge",
    "normalize_provenance",
    "prepare_node",
]
