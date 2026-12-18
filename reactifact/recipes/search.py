"""recipes — ready-made search fan-out on typed ``Flow`` (§8, §24, §42).

``search_sources`` is the pure part: it queries every configured source and
returns the ranked, scoped ``SourceRef``s. ``add_search_sources`` mounts the
typed Flow node: it wakes on a source artifact, runs the pure search, and
creates idempotent ``SourceRef`` artifacts under stable
``ref:{stable_id}:{owner_id}`` ids.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any, TypeVar

from pydantic import BaseModel

from ..artifacts import Artifact
from ..context import Context
from ..flow import Flow, FlowStage, NodeHandle, Port
from ..sources import SourceRef

T = TypeVar("T", bound=BaseModel)


#: The stable id `add_search_sources` gives a ref for `owner_id`.
def source_ref_id(ref: SourceRef, owner_id: str) -> str:
    return f"ref:{ref.stable_id()}:{owner_id}"


async def search_sources(
    context: Context,
    query: str,
    owner_id: str,
    *,
    limit: int = 5,
    query_id: str | None = None,
    extra_metadata: dict[str, Any] | None = None,
    on_start: Callable[[str], None] | None = None,
    on_count: Callable[[str, int], None] | None = None,
) -> list[SourceRef]:
    """Fan out over every configured source and return the scoped refs.

    Pure: this function does not touch the effect slot. `on_start` / `on_count`
    receive each source's id and hit count for progress announces.
    """
    refs: list[SourceRef] = []
    for source in context.resources.sources.values():
        if on_start is not None:
            on_start(source.source_id)
        found = await source.asearch(query, limit=limit)
        if on_count is not None:
            on_count(source.source_id, len(found))
        refs.extend(found)
    refs.sort(key=lambda r: r.score or 0.0, reverse=True)

    scoped_refs: list[SourceRef] = []
    for ref in refs[:limit]:
        scoped_refs.append(
            ref.model_copy(
                update={
                    "metadata": {
                        **ref.metadata,
                        "owner_id": owner_id,
                        **(extra_metadata or {}),
                    },
                    "query_id": query_id if query_id is not None else owner_id,
                }
            )
        )
    return scoped_refs


def _default_query(artifact: Artifact[Any]) -> str:
    text = getattr(artifact.data, "text", "")
    return text if isinstance(text, str) else str(text)


def _resolve_value(
    value: Any,
    artifact: Artifact[Any],
    name: str,
) -> Any:
    if callable(value):
        return value(artifact)
    if value is None:
        return None
    return value


def add_search_sources(
    flow: Flow | FlowStage,
    *,
    source: Port[T] | NodeHandle[T],
    query: Callable[[Artifact[T]], str] | None = None,
    owner_id: str | Callable[[Artifact[T]], str] | None = None,
    limit: int = 5,
    query_id: str | Callable[[Artifact[T]], str] | None = None,
    extra_metadata: Mapping[str, Any]
    | Callable[[Artifact[T]], Mapping[str, Any]]
    | None = None,
    on_start: Callable[[str], None] | None = None,
    on_count: Callable[[str, int], None] | None = None,
    provenance: Any = None,
    name: str = "search",
) -> Port[SourceRef]:
    """Mount source fan-out on ``flow`` and return the typed ``SourceRef`` port.

    ``query`` defaults to the source artifact's ``text`` field; ``owner_id``
    defaults to the source artifact id. ``query``/``owner_id``/``query_id``/
    ``extra_metadata`` may be values or callables receiving the source
    ``Artifact``; generated refs are idempotent by owner.
    """
    if limit < 1:
        raise ValueError("limit must be >= 1")
    source_port = source.created if isinstance(source, NodeHandle) else source
    source_model: Any = source_port.base_model
    query_fn = query or _default_query

    def owner_for(artifact: Artifact[Any]) -> str:
        resolved = _resolve_value(owner_id, artifact, "owner_id")
        if resolved is None:
            return artifact.id
        if not isinstance(resolved, str) or not resolved:
            raise TypeError("owner_id must resolve to a non-empty string")
        return resolved

    async def search_node(
        context: Context,
        query_art: Artifact[Any] | None,
    ) -> list[Artifact[SourceRef]] | None:
        if query_art is None:
            return None
        owner = owner_for(query_art)
        owner_query_id = _resolve_value(query_id, query_art, "query_id")
        metadata = _resolve_value(extra_metadata, query_art, "extra_metadata")
        refs = await search_sources(
            context,
            query_fn(query_art),
            owner,
            limit=limit,
            query_id=owner_query_id,
            extra_metadata=dict(metadata) if metadata is not None else None,
            on_start=on_start,
            on_count=on_count,
        )
        if not refs:
            return None
        return [Artifact(ref, id=source_ref_id(ref, owner)) for ref in refs]

    artifact: Any = Artifact
    search_node.__annotations__ = {
        "context": Context,
        "query_art": artifact[source_model] | None,
        "return": list[artifact[SourceRef]] | None,
    }
    node = flow.node(
        search_node,
        name=name,
        inputs={"query_art": source_port},
        provenance=provenance,
    )
    return node.case(SourceRef)


__all__ = ["add_search_sources", "search_sources", "source_ref_id"]
