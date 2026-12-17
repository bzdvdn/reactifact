"""estimate stage — deterministic catalog pricing (no LLM) → approval."""

from __future__ import annotations

from reactifact import Artifact, Progress
from reactifact.flow.nodes import BaseNode

from ...models import Project
from ...services.catalog import Catalog
from ...services.estimate import build_estimate, qa_budget_warning


async def _estimate_stage(
    project: Artifact[Project],
    catalog: Catalog,
    progress: Progress,
) -> Artifact[Project] | None:
    """Estimate — deterministically, via the catalog (no LLM) → final_approval."""
    if project.data.stage != "estimate":
        return None
    if project.data.estimate is not None:
        return None
    progress("Считаю смету…")
    estimate = build_estimate(project.data.plan, catalog)
    estimate.warnings.extend(qa_budget_warning(estimate, project.data.info.budget))
    return Artifact(
        project.data.model_copy(
            update={"estimate": estimate, "stage": "final_approval"}
        ),
        id=project.id,
    )


estimate_stage = BaseNode.from_callable(_estimate_stage, name="estimate_stage")

__all__ = ["estimate_stage"]
