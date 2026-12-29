"""Apply node return values to the runtime effect slot and record provenance."""

from __future__ import annotations

import hashlib
import json
from typing import TYPE_CHECKING, Any, cast

from pydantic import BaseModel

from ...artifacts import Artifact
from ...decisions import record_decision
from ...effects import Effects
from ...interrupt import PendingAction, PendingQuestion
from ...patches import Update as UpdatePatch
from ...provenance import is_known_relation
from ...types import type_id_of
from ..primitives import Deleted, Deletion, Human, Linked, Outbox, Updated
from .params import _Call
from .signature import (
    _generic_arg,
    _human_answer_type,
    _is_model_type,
    _link_target_id,
    _normalize_link_relation,
    _result_annotation_parts,
)

if TYPE_CHECKING:
    from .node import CompiledNode

_HUMAN_NOTES_KEY = "__reactifact_human__"


def return_id(node: CompiledNode, data: Any, call: _Call) -> str | None:
    if not node.once or call.trigger is None:
        return None
    payload = json.dumps(
        data.model_dump(mode="json"), sort_keys=True, default=str
    ).encode("utf-8")
    digest = hashlib.sha256(payload).hexdigest()[:12]
    return f"{type(data).__name__.lower()}:{call.trigger.id}:{digest}"


def apply_human(
    node: CompiledNode,
    result: Human[Any],
    annotation: object,
    effects: Effects,
    call: _Call,
    created: list[str],
) -> None:
    answer_type = _human_answer_type(result, annotation)
    marker = f"{node._marker_base}:{type_id_of(answer_type)}"
    notes = dict(result.notes)
    notes[_HUMAN_NOTES_KEY] = marker
    data = PendingQuestion(
        question=result.question,
        kind=result.kind,
        notes=notes,
        resolution_schema=answer_type.model_json_schema(),
    )
    artifact_id = result.id or return_id(node, data, call)
    if artifact_id is not None:
        handle = effects.create_once(data, id=artifact_id)
    else:
        handle = effects.create(data)
    if handle is not None:
        created.append(handle.id)


def apply_outbox(
    node: CompiledNode, result: Outbox[Any], effects: Effects, created: list[str]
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


def apply_deleted(
    node: CompiledNode,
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
    if _is_model_type(expected_type) and not isinstance(current.data, expected_type):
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


def apply_node_result(
    node: CompiledNode,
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
            apply_node_result(
                node, item, effects, call, created, deleted, annotation=parts[index]
            )
        return
    if isinstance(result, Linked):
        before = len(created)
        inner = _generic_arg(annotation, Linked)
        apply_node_result(
            node, result.value, effects, call, created, deleted, annotation=inner
        )
        new_ids = created[before:]
        for relation, target in result.links:
            relation_name = _normalize_link_relation(relation)
            if not is_known_relation(relation_name):
                record_decision(
                    "unregistered_relation",
                    agent=node.name,
                    step=node.name,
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
        apply_human(node, result, annotation, effects, call, created)
        return
    if isinstance(result, Outbox):
        apply_outbox(node, result, effects, created)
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
        apply_deleted(node, result, annotation, effects, created, deleted)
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
            question_id = return_id(node, result, call)
            if question_id is not None:
                handle = effects.create_once(result, id=question_id)
            else:
                handle = effects.create(result)
            if handle is not None:
                created.append(handle.id)
            return
        handle = effects.create(cast(Any, result), id=return_id(node, result, call))
        created.append(handle.id)
        return
    raise TypeError(
        "Flow.node: nodes must return an artifact model, Artifact, "
        f"Linked, Human, Outbox, Deleted or Updated, got {type(result).__name__}"
    )


def apply_provenance(
    node: CompiledNode,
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
        relation = node._param_relations.get(param_name)
        if relation is None:
            if not node._param_gated.get(param_name, True):
                continue
            relation = node._default_relation
            if relation is None:
                continue
        if relation not in warned and not is_known_relation(relation):
            warned.add(relation)
            record_decision(
                "unregistered_relation",
                agent=node.name,
                step=node.name,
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


def apply_result(
    node: CompiledNode, result: object, effects: Effects, call: _Call
) -> None:
    created: list[str] = []
    deleted: list[str] = []
    apply_node_result(
        node,
        result,
        effects,
        call,
        created,
        deleted,
        annotation=node._return_annotation,
    )
    apply_provenance(node, effects, created, call, skip_ids=set(deleted))
