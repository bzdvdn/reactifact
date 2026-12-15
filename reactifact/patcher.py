"""Core patch application (shared by the runtime and `Context.apply_patch`)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from .artifacts import ArtifactConflict, artifact_content_hash
from .commit import Commit, Write
from .patches import Create, Delete, Link, Patch, Unlink, Update

if TYPE_CHECKING:
    from .context import Context


def validate_patch_versions(context: Context, patch: Patch) -> None:
    """Check optimistic `expected_version` values before applying a patch."""
    projected: dict[str, int | None] = {}
    for op in patch.operations:
        if isinstance(op, Update):
            if op.artifact_id in projected:
                current = projected[op.artifact_id]
            else:
                artifact = context.get(op.artifact_id)
                current = artifact.version if artifact is not None else None
            if op.expected_version is not None and current != op.expected_version:
                raise ArtifactConflict(op.artifact_id, op.expected_version, current)
            projected[op.artifact_id] = (
                op.expected_version + 1
                if op.expected_version is not None
                else (current + 1 if current is not None else None)
            )
        elif isinstance(op, Create) and op.id is not None:
            if op.id in projected:
                current = projected[op.id]
            else:
                artifact = context.get(op.id)
                current = artifact.version if artifact is not None else None
            projected[op.id] = 0 if current is None else current + 1
        elif isinstance(op, Delete):
            projected[op.artifact_id] = None


def apply_operations(context: Context, patch: Patch, commit: Commit) -> list[Write]:
    """Apply a patch's operations to `context` and return its writes."""
    validate_patch_versions(context, patch)
    writes: list[Write] = []
    for op in patch.operations:
        if isinstance(op, Create):
            if op.id is not None and context.get(op.id) is not None:
                upserted = context.update(op.id, op.data)
                assert upserted is not None
                op.artifact_id = op.id
                writes.append(
                    Write(
                        op.id,
                        upserted.version,
                        "update",
                        artifact_content_hash(op.data),
                    )
                )
            else:
                created = context.create(op.data, id=op.id)
                op.artifact_id = created.id
                writes.append(
                    Write(
                        op.artifact_id,
                        created.version,
                        "create",
                        artifact_content_hash(op.data),
                    )
                )
        elif isinstance(op, Update):
            updated = context.update(op.artifact_id, op.new_data)
            if updated is not None:
                writes.append(
                    Write(
                        op.artifact_id,
                        updated.version,
                        "update",
                        artifact_content_hash(op.new_data),
                    )
                )
        elif isinstance(op, Delete):
            removed = context.get(op.artifact_id)
            version = removed.version if removed is not None else 0
            context.delete(op.artifact_id)
            writes.append(Write(op.artifact_id, version, "delete"))
        elif isinstance(op, Link):
            context.link(op.artifact_id, op.relation, op.target_id)
        elif isinstance(op, Unlink):
            context.unlink(op.artifact_id, op.relation, op.target_id)
        else:
            raise ValueError(f"Unknown operation: {op}")
    return writes


__all__ = ["apply_operations", "validate_patch_versions"]
