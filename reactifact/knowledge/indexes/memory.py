"""In-memory index — for tests, dry-runs, and tiny datasets."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from ..models import Chunk, SearchHit
from .acl import acl_visible
from .base import check_dimensions, chunk_point_id
from .keyword import bm25_scores, tokenize
from .math import _dot, _vector_norm, clamp


def _matches(metadata: Mapping[str, object], filters: Mapping[str, str] | None) -> bool:
    if not filters:
        return True
    return all(str(metadata.get(key)) == value for key, value in filters.items())


@dataclass
class _Point:
    source_id: str
    artifact_hash: str
    chunk: Chunk
    vector: list[float]
    norm: float


@dataclass
class MemoryIndex:
    """Stores `(chunk, vector)` pairs in memory for the process lifetime."""

    points: dict[str, _Point] = field(default_factory=dict)
    _dimensions: int | None = field(default=None, init=False, repr=False, compare=False)

    async def upsert(
        self,
        chunk: Chunk,
        vector: list[float],
        *,
        source_id: str,
        artifact_hash: str,
    ) -> None:
        """Insert or replace one point (idempotent by deterministic id)."""
        self._dimensions = check_dimensions(self._dimensions, vector, backend="memory")
        pid = str(chunk_point_id(chunk))
        self.points[pid] = _Point(
            source_id=source_id,
            artifact_hash=artifact_hash,
            chunk=chunk,
            vector=vector,
            norm=_vector_norm(vector),
        )

    async def reconcile(
        self,
        source_id: str,
        current: Mapping[str, str],
    ) -> None:
        """Delete points for this source that are no longer current."""
        stale = [
            pid
            for pid, point in self.points.items()
            if point.source_id == source_id
            and (
                point.chunk.source_uri not in current
                or current[point.chunk.source_uri] != point.artifact_hash
            )
        ]
        for pid in stale:
            del self.points[pid]

    async def count(self) -> int:
        """Number of stored points."""
        return len(self.points)

    def entries(self) -> list[tuple[Chunk, list[float]]]:
        """Every stored chunk and vector (for inspection/tests)."""
        return [(point.chunk, point.vector) for point in self.points.values()]

    async def search(
        self,
        vector: list[float],
        *,
        top_k: int = 5,
        filters: Mapping[str, str] | None = None,
        principals: Sequence[str] | None = None,
        source_id: str | None = None,
    ) -> list[SearchHit]:
        """Rank points by cosine similarity to `vector`."""
        check_dimensions(self._dimensions, vector, backend="memory")
        query_norm = _vector_norm(vector)
        scored: list[tuple[_Point, float]] = []
        for point in self.points.values():
            if (
                (source_id is not None and point.source_id != source_id)
                or not _matches(point.chunk.metadata, filters)
                or not acl_visible(point.chunk.metadata, principals)
            ):
                continue
            if query_norm == 0.0 or point.norm == 0.0:
                score = 0.0
            else:
                score = _dot(vector, point.vector) / (query_norm * point.norm)
            scored.append((point, score))
        scored.sort(key=lambda item: item[1], reverse=True)
        return [
            SearchHit(
                text=point.chunk.text,
                source_uri=point.chunk.source_uri,
                metadata=dict(point.chunk.metadata),
                score=clamp(score),
            )
            for point, score in scored[:top_k]
        ]

    async def keyword_search(
        self,
        text: str,
        *,
        top_k: int = 5,
        filters: Mapping[str, str] | None = None,
        principals: Sequence[str] | None = None,
        source_id: str | None = None,
    ) -> list[SearchHit]:
        """Rank points by BM25 keyword score for `text`."""
        points = [
            point
            for point in self.points.values()
            if (source_id is None or point.source_id == source_id)
            and _matches(point.chunk.metadata, filters)
            and acl_visible(point.chunk.metadata, principals)
        ]
        query_tokens = tokenize(text)
        if not query_tokens:
            return []
        scores = bm25_scores(
            query_tokens, [tokenize(point.chunk.text) for point in points]
        )
        ranked = sorted(
            (
                (point, score)
                for point, score in zip(points, scores, strict=True)
                if score > 0.0
            ),
            key=lambda item: item[1],
            reverse=True,
        )
        return [
            SearchHit(
                text=point.chunk.text,
                source_uri=point.chunk.source_uri,
                metadata=dict(point.chunk.metadata),
                score=score,
            )
            for point, score in ranked[:top_k]
        ]

    async def aclose(self) -> None:
        """Release resources; the in-memory data is retained for inspection."""


__all__ = ["MemoryIndex"]
