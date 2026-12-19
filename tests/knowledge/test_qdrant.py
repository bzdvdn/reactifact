"""QdrantIndex contract against an in-process Qdrant REST mock."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx
import pytest
from reactifact.knowledge import Chunk, ConfigError, QdrantIndex, SourceError


class FakeQdrant:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        self.payloads: list[dict[str, Any]] = []
        self.points: dict[str, dict[str, Any]] = {}
        self.collection: dict[str, Any] | None = None
        self.upsert_points: list[dict[str, Any]] = []
        self.upsert_calls = 0
        self.create_payload: dict[str, Any] | None = None
        self.deleted_ids: list[str] = []
        self.hits: list[dict[str, Any]] = []
        self.scroll_pages: list[dict[str, Any]] = []
        self.scroll_index = 0
        self.index_status = 200
        self.scroll_status = 200

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        method = request.method
        body: dict[str, Any] = {}
        if request.content:
            body = json.loads(request.content)
        self.calls.append((method, path))
        self.payloads.append(body)

        if method == "GET" and path == "/collections/kb":
            if self.collection is None:
                return httpx.Response(404, json={"status": {"error": "not found"}})
            return httpx.Response(200, json={"result": self.collection})
        if method == "PUT" and path == "/collections/kb":
            self.create_payload = body
            self.collection = {
                "config": {"params": {"vectors": {"size": body["vectors"]["size"]}}},
                "points_count": 0,
            }
            return httpx.Response(200, json={"result": True})
        if method == "PUT" and path == "/collections/kb/points":
            self.upsert_calls += 1
            points = body.get("points", [])
            self.upsert_points.extend(points)
            for point in points:
                self.points[str(point["id"])] = point
                self.collection = dict(self.collection or {})
                self.collection["points_count"] = len(self.points)
            return httpx.Response(200, json={"result": True})
        if method == "POST" and path == "/collections/kb/points/search":
            return httpx.Response(200, json={"result": self.hits})
        if method == "PUT" and path == "/collections/kb/index":
            return httpx.Response(self.index_status, json={"result": True})
        if method == "POST" and path == "/collections/kb/points/scroll":
            if self.scroll_status != 200:
                return httpx.Response(self.scroll_status, json={"error": "failed"})
            if self.scroll_pages:
                page = self.scroll_pages[
                    min(self.scroll_index, len(self.scroll_pages) - 1)
                ]
                self.scroll_index += 1
                return httpx.Response(200, json={"result": page})
            return httpx.Response(200, json={"result": {"points": []}})
        if method == "POST" and path == "/collections/kb/points/delete":
            self.deleted_ids.extend(body.get("points", []))
            return httpx.Response(200, json={"result": True})
        return httpx.Response(404, json={"error": "unexpected path"})


def _index(fake: FakeQdrant, **kwargs: Any) -> QdrantIndex:
    return QdrantIndex(
        "http://qdrant.test",
        "kb",
        retries=0,
        transport=fake.transport(),
        **kwargs,
    )


def test_qdrant_upsert_search_count_and_metadata() -> None:
    fake = FakeQdrant()
    index = _index(fake)

    chunk = Chunk(
        text="refund policy",
        source_uri="docs/refunds.md",
        metadata={"documentId": "refunds", "acl": ["alice"], "tag": "finance"},
    )
    asyncio.run(
        index.upsert(
            chunk,
            [1.0, 0.0],
            source_id="docs",
            artifact_hash="hash-1",
        )
    )
    assert fake.create_payload == {"vectors": {"size": 2, "distance": "Cosine"}}
    assert len(fake.upsert_points) == 1
    point = fake.upsert_points[0]
    assert point["vector"] == [1.0, 0.0]
    payload = point["payload"]
    assert payload["__text"] == "refund policy"
    assert payload["__uri"] == "docs/refunds.md"
    assert payload["__source"] == "docs"
    assert payload["__hash"] == "hash-1"
    assert payload["__document_id"] == "refunds"
    assert payload["__schema"] == 1
    assert payload["acl"] == ["alice"]
    assert payload["__acl"] == ["alice"]
    assert payload["tag"] == "finance"

    # Existing collection with a matching dimension reuses it.
    fake.hits = [
        {
            "score": 0.75,
            "payload": {
                "__text": "refund policy",
                "__uri": "docs/refunds.md",
                "__source": "docs",
                "tag": "finance",
            },
        }
    ]
    hits = asyncio.run(
        index.search(
            [1.0, 0.0],
            top_k=3,
            filters={"tag": "finance"},
            principals=["alice"],
            source_id="docs",
        )
    )
    assert len(hits) == 1
    assert hits[0].text == "refund policy"
    assert hits[0].source_uri == "docs/refunds.md"
    assert hits[0].metadata == {"tag": "finance"}
    assert hits[0].score == 0.75
    search_body = fake.payloads[-1]
    assert search_body["limit"] == 3
    must = search_body["filter"]["must"]
    assert {"key": "tag", "match": {"value": "finance"}} in must
    assert {"key": "__source", "match": {"value": "docs"}} in must
    assert any("should" in clause for clause in must)

    assert asyncio.run(index.count()) == 1

    # Upsert batches spread across batches and support empty input.
    before = len(fake.calls)
    asyncio.run(index.upsert_batch([], source_id="docs"))
    assert len(fake.calls) == before
    items = [
        (Chunk(text=str(i), source_uri=f"{i}.md"), [float(i), 1.0], f"h{i}")
        for i in range(105)
    ]
    before_batches = fake.upsert_calls
    asyncio.run(index.upsert_batch(items, source_id="docs"))
    assert fake.upsert_calls - before_batches == 2
    assert len(fake.points) >= 105


def test_qdrant_validates_metadata_dimensions_and_errors() -> None:
    fake = FakeQdrant()
    with pytest.raises(ValueError, match="dimensions"):
        _index(fake, dimensions=0)
    index = _index(fake, dimensions=2)
    with pytest.raises(ValueError, match="reserved"):
        asyncio.run(
            index.upsert(
                Chunk(text="x", source_uri="x", metadata={"__bad": 1}),
                [1.0, 0.0],
                source_id="s",
                artifact_hash="h",
            )
        )
    with pytest.raises(ConfigError, match="2-dimensional"):
        asyncio.run(
            index.search(
                [1.0, 0.0, 0.0],
                top_k=1,
            )
        )

    # A mismatched existing collection is reported before writing.
    fake.collection = {
        "config": {"params": {"vectors": {"size": 4}}},
        "points_count": 0,
    }
    with pytest.raises(ConfigError, match="4-dimensional"):
        asyncio.run(
            _index(fake, dimensions=2).upsert(
                Chunk(text="x", source_uri="x"),
                [1.0, 0.0],
                source_id="s",
                artifact_hash="h",
            )
        )

    # Non-404 client errors propagate from both collection metadata endpoints.
    bad = httpx.MockTransport(lambda request: httpx.Response(400, json={}))
    bad_index = QdrantIndex("http://qdrant.test", "kb", retries=0, transport=bad)
    with pytest.raises(SourceError, match="HTTP 400"):
        asyncio.run(bad_index.count())
    with pytest.raises(SourceError, match="HTTP 400"):
        asyncio.run(bad_index.search([1.0, 0.0]))


def test_qdrant_search_reads_dimensions_from_collection_info() -> None:
    fake = FakeQdrant()
    fake.collection = {
        "config": {"params": {"vectors": {"size": 3}}},
        "points_count": 0,
    }
    fake.hits = []
    index = _index(fake)
    assert asyncio.run(index.search([1.0, 0.0, 0.0], top_k=2)) == []
    # Dimensions were learned from the collection and are reused without
    # another metadata GET.
    calls_before = len(fake.calls)
    asyncio.run(index.search([1.0, 0.0, 0.0], top_k=2))
    new_calls = fake.calls[calls_before:]
    assert all(path == "/collections/kb/points/search" for _, path in new_calls)


def test_qdrant_keyword_search_reconcile_and_missing_collection() -> None:
    fake = FakeQdrant()
    index = _index(fake, dimensions=2)

    # Tokenless input short-circuits without network.
    calls_before = len(fake.calls)
    assert asyncio.run(index.keyword_search("  ")) == []
    assert len(fake.calls) == calls_before

    fake.scroll_pages = [
        {
            "points": [
                {
                    "id": "a",
                    "payload": {
                        "__text": "refund policy",
                        "__uri": "a.md",
                        "__hash": "old",
                        "tag": "finance",
                    },
                },
                {
                    "id": "b",
                    "payload": {
                        "__text": "refund policy",
                        "__uri": "b.md",
                        "__source": "docs",
                    },
                },
            ],
            "next_page_offset": "next",
        },
        {
            "points": [
                {
                    "id": "c",
                    "payload": {"__text": "nothing", "__uri": "c.md", "__hash": "h2"},
                }
            ]
        },
    ]
    hits = asyncio.run(index.keyword_search("refund", top_k=1, principals=["alice"]))
    assert len(hits) == 1
    assert hits[0].text == "refund policy"

    # Keyword search returns [] if the text index or scroll endpoint is 404.
    fake.index_status = 404
    fake.scroll_status = 404
    assert asyncio.run(index.keyword_search("refund")) == []

    # Reconcile pages through points, deletes stale/missing ones, keeps fresh.
    fake.calls.clear()
    fake.payloads.clear()
    fake.scroll_index = 0
    fake.scroll_status = 200
    fake.scroll_pages = [
        {
            "points": [
                {
                    "id": "a",
                    "payload": {"__uri": "a.md", "__hash": "old"},
                },
                {
                    "id": "b",
                    "payload": {"__uri": "missing.md", "__hash": "h"},
                },
            ],
            "next_page_offset": "page-2",
        },
        {
            "points": [
                {
                    "id": "c",
                    "payload": {"__uri": "c.md", "__hash": "h2"},
                }
            ]
        },
    ]
    asyncio.run(index.reconcile("docs", {"a.md": "new", "c.md": "h2"}))
    assert fake.deleted_ids == ["a", "b"]
    assert any(path == "/collections/kb/points/delete" for _, path in fake.calls)

    # Nothing stale means no delete call; 404 during collection info is empty.
    fake.deleted_ids = []
    fake.scroll_pages = [
        {"points": [{"id": "c", "payload": {"__uri": "c.md", "__hash": "h2"}}]}
    ]
    fake.scroll_index = 0
    asyncio.run(index.reconcile("docs", {"c.md": "h2"}))
    assert fake.deleted_ids == []

    # Missing collection (404) on upsert creates it. Non-dict collection info
    # is treated as empty metadata without failing.
    fresh = FakeQdrant()
    fresh.hits = []
    fresh_index = _index(fresh)
    asyncio.run(
        fresh_index.upsert(
            Chunk(text="x", source_uri="x"),
            [1.0, 0.0],
            source_id="s",
            artifact_hash="h",
        )
    )
    assert fresh.create_payload is not None
    fresh.collection = {"result": []}  # non-config shape -> no size known
    fresh.scroll_pages = []
    asyncio.run(fresh_index.reconcile("s", {}))
    asyncio.run(fresh_index.aclose())


def test_qdrant_collection_shapes_and_keyword_error_paths() -> None:
    # Malformed collection metadata shapes fall back to "unknown dimensions".
    shapes: tuple[dict[str, Any], ...] = (
        {"config": []},
        {"config": {"params": []}},
        {"config": {"params": {"vectors": []}}},
        {"config": {"params": {"vectors": {"size": "big"}}}},
    )
    for shape in shapes:
        fake = FakeQdrant()
        fake.collection = dict(shape)
        fake.hits = []
        index = _index(fake)
        assert asyncio.run(index.search([1.0, 0.0], top_k=1)) == []

    fake = FakeQdrant()
    index = _index(fake, dimensions=2)
    asyncio.run(index.keyword_search("refund", source_id="docs"))
    assert any(
        clause.get("key") == "__source"
        for clause in fake.payloads[-1]["filter"].get("must", [])
    )

    # Empty result pages return [].
    assert asyncio.run(index.keyword_search("unmatched")) == []

    # Non-404 errors from keyword search/text-index creation propagate.
    fake.scroll_status = 400
    with pytest.raises(SourceError, match="HTTP 400"):
        asyncio.run(index.keyword_search("refund"))

    fake.scroll_status = 200
    fake.index_status = 400
    with pytest.raises(SourceError, match="HTTP 400"):
        asyncio.run(index.keyword_search("refund"))
