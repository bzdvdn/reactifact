"""Code-first knowledge pipeline: connector -> extract -> chunk -> embed -> index.

There is deliberately no YAML loader, CLI, plugin registry or type-string
factory. A pipeline is an ordinary object built from collaborators:

    pipeline = KnowledgePipeline(
        connector,
        chunker=SectionsChunker(max_tokens=400, overlap=60),
        embedder=ProviderEmbedder(resources.embedder),
        index=QdrantIndex(url, "knowledge"),
    )
    report = await pipeline.run(incremental=True, state_path="state.json")
    hits = await query(pipeline, "how do I install it?", top_k=5, hybrid=True)

The execution model is fixed and linear — this is ingestion, not agent
orchestration. `reactifact.knowledge.bridge` exposes the optional adapters
into `reactifact.Source` / `reactifact.Step`.
"""

from __future__ import annotations

import asyncio
from typing import cast

from ...capture import (
    CaptureStatus,
    ExtractorIdentity,
    ResolvedSource,
    SourceCapture,
    build_capture,
    package_version,
)
from ...hashing import content_hash as canonical_hash
from ..connectors import ListingConnector, has_listing
from ..docstore import DocEntry
from ..errors import PipelineError, SourceError
from ..indexes import (
    BatchIndexer,
)
from ..models import (
    Chunk,
    DocumentMeta,
    RawDocument,
    content_hash,
)
from ..offload import run_with
from .reports import IngestFailure
from .state import _check_cancel, _progress, _RunState, _signature


async def _fetch(state: _RunState) -> None:
    connector = state.connector
    try:
        if state.docstore is not None and state.signature and has_listing(connector):
            state.use_listing = True
            listing = cast(ListingConnector, connector)
            metas = await listing.list_documents()
            state.uri_by_meta = {meta.uri: meta for meta in metas}
            wanted: set[str] = set()
            for meta in metas:
                state.documents += 1
                stored = state.docstore.entry(
                    state.source_id, state.signature, meta.uri
                )
                if (
                    stored is not None
                    and stored.listing is not None
                    and meta.fingerprint
                    and stored.listing == meta.fingerprint
                ):
                    state.skipped += 1
                    state.current[meta.uri] = stored.content
                    state.entries[meta.uri] = stored
                else:
                    state.changed += 1
                    wanted.add(meta.uri)
            state.wanted = wanted
            if wanted and state.batch_size is None:
                state.artifacts = await listing.fetch(uris=wanted)
            else:
                state.artifacts = []
        else:
            state.artifacts = await connector.fetch()
    except SourceError:
        raise
    except Exception as exc:
        raise PipelineError(f"connector '{state.source_id}' failed: {exc}") from exc

    if state.acl:
        state.artifacts = [
            artifact
            if "acl" in artifact.metadata
            else artifact.model_copy(
                update={"metadata": {**artifact.metadata, "acl": state.acl}}
            )
            for artifact in state.artifacts
        ]


def _capture_identity(state: _RunState) -> ExtractorIdentity:
    return ExtractorIdentity(
        id=type(state.extractor).__name__,
        version=package_version(),
        config_sha256=canonical_hash({"extractor": _signature(state.extractor)}),
    )


def _document_capture(
    state: _RunState,
    artifact: RawDocument,
    listed: DocumentMeta | None,
    *,
    status: CaptureStatus = CaptureStatus.OK,
    error: str = "",
) -> SourceCapture:
    revision = listed.fingerprint if listed is not None else ""
    if not revision:
        for key in ("source_revision", "etag", "version"):
            value = artifact.metadata.get(key)
            if isinstance(value, str) and value:
                revision = value
                break
    resolution = ResolvedSource(
        content=artifact.data,
        raw=artifact.data,
        content_type=artifact.content_type,
        source_revision=revision,
        complete=status is CaptureStatus.OK,
    )
    return build_capture(
        source_id=state.source_id,
        locator=artifact.uri,
        resolution=resolution if status is CaptureStatus.OK else None,
        extractor=_capture_identity(state),
        status=status,
        error=error,
        retrieval={
            "source_id": state.source_id,
            "uri": artifact.uri,
            "step_id": artifact.step_id,
        },
    )


async def _run_batch(state: _RunState) -> None:
    """Extract, embed and upsert the current `state.artifacts` batch."""
    _check_cancel(state)
    state.pending.clear()
    state.vectors.clear()
    await _extract(state)
    _progress(state, "extract")
    await _embed(state)
    _progress(state, "embed")
    await _upsert(state)
    _progress(state, "index")
    state.pending.clear()
    state.vectors.clear()


async def _process_batches(state: _RunState) -> None:
    """Process the run in bounded batches (listing fetch or artifact slices)."""
    assert state.batch_size is not None
    if state.use_listing:
        listing = cast(ListingConnector, state.connector)
        uris = sorted(state.wanted)
        for start in range(0, len(uris), state.batch_size):
            _check_cancel(state)
            state.artifacts = await listing.fetch(
                uris=set(uris[start : start + state.batch_size])
            )
            await _run_batch(state)
        return
    artifacts = state.artifacts
    for start in range(0, len(artifacts), state.batch_size):
        _check_cancel(state)
        state.artifacts = artifacts[start : start + state.batch_size]
        await _run_batch(state)


async def _extract(state: _RunState) -> None:
    jobs: list[tuple[RawDocument, str, DocumentMeta | None]] = []
    for artifact in state.artifacts:
        artifact_hash = content_hash(artifact)
        if not state.use_listing:
            state.documents += 1
            stored = (
                state.docstore.entry(state.source_id, state.signature, artifact.uri)
                if state.docstore is not None
                else None
            )
            if stored is not None and stored.content == artifact_hash:
                state.skipped += 1
                state.current[artifact.uri] = artifact_hash
                state.entries[artifact.uri] = DocEntry(
                    content=artifact_hash, listing=stored.listing
                )
                continue
            state.changed += 1
        listed = state.uri_by_meta.get(artifact.uri)
        jobs.append((artifact, artifact_hash, listed))

    semaphore = asyncio.Semaphore(max(1, state.document_concurrency))

    async def _one(
        job: tuple[RawDocument, str, DocumentMeta | None],
    ) -> tuple[
        tuple[RawDocument, str, DocumentMeta | None],
        list[Chunk] | None,
        Exception | None,
    ]:
        artifact, _, _ = job
        async with semaphore:
            try:
                _check_cancel(state)
                document = await state.extractor.extract(artifact)
                if state.capture:
                    capture = _document_capture(state, artifact, listed)
                    if state.capture_store is not None:
                        await state.capture_store.put(artifact.data)
                        capture = capture.model_copy(update={"raw_archived": True})
                    document = document.model_copy(
                        update={
                            "metadata": {
                                **document.metadata,
                                "capture": capture.model_dump(mode="json"),
                            }
                        }
                    )
                chunks = await state.chunker.chunk(document)
                if state.archive is not None:
                    await state.archive.put(state.source_id, document)
            except Exception as exc:  # noqa: BLE001 — per-document isolation
                return job, None, exc
        return job, chunks, None

    def _accept(
        job: tuple[RawDocument, str, DocumentMeta | None],
        chunks: list[Chunk] | None,
        error: Exception | None,
    ) -> None:
        artifact, artifact_hash, listed = job
        if error is not None:
            if state.on_error == "fail_fast":
                raise PipelineError(
                    f"failed on artifact {artifact.uri}: {error}"
                ) from error
            state.failed += 1
            failed_capture = (
                _document_capture(
                    state,
                    artifact,
                    listed,
                    status=CaptureStatus.FAILED,
                    error=f"{type(error).__name__}: {error}",
                ).model_dump(mode="json")
                if state.capture
                else None
            )
            state.failures.append(
                IngestFailure(
                    uri=artifact.uri,
                    stage="extract",
                    error=str(error),
                    capture=failed_capture,
                )
            )
            # Keep the previous version's points/state: a transient extract
            # failure must not look like a deleted document, and the next
            # incremental run must retry it.
            previous = (
                state.docstore.entry(state.source_id, state.signature, artifact.uri)
                if state.docstore is not None
                else None
            )
            if previous is not None:
                state.current[artifact.uri] = previous.content
                state.entries[artifact.uri] = previous
            else:
                state.current.pop(artifact.uri, None)
            _progress(state, "failed", artifact.uri)
            return

        state.current[artifact.uri] = artifact_hash
        state.entries[artifact.uri] = DocEntry(
            content=artifact_hash,
            listing=listed.fingerprint if listed is not None else None,
        )
        for chunk in chunks or ():
            state.indexed += 1
            if state.index is not None:
                enriched = chunk.model_copy(
                    update={
                        "metadata": {
                            **artifact.metadata,
                            **chunk.metadata,
                        }
                    }
                )
                state.pending.append((enriched, artifact_hash))
        _progress(state, "document", artifact.uri)

    tasks = {asyncio.create_task(_one(job)): job for job in jobs}
    try:
        for completed in asyncio.as_completed(tasks):
            job, chunks, error = await completed
            _accept(job, chunks, error)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def _embed(state: _RunState) -> None:
    if state.index is None or not state.pending:
        return
    chunks = [chunk for chunk, _ in state.pending]
    try:
        state.vectors = await state.embedder.embed_batch(chunks)
    except (SourceError, ValueError) as exc:
        raise PipelineError(f"embedding failed: {exc}") from exc


async def _upsert(state: _RunState) -> None:
    if state.index is None or not state.pending:
        return
    items = [
        (chunk, vector, artifact_hash)
        for (chunk, artifact_hash), vector in zip(
            state.pending, state.vectors, strict=True
        )
    ]
    if isinstance(getattr(state.index, "_inner", state.index), BatchIndexer):
        await cast("BatchIndexer", state.index).upsert_batch(
            items, source_id=state.source_id
        )
        return
    for chunk, vector, artifact_hash in items:
        await state.index.upsert(
            chunk,
            vector,
            source_id=state.source_id,
            artifact_hash=artifact_hash,
        )


async def _reconcile(state: _RunState) -> None:
    if state.failed and state.docstore is None:
        # Without a DocStore there is no previous hash to keep failed
        # documents in `current`, so deletion would look like a corpus change
        # caused by a transient failure. Upserts already ran; skip deletions.
        return
    if state.index is not None:
        await state.index.reconcile(state.source_id, state.current)
    if state.archive is not None:
        await state.archive.reconcile(state.source_id, set(state.current))


async def _commit(state: _RunState) -> None:
    if state.docstore is None:
        return
    docstore = state.docstore

    def _write() -> int:
        deleted = docstore.commit(state.source_id, state.signature, state.entries)
        docstore.save()
        return deleted

    state.deleted = await run_with(
        state.offload.io, _write, timeout=state.offload.timeout
    )
