"""Black-box contract checks for knowledge vector indexes.

Custom `Indexer` adapters can call `assert_index_contract(index)` from their
own tests (or from this repository's parameterized suite) to verify the
behaviour the pipeline relies on: deterministic point ids, metadata/ACL/source
filters, reconciliation, dimension validation, error handling and close.
"""

from __future__ import annotations

import inspect
import uuid
from collections.abc import Awaitable, Callable
from typing import NoReturn, cast

from ..errors import ConfigError
from ..models import Chunk
from .base import BatchIndexer, CountableIndex, Indexer, KeywordIndexer


def _fail(message: str) -> NoReturn:
    raise AssertionError(f"index contract: {message}")


async def assert_index_contract(
    index: Indexer,
    *,
    keyword_search: bool | None = None,
    batch: bool | None = None,
    count: bool | None = None,
    dimensions: bool = True,
    close: bool = True,
    source_prefix: str | None = None,
) -> None:
    """Run the shared black-box contract against one fresh/isolated index.

    Optional capabilities default to runtime protocol detection
    (`KeywordIndexer`, `BatchIndexer`, `CountableIndex`); pass `False` to skip
    a capability or `True` to require it. The check writes uniquely tagged
    chunks and reconciles them away at the end; use a fresh index (or one whose
    dimension matches the contract's 2-d vectors) to avoid colliding with
    existing data.
    """
    use_keyword = (
        isinstance(index, KeywordIndexer) if keyword_search is None else keyword_search
    )
    use_batch = isinstance(index, BatchIndexer) if batch is None else batch
    use_count = isinstance(index, CountableIndex) if count is None else count
    if use_keyword and not callable(getattr(index, "keyword_search", None)):
        _fail(f"{type(index).__name__} does not implement keyword_search()")
    if use_batch and not callable(getattr(index, "upsert_batch", None)):
        _fail(f"{type(index).__name__} does not implement upsert_batch()")
    if use_count and not callable(getattr(index, "count", None)):
        _fail(f"{type(index).__name__} does not implement count()")

    batch_index = cast(BatchIndexer, index)
    keyword_index = cast(KeywordIndexer, index)
    countable = cast(CountableIndex, index)

    async def count_now() -> int:
        if not use_count:
            return 0
        count = await countable.count()
        if not isinstance(count, int):
            _fail(f"{type(index).__name__}.count() must return int, got {count!r}")
        return count

    prefix = source_prefix or f"contract{uuid.uuid4().hex[:8]}"
    source_a = f"{prefix}-a"
    source_b = f"{prefix}-b"
    team = f"team-{prefix}"
    ops_team = f"ops-{prefix}"
    kind = f"kind-{prefix}"
    token = f"alpha{prefix}"

    chunk_a = Chunk(
        text=f"refund {token} policy",
        source_uri=f"{prefix}/a.md",
        metadata={
            "documentId": f"doc-{prefix}-a",
            "team": team,
            "kind": kind,
            "acl": ["eng"],
            "chunk_index": 0,
        },
    )
    chunk_b = Chunk(
        text=f"install beta{prefix} guide",
        source_uri=f"{prefix}/b.md",
        metadata={
            "documentId": f"doc-{prefix}-b",
            "team": ops_team,
            "kind": "guide",
            "chunk_index": 0,
        },
    )
    chunk_c = Chunk(
        text=f"other gamma{prefix} source",
        source_uri=f"{prefix}/c.md",
        metadata={
            "documentId": f"doc-{prefix}-c",
            "team": team,
            "chunk_index": 0,
        },
    )
    va = [1.0, 0.0]
    vb = [0.0, 1.0]
    vc = [0.8, 0.2]
    before = await count_now()

    # Deterministic point id: the same chunk upserted twice replaces itself.
    await index.upsert(chunk_a, va, source_id=source_a, artifact_hash="hash-a")
    await index.upsert(chunk_a, va, source_id=source_a, artifact_hash="hash-a")
    if use_batch:
        await batch_index.upsert_batch([(chunk_b, vb, "hash-b")], source_id=source_a)
        await batch_index.upsert_batch([(chunk_c, vc, "hash-c")], source_id=source_b)
        await batch_index.upsert_batch([], source_id=source_a)
    else:
        await index.upsert(chunk_b, vb, source_id=source_a, artifact_hash="hash-b")
        await index.upsert(chunk_c, vc, source_id=source_b, artifact_hash="hash-c")

    if use_count and await count_now() != before + 3:
        _fail(
            f"{type(index).__name__}.count() = {await count_now()}, "
            f"expected {before + 3} after three unique upserts"
        )

    async def uris_for(
        *,
        source_id: str | None = None,
        principals: list[str] | None = None,
    ) -> set[str]:
        hits = await index.search(
            va,
            top_k=10,
            source_id=source_id,
            principals=principals,
        )
        return {hit.source_uri for hit in hits}

    if await uris_for(source_id=source_a) != {chunk_a.source_uri, chunk_b.source_uri}:
        _fail("source_id filter or deterministic upsert returned unexpected hits")
    if await uris_for(source_id=source_b) != {chunk_c.source_uri}:
        _fail("source_id filter did not isolate the second source")
    filtered = await index.search(
        va, top_k=10, source_id=source_a, filters={"team": team}
    )
    if [hit.source_uri for hit in filtered] != [chunk_a.source_uri]:
        _fail("metadata filters did not narrow to the matching chunk")
    hit = filtered[0]
    if (
        hit.text != chunk_a.text
        or hit.metadata.get("documentId") != chunk_a.metadata["documentId"]
        or hit.metadata.get("team") != team
        or hit.metadata.get("acl") != ["eng"]
    ):
        _fail(f"metadata was not preserved on SearchHit: {hit.metadata!r}")

    eng = await uris_for(source_id=source_a, principals=["eng"])
    if eng != {chunk_a.source_uri, chunk_b.source_uri}:
        _fail("ACL filtering hid a permitted or public chunk")
    sales = await uris_for(source_id=source_a, principals=["sales"])
    if sales != {chunk_b.source_uri}:
        _fail("ACL filtering did not hide a restricted chunk")
    if await index.search(va, top_k=5, filters={"team": f"missing-{prefix}"}):
        _fail("an unmatched metadata filter returned hits")

    if use_keyword:
        keyword_hits = await keyword_index.keyword_search(
            token, top_k=10, source_id=source_a
        )
        if [hit.source_uri for hit in keyword_hits] != [chunk_a.source_uri]:
            _fail("keyword_search did not find the matching chunk")
        if await keyword_index.keyword_search(
            token, top_k=10, source_id=source_a, principals=["sales"]
        ):
            _fail("keyword_search ignored ACL filtering")
        if await keyword_index.keyword_search(
            f"missing{prefix}", top_k=10, source_id=source_a
        ):
            _fail("keyword_search returned hits for a non-matching query")

    if dimensions:
        probe = Chunk(
            text=f"dimension probe {prefix}",
            source_uri=f"{prefix}/dim.md",
            metadata={"chunk_index": 0},
        )
        try:
            await index.upsert(
                probe, [1.0, 0.0, 0.0], source_id=source_a, artifact_hash="bad"
            )
        except ConfigError:
            pass
        else:
            _fail("upsert with a mismatched vector dimension must raise ConfigError")
        try:
            await index.search([])
        except ConfigError:
            pass
        else:
            _fail("search with an empty vector must raise ConfigError")
        try:
            await index.search([1.0, 0.0, 0.0])
        except ConfigError:
            pass
        else:
            _fail("search with a mismatched vector dimension must raise ConfigError")
        expected = before + 3
        after_failed = await count_now()
        if use_count and after_failed != expected:
            _fail(
                f"failed dimension checks mutated the index: {after_failed} != {expected}"
            )

    # Reconcile removes stale/missing documents per source and leaves other
    # sources untouched.
    await index.reconcile(source_a, {chunk_a.source_uri: "hash-a"})
    if await uris_for(source_id=source_a) != {chunk_a.source_uri}:
        _fail("reconcile kept a stale chunk or removed a current one")
    if await uris_for(source_id=source_b) != {chunk_c.source_uri}:
        _fail("reconcile touched another source")
    if use_count and await count_now() != before + 2:
        _fail("count() did not reflect reconcile's deletion")

    await index.reconcile(source_a, {})
    if await uris_for(source_id=source_a):
        _fail("reconcile with an empty current map did not delete the source")
    if use_count and await count_now() != before + 1:
        _fail("count() did not reflect the second reconcile deletion")

    await index.reconcile(source_b, {})
    if await uris_for(source_id=source_b):
        _fail("reconcile did not clear the second source")
    if use_count and await count_now() != before:
        _fail("count() did not return to its pre-contract value")

    if close:
        closer = getattr(index, "aclose", None)
        if not callable(closer):
            _fail(f"{type(index).__name__} does not implement aclose()")
        closed = cast(Callable[[], object], closer)()
        if not inspect.isawaitable(closed):
            _fail(f"{type(index).__name__}.aclose() must be async")
        await cast(Awaitable[object], closed)


__all__ = ["assert_index_contract"]
