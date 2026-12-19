"""Best-effort operation recording for knowledge collaborators.

The knowledge package is useful outside a `Runtime` (sync jobs, scripts), so
instrumentation must not assume an active trace. These wrappers read a
ContextVar set by `RunTracer.begin_turn`; outside a traced turn they simply
delegate to the wrapped object.

`instrument_embedder` accepts either a core `EmbeddingProvider` (texts ->
vectors) or a knowledge `Embedder` (`Chunk` -> vectors, usually
`ProviderEmbedder`/`CachingEmbedder`). `instrument_indexer` wraps
`QdrantIndex`/`SqliteIndex`/`MemoryIndex`; optional methods are delegated only
when the wrapped index actually has them, so runtime protocol checks keep
working.
"""

from __future__ import annotations

import inspect
import time
from contextlib import suppress
from contextvars import ContextVar, Token
from enum import StrEnum
from typing import Any, cast

from .providers import EmbeddingProvider


class OperationKind(StrEnum):
    """Canonical values for `OperationRun.kind`.

    Custom string kinds remain allowed; framework producers use these
    constants so traces and filters do not rely on repeated magic strings.
    """

    EMBEDDING = "embedding"
    INDEX = "index"
    RETRIEVAL = "retrieval"
    SANDBOX = "sandbox"


_ACTIVE_TRACE: ContextVar[Any | None] = ContextVar(
    "reactifact_active_trace", default=None
)


def set_active_trace(tracer: Any) -> Token[Any | None]:
    return _ACTIVE_TRACE.set(tracer)


def reset_active_trace(token: Token[Any | None]) -> None:
    _ACTIVE_TRACE.reset(token)


def current_run_tracer() -> Any | None:
    return _ACTIVE_TRACE.get()


def _embedder_identity(embedder: Any) -> dict[str, Any]:
    """Best-effort signature/model for an embedding operation."""
    identity: dict[str, Any] = {}
    try:
        signature = getattr(embedder, "signature", None)
        if isinstance(signature, str) and signature:
            identity["provider_signature"] = signature
        current = embedder
        for _ in range(3):
            model = getattr(current, "model", None)
            if model:
                identity["model"] = str(model)
                break
            nested = (
                getattr(current, "delegate", None)
                or getattr(current, "provider", None)
                or getattr(current, "_inner", None)
            )
            if nested is None:
                break
            current = nested
            if "provider_signature" not in identity:
                signature = getattr(current, "signature", None)
                if isinstance(signature, str) and signature:
                    identity["provider_signature"] = signature
    except Exception:  # noqa: BLE001 — observability is best-effort
        pass
    return identity


def _record(
    tracer: Any,
    *,
    kind: OperationKind | str,
    name: str,
    started: float,
    ok: bool,
    error: str | None = None,
    attributes: dict[str, Any] | None = None,
) -> None:
    with suppress(Exception):  # observability is best-effort
        tracer.record_operation(
            kind=kind,
            name=name,
            latency_ms=(time.monotonic() - started) * 1000.0,
            ok=ok,
            error=error,
            attributes=attributes or {},
        )


class TracedEmbeddingProvider(EmbeddingProvider):
    """Records core `EmbeddingProvider.embed` calls while a trace is active."""

    _reactifact_traced = True

    def __init__(self, inner: EmbeddingProvider) -> None:
        self._inner = inner

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    async def embed(self, texts: list[str]) -> list[list[float]]:
        tracer = current_run_tracer()
        if tracer is None:
            return await self._inner.embed(texts)
        started = time.monotonic()
        attributes = {
            **_embedder_identity(self._inner),
            "texts": len(texts),
            "chars": sum(len(text) for text in texts),
        }
        try:
            vectors = await self._inner.embed(texts)
        except Exception as exc:
            _record(
                tracer,
                kind=OperationKind.EMBEDDING,
                name=f"{type(self._inner).__name__}.embed",
                started=started,
                ok=False,
                error=f"{type(exc).__name__}: {exc}",
                attributes=attributes,
            )
            raise
        if vectors:
            attributes["dimensions"] = len(vectors[0])
        _record(
            tracer,
            kind=OperationKind.EMBEDDING,
            name=f"{type(self._inner).__name__}.embed",
            started=started,
            ok=True,
            attributes=attributes,
        )
        return vectors

    async def embed_one(self, text: str) -> list[float]:
        return (await self.embed([text]))[0]


class TracedEmbedder:
    """Records knowledge `Embedder.embed/embed_batch` calls in an active trace."""

    _reactifact_traced = True

    def __init__(self, inner: Any) -> None:
        self._inner = inner

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    async def embed(self, chunk: Any) -> list[float]:
        return (await self.embed_batch([chunk]))[0]

    async def embed_batch(self, chunks: Any) -> list[list[float]]:
        tracer = current_run_tracer()
        if tracer is None:
            return cast("list[list[float]]", await self._inner.embed_batch(chunks))
        started = time.monotonic()
        hits_before = getattr(self._inner, "cache_hits", None)
        misses_before = getattr(self._inner, "cache_misses", None)
        attributes = {
            **_embedder_identity(self._inner),
            "texts": len(chunks),
            "chars": sum(len(getattr(chunk, "text", "")) for chunk in chunks),
        }
        try:
            vectors = await self._inner.embed_batch(chunks)
        except Exception as exc:
            _record(
                tracer,
                kind=OperationKind.EMBEDDING,
                name=f"{type(self._inner).__name__}.embed_batch",
                started=started,
                ok=False,
                error=f"{type(exc).__name__}: {exc}",
                attributes=attributes,
            )
            raise
        if vectors:
            attributes["dimensions"] = len(vectors[0])
        hits_after = getattr(self._inner, "cache_hits", None)
        misses_after = getattr(self._inner, "cache_misses", None)
        if isinstance(hits_before, int) and isinstance(hits_after, int):
            attributes["cached"] = hits_after - hits_before
        if isinstance(misses_before, int) and isinstance(misses_after, int):
            attributes["embedded"] = misses_after - misses_before
        _record(
            tracer,
            kind=OperationKind.EMBEDDING,
            name=f"{type(self._inner).__name__}.embed_batch",
            started=started,
            ok=True,
            attributes=attributes,
        )
        return cast("list[list[float]]", vectors)


class TracedIndexer:
    """Records `Indexer` calls; optional methods delegate only when present."""

    _reactifact_traced = True

    def __init__(self, inner: Any) -> None:
        self._inner = inner

    def __getattr__(self, name: str) -> Any:
        value = getattr(self._inner, name)
        if name in {"upsert_batch", "keyword_search", "count"} and callable(value):
            return self._optional(name, value)
        return value

    def _optional(self, name: str, method: Any) -> Any:
        async def call(*args: Any, **kwargs: Any) -> Any:
            tracer = current_run_tracer()
            if tracer is None:
                return await method(*args, **kwargs)
            started = time.monotonic()
            attributes: dict[str, Any] = {"operation": name}
            if name == "upsert_batch":
                attributes["items"] = len(args[0]) if args else 0
            elif name == "keyword_search":
                attributes["chars"] = len(args[0]) if args else 0
                if args and isinstance(args[0], str):
                    attributes["query"] = args[0]
                attributes["top_k"] = kwargs.get(
                    "top_k", args[1] if len(args) > 1 else 5
                )
                if kwargs.get("filters"):
                    attributes["filters"] = dict(kwargs["filters"])
                if kwargs.get("principals") is not None:
                    attributes["principals_count"] = len(kwargs["principals"])
                if kwargs.get("source_id"):
                    attributes["source_id"] = kwargs["source_id"]
            try:
                result = await method(*args, **kwargs)
            except Exception as exc:
                _record(
                    tracer,
                    kind=OperationKind.INDEX,
                    name=f"{type(self._inner).__name__}.{name}",
                    started=started,
                    ok=False,
                    error=f"{type(exc).__name__}: {exc}",
                    attributes=attributes,
                )
                raise
            if name == "keyword_search":
                attributes["hits"] = len(result)
            elif name == "count":
                attributes["count"] = result
            _record(
                tracer,
                kind=OperationKind.INDEX,
                name=f"{type(self._inner).__name__}.{name}",
                started=started,
                ok=True,
                attributes=attributes,
            )
            return result

        return call

    async def _call(self, name: str, method: Any, attributes: dict[str, Any]) -> Any:
        tracer = current_run_tracer()
        if tracer is None:
            return await method()
        started = time.monotonic()
        try:
            result = await method()
        except Exception as exc:
            _record(
                tracer,
                kind=OperationKind.INDEX,
                name=f"{type(self._inner).__name__}.{name}",
                started=started,
                ok=False,
                error=f"{type(exc).__name__}: {exc}",
                attributes=attributes,
            )
            raise
        if name == "search":
            attributes["hits"] = len(result)
        _record(
            tracer,
            kind=OperationKind.INDEX,
            name=f"{type(self._inner).__name__}.{name}",
            started=started,
            ok=True,
            attributes=attributes,
        )
        return result

    async def upsert(
        self, chunk: Any, vector: list[float], *, source_id: str, artifact_hash: str
    ) -> None:
        await self._call(
            "upsert",
            lambda: self._inner.upsert(
                chunk, vector, source_id=source_id, artifact_hash=artifact_hash
            ),
            {"operation": "upsert", "source_id": source_id, "dimensions": len(vector)},
        )

    async def reconcile(self, source_id: str, current: dict[str, str]) -> None:
        await self._call(
            "reconcile",
            lambda: self._inner.reconcile(source_id, current),
            {"operation": "reconcile", "source_id": source_id, "current": len(current)},
        )

    async def search(
        self,
        vector: list[float],
        *,
        top_k: int = 5,
        filters: dict[str, str] | None = None,
        principals: list[str] | None = None,
        source_id: str | None = None,
    ) -> list[Any]:
        call_kwargs: dict[str, Any] = {
            "top_k": top_k,
            "filters": filters,
            "principals": principals,
            "source_id": source_id,
        }
        try:
            accepted = inspect.signature(self._inner.search).parameters
            call_kwargs = {
                key: value for key, value in call_kwargs.items() if key in accepted
            }
        except (TypeError, ValueError):
            pass
        return cast(
            "list[Any]",
            await self._call(
                "search",
                lambda: self._inner.search(vector, **call_kwargs),
                {
                    "operation": "search",
                    "top_k": top_k,
                    "dimensions": len(vector),
                    **({"source_id": source_id} if source_id is not None else {}),
                    **({"filters": dict(filters)} if filters else {}),
                    **(
                        {"principals_count": len(principals)}
                        if principals is not None
                        else {}
                    ),
                },
            ),
        )


def instrument_embedder(embedder: Any) -> Any:
    """Wrap a provider or knowledge embedder; idempotent and trace-aware."""
    if embedder is None or getattr(embedder, "_reactifact_traced", False):
        return embedder
    if callable(getattr(embedder, "embed_batch", None)):
        return TracedEmbedder(embedder)
    if callable(getattr(embedder, "embed", None)):
        return TracedEmbeddingProvider(embedder)
    return embedder


def instrument_indexer(index: Any) -> Any:
    """Wrap an indexer; idempotent and trace-aware."""
    if index is None or getattr(index, "_reactifact_traced", False):
        return index
    return TracedIndexer(index)


__all__ = [
    "OperationKind",
    "TracedEmbedder",
    "TracedEmbeddingProvider",
    "TracedIndexer",
    "current_run_tracer",
    "instrument_embedder",
    "instrument_indexer",
    "reset_active_trace",
    "set_active_trace",
]
