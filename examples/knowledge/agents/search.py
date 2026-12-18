"""Fan-out, text and spreadsheet materialization."""

from __future__ import annotations

from reactifact import Artifact, Context, Linked
from reactifact.recipes import search_sources as search_source_refs
from reactifact.recipes import source_ref_id
from reactifact.sources import SourceRef

from ..models import ResearchTurn, SearchDone, Spreadsheet, TypedDoc
from .common import SCOUT_LIMIT


async def search_sources(
    context: Context,
    turn: ResearchTurn,
    searches: list[Artifact[SearchDone]],
) -> tuple[list[Artifact[SourceRef]], Artifact[SearchDone]] | None:
    """Fan-out over all configured sources, with idempotency (§24, §42)."""
    if any(done.data.query_id == turn.query_id for done in searches):
        return None
    refs = await search_source_refs(
        context,
        turn.text,
        owner_id=turn.query_id,
        limit=SCOUT_LIMIT,
        on_start=lambda sid: context.announce(
            f"Searching for information in source «{sid}»...",
            kind="status",
            source=sid,
        ),
        on_count=lambda sid, n: context.announce(
            f"Found {n} matches in «{sid}»",
            kind="status",
            count=n,
            source=sid,
        ),
    )
    artifacts = [Artifact(ref, id=source_ref_id(ref, turn.query_id)) for ref in refs]
    done = Artifact(SearchDone(query_id=turn.query_id), id=f"scouted:{turn.query_id}")
    return artifacts, done


async def resolve_text(
    context: Context,
    ref_artifact: Artifact[SourceRef],
) -> Linked[Artifact[TypedDoc]] | None:
    """Lazy materialization of a text ref (§6); text documents only."""
    ref = ref_artifact.data
    source = context.resources.get_source(ref.source_id)
    if source is None:
        return None
    context.announce(
        f"Reading document «{ref.locator}» from {ref.source_id}...",
        kind="status",
        source=ref.source_id,
        path=ref.locator,
    )
    try:
        content = await source.resolve(ref)
    except Exception:  # noqa: BLE001 — an unreadable source is omitted
        return None
    doc = TypedDoc(
        source_id=ref.source_id,
        path=ref.locator,
        content=str(content),
        query_id=ref.query_id,
        score=ref.score or 0.0,
    )
    return Linked(
        Artifact(doc, id=f"resolved:{ref_artifact.id}"),
        links=(("resolved_from", ref_artifact),),
    )


async def resolve_table(
    context: Context,
    ref_artifact: Artifact[SourceRef],
) -> Linked[Artifact[Spreadsheet]] | None:
    """Spreadsheet: structured data stays structured, not text (§29)."""
    ref = ref_artifact.data
    source = context.resources.get_source(ref.source_id)
    if source is None:
        return None
    context.announce(
        f"Reading spreadsheet «{ref.locator}» from {ref.source_id}...",
        kind="status",
        source=ref.source_id,
        path=ref.locator,
    )
    try:
        payload = await source.resolve(ref)
    except Exception:  # noqa: BLE001 — an unreadable source is omitted
        return None
    columns = list(payload.get("columns", []))
    rows = [list(row) for row in payload.get("rows", [])]
    sheet_id = f"sheet:{ref.stable_id()}"
    return Linked(
        Artifact(
            Spreadsheet(
                source_id=ref.source_id,
                path=ref.locator,
                columns=columns,
                rows=rows,
                query_id=ref.query_id,
            ),
            id=sheet_id,
        ),
        links=(("materialized_from", ref_artifact),),
    )


__all__ = ["resolve_table", "resolve_text", "search_sources"]
