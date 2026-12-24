"""The fintech audit pipeline: retrieve → materialize → compute → verify → answer.

The figures (`Spend`, `Variance`) are computed in plain Python from a
materialized `Table` — the model never produces a number (§67). Every derived
artifact links to what it was derived from, so `reactifact.audit.build_report`
can walk the chain to an auditable record.
"""

from __future__ import annotations

from typing import Any

from reactifact import Artifact, Context, Linked
from reactifact.capture import SourceCapture, build_capture
from reactifact.recipes import search_sources as search_source_refs
from reactifact.recipes import source_ref_id
from reactifact.sources import SourceRef

from examples.fintech_audit.models import (
    AuditAnswer,
    Policy,
    Question,
    Spend,
    Table,
    Variance,
)

#: Variance above this fraction of budget requires CFO approval (see policy.md).
POLICY_THRESHOLD = 0.10


async def search_sources(
    context: Context,
    question: Artifact[Question],
) -> list[Artifact[SourceRef]]:
    """Query the configured sources and emit ranked, scoped `SourceRef`s."""
    refs = await search_source_refs(
        context,
        question.data.text,
        owner_id=question.id,
        limit=5,
    )
    return [Artifact(ref, id=source_ref_id(ref, question.id)) for ref in refs]


async def materialize(
    context: Context, ref: Artifact[SourceRef]
) -> (
    tuple[
        Linked[Artifact[SourceCapture]],
        Linked[Artifact[Table]] | Linked[Artifact[Policy]],
    ]
    | None
):
    """Resolve a `SourceRef` into a captured `Table` (CSV) or `Policy` (Markdown)."""
    source = context.resources.get_source(ref.data.source_id)
    if source is None:
        return None
    try:
        resolution = await source.resolve_captured(ref.data)
    except Exception:  # a missing/unreadable source is a None, not a crash
        return None

    doc_id = f"doc:{ref.data.locator}"
    capture_id = f"capture:{doc_id}"
    capture = build_capture(
        source_id=ref.data.source_id,
        locator=ref.data.locator,
        fragment=ref.data.fragment,
        resolution=resolution,
        extractor=source.capture_identity(ref.data),
        retrieval={
            "source_id": ref.data.source_id,
            "locator": ref.data.locator,
        },
    )
    capture_result = Linked(
        Artifact(capture, id=capture_id),
        links=[("materialized_from", ref)],
    )
    doc_links: list[tuple[str, Any]] = [
        ("materialized_from", ref),
        ("extracted_from", capture_id),
    ]
    content = resolution.content
    if ref.data.metadata.get("structured") and isinstance(content, dict):
        table = Table(
            columns=list(content.get("columns", [])),
            rows=list(content.get("rows", [])),
            locator=ref.data.locator,
        )
        return (
            capture_result,
            Linked(Artifact(table, id=doc_id), links=doc_links),
        )
    policy = Policy(text=str(content), locator=ref.data.locator)
    return (
        capture_result,
        Linked(Artifact(policy, id=doc_id), links=doc_links),
    )


def _cell(table: Table, row: list[str], column: str) -> str | None:
    try:
        index = table.columns.index(column)
    except ValueError:
        return None
    return row[index] if index < len(row) else None


def _budget_for(table: Table, category: str) -> float | None:
    for row in table.rows:
        if _cell(table, row, "category") == category:
            value = _cell(table, row, "budget_usd")
            return float(value) if value is not None else None
    return None


async def compute_spend(
    table: Artifact[Table],
    question: Artifact[Question],
) -> Linked[Artifact[Spend]] | None:
    """Sums `cloud` spend by month — deterministic arithmetic, not a model."""
    if not table.data.locator.endswith("transactions.csv"):
        return None
    by_month: dict[str, float] = {}
    total = 0.0
    for row in table.data.rows:
        if _cell(table.data, row, "category") != "cloud":
            continue
        amount = _cell(table.data, row, "amount_usd")
        month = _cell(table.data, row, "month")
        if amount is None or month is None:
            continue
        total += float(amount)
        by_month[month] = by_month.get(month, 0.0) + float(amount)

    return Linked(
        Artifact(
            Spend(category="cloud", total=total, by_month=by_month),
            id=f"spend:{question.id}",
        ),
        links=[("calculated_from", table)],
    )


async def compute_variance(
    spend: Artifact[Spend],
    question: Artifact[Question],
    tables: list[Artifact[Table]],
) -> Linked[Artifact[Variance]] | None:
    """Actual vs budget, and whether the variance crosses the policy line."""
    budget_table = next(
        (table for table in tables if table.data.locator.endswith("budget.csv")),
        None,
    )
    if budget_table is None:
        return None
    budget = _budget_for(budget_table.data, spend.data.category)
    if budget is None:
        return None

    actual = spend.data.total
    pct = (actual - budget) / budget if budget else 0.0
    return Linked(
        Artifact(
            Variance(
                category=spend.data.category,
                actual=actual,
                budget=budget,
                pct=pct,
                threshold=POLICY_THRESHOLD,
                within_policy=abs(pct) <= POLICY_THRESHOLD,
            ),
            id=f"variance:{question.id}",
        ),
        links=[
            ("calculated_from", spend),
            ("calculated_from", budget_table),
        ],
    )


def _citations(context: Context, variance: Artifact[Variance]) -> list[str]:
    """Every source locator in the variance's provenance chain (all edges)."""
    locators: list[str] = []
    visited = {variance.id}
    queue = [variance.id]
    while queue:
        current = queue.pop(0)
        for rel in context.relations(source_id=current):
            artifact = context.get(rel.target_id)
            if artifact is None:
                continue
            locator = getattr(artifact.data, "locator", "")
            if isinstance(locator, str) and locator and locator not in locators:
                locators.append(locator)
            if rel.target_id not in visited:
                visited.add(rel.target_id)
                queue.append(rel.target_id)
    policy = context.latest(Policy)
    if policy is not None and policy.data.locator not in locators:
        locators.append(policy.data.locator)
    return locators


async def answer(
    context: Context,
    variance: Artifact[Variance],
    question: Artifact[Question],
) -> Linked[Artifact[AuditAnswer]]:
    """States the computed figures in prose, citing the sources it rests on."""
    v = variance.data
    verdict = "exceeds" if not v.within_policy else "is within"
    text = (
        f"Q2 {v.category} spend was ${v.actual:,.0f} against a "
        f"${v.budget:,.0f} budget ({v.pct:+.1%}) — {verdict} the "
        f"{v.threshold:.0%} policy threshold."
    )
    if not v.within_policy:
        text += " CFO approval is required before the quarter is closed."

    links: list[tuple[str, Any]] = [("supported_by", variance)]
    links.extend(
        ("supported_by", artifact)
        for artifact in context.related(variance.id, "calculated_from")
    )
    policy = context.latest(Policy)
    if policy is not None:
        links.append(("supported_by", policy))
    return Linked(
        Artifact(
            AuditAnswer(
                text=text,
                figures={"actual": v.actual, "budget": v.budget, "pct": v.pct},
                citations=_citations(context, variance),
            ),
            id=f"auditanswer:{question.id}",
        ),
        links=links,
    )


__all__ = [
    "POLICY_THRESHOLD",
    "answer",
    "compute_spend",
    "compute_variance",
    "materialize",
    "search_sources",
]
