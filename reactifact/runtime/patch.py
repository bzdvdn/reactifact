"""Patch validation and application for the runtime (effects → commit)."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from ..artifacts import ArtifactConflict
from ..commit import Commit, Write
from ..context import Context
from ..guardrails import GuardrailViolation
from ..patcher import apply_operations
from ..patches import Create, Delete, Patch, Update


class PatchApplicator:
    """Validate, authorize, guardrail and apply a patch to a Context."""

    def __init__(self, context: Context) -> None:
        self.context = context

    def validate_types(self, patch: Patch, group: Any) -> None:
        """Check that every Create matches the group steps' `produces`."""
        if group.steps is None:
            return
        allowed_types: set[type] = set()
        steps = list(group.steps)
        if group.fallback_step is not None:
            steps.append(group.fallback_step)
        for step in steps:
            if step.produces:
                allowed_types.update(step.produces)
            else:
                if step.artifact_type is not None:
                    allowed_types.add(step.artifact_type)
                allowed_types.update((step.produces or ())[1:])
        if not allowed_types:
            return
        # Deletion is the content-free audit marker emitted by the typed
        # ``Deleted[T]`` result primitive; it is allowed as a system artifact
        # alongside whichever node types a step declares.
        from ..expectations import ExpectationResult, QuarantineMarker
        from ..flow.primitives import Deletion

        allowed_types.add(Deletion)
        # Flagged/quarantined expectations record system result/marker
        # artifacts alongside the node's declared outputs (same role as the
        # Deletion marker).
        allowed_types.add(ExpectationResult)
        allowed_types.add(QuarantineMarker)
        for op in patch.operations:
            if isinstance(op, Create) and type(op.data) not in allowed_types:
                raise ValueError(
                    f"Group '{group.name}' created artifact of type "
                    f"{type(op.data).__name__}, which is not declared in "
                    f"produces: {[t.__name__ for t in allowed_types]}. Declare "
                    "it via the step's `produces=(...)` (or by `produces` itself)."
                )

    def enforce_authorization(self, patch: Patch) -> None:
        """Gate each Create/Update/Delete against the principal's policy (§57)."""
        resources = self.context.resources
        if resources.authorizer is None:
            return
        for op in patch.operations:
            if isinstance(op, Create):
                resources.require_authorized("create", type(op.data).__name__)
            elif isinstance(op, Update):
                resources.require_authorized("update", type(op.new_data).__name__)
            elif isinstance(op, Delete):
                resources.require_authorized(
                    "delete", getattr(op, "data_type", "") or "artifact"
                )

    def apply_guardrails(self, patch: Patch) -> Patch:
        """Check/rewrite Create/Update; block the turn on a violation (§57)."""
        policy = self.context.resources.guardrails
        if policy is None:
            return patch
        metrics = self.context.resources.metrics
        for op in patch.operations:
            if isinstance(op, Create):
                data = op.data
            elif isinstance(op, Update):
                data = op.new_data
            else:
                continue
            decision = policy.evaluate(data, self.context)
            if decision.action == "allow":
                continue
            resource = type(data).__name__
            metrics.increment(
                "reactifact_guardrail_triggered_total",
                guardrail=decision.guardrail or "guardrail",
                action=decision.action,
                type=resource,
            )
            if decision.action == "redact" and decision.data is not None:
                if isinstance(op, Create):
                    op.data = decision.data
                else:
                    op.new_data = decision.data
                continue
            if decision.action in ("redact", "flag"):
                continue
            raise GuardrailViolation(
                decision.guardrail or "guardrail", decision.reason, resource
            )
        return patch

    def validate_versions(self, patches: Iterable[Patch]) -> None:
        """Validate `expected_version` checks for a whole generation, up front.

        Tracks projected versions across the generation's patches, so two
        writers that both expect the same version conflict **before** the first
        commit — a failed generation leaves the context untouched. A `Create`
        with an existing id is treated as an update (that is how
        `PatchApplicator.apply` applies it).
        """
        projected: dict[str, int | None] = {}
        for patch in patches:
            for op in patch.operations:
                if isinstance(op, Update):
                    if op.artifact_id in projected:
                        current = projected[op.artifact_id]
                    else:
                        artifact = self.context.get(op.artifact_id)
                        current = artifact.version if artifact is not None else None
                    if (
                        op.expected_version is not None
                        and current != op.expected_version
                    ):
                        raise ArtifactConflict(
                            op.artifact_id, op.expected_version, current
                        )
                    projected[op.artifact_id] = (
                        op.expected_version + 1
                        if op.expected_version is not None
                        else (current + 1 if current is not None else None)
                    )
                elif isinstance(op, Create) and op.id is not None:
                    if op.id in projected:
                        current = projected[op.id]
                    else:
                        artifact = self.context.get(op.id)
                        current = artifact.version if artifact is not None else None
                    projected[op.id] = 0 if current is None else current + 1
                elif isinstance(op, Delete):
                    projected[op.artifact_id] = None

    def apply(self, patch: Patch, commit: Commit) -> list[Write]:
        """Apply a patch's operations to the Context and return its writes."""
        return apply_operations(self.context, patch, commit)


__all__ = ["PatchApplicator"]
