"""Small, replaceable services behind the support pipeline.

`OrderRepository` is the order system boundary; `PolicyBook` is the knowledge
boundary. Both are injected by type, so tests can swap them without patching the
steps, and neither step imports the other.
"""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path

from reactifact.audit import data_hash
from reactifact.knowledge import (
    FilesystemConnector,
    HashEmbedder,
    KnowledgePipeline,
    MemoryIndex,
    SectionsChunker,
)

from examples.support.models import Order, Policy

ORDER_ID_RE = re.compile(r"\bORD-\d+\b", re.IGNORECASE)

DEFAULT_DATA = Path(__file__).resolve().parent / "data"


class OrderRepository:
    """Read-only order store loaded from JSON (the CRM boundary, in miniature)."""

    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path) if path else DEFAULT_DATA / "orders.json"
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        self._orders = {row["order_id"].upper(): row for row in raw}

    def get(self, order_id: str) -> Order | None:
        row = self._orders.get(order_id.upper())
        return Order(**row) if row is not None else None

    @staticmethod
    def order_id_in(text: str) -> str:
        match = ORDER_ID_RE.search(text)
        return match.group(0).upper() if match else ""


class PolicyBook:
    """Refund policy retrieval over the local Markdown corpus.

    The knowledge pipeline is built lazily: the first lookup ingests the docs
    into an in-memory index. Queries run inside the agent turn, so embedding,
    index search and retrieval appear as nested operations in the trace.
    """

    def __init__(self, data_dir: str | Path | None = None) -> None:
        self.data_dir = Path(data_dir) if data_dir else DEFAULT_DATA
        rules = json.loads((self.data_dir / "policy.json").read_text(encoding="utf-8"))
        self.window_days = int(rules["window_days"])
        self.auto_refund_limit = float(rules["auto_refund_limit"])
        self.currency = str(rules.get("currency", "USD"))
        self.approval_ttl_seconds = int(rules.get("approval_ttl_seconds", 3600))
        # Refund-semantics version (rules only; TTL is operational config).
        self.policy_version = data_hash(
            {
                "window_days": self.window_days,
                "auto_refund_limit": self.auto_refund_limit,
                "currency": self.currency,
            }
        )[:16]
        self._pipeline = KnowledgePipeline(
            FilesystemConnector(self.data_dir, source_id="policy"),
            chunker=SectionsChunker(max_tokens=220, overlap=40),
            embedder=HashEmbedder(dimensions=256),
            index=MemoryIndex(),
        )
        self._ready = False
        self._lock = asyncio.Lock()

    async def _ensure_ready(self) -> None:
        if self._ready:
            return
        async with self._lock:
            if self._ready:
                return
            await self._pipeline.run()
            self._ready = True

    async def lookup(self, text: str, *, order_id: str, query_id: str) -> Policy:
        await self._ensure_ready()
        hits = await self._pipeline.query(text, top_k=3, hybrid=True)
        citations: list[str] = []
        for hit in hits:
            if hit.source_uri not in citations:
                citations.append(hit.source_uri)
        body = "\n\n".join(hit.text.strip() for hit in hits if hit.text.strip())
        if not body:
            body = (self.data_dir / "policy.md").read_text(encoding="utf-8")
        return Policy(
            order_id=order_id,
            query_id=query_id,
            text=body,
            citations=citations,
            window_days=self.window_days,
            auto_refund_limit=self.auto_refund_limit,
            currency=self.currency,
            policy_version=self.policy_version,
            approval_ttl_seconds=self.approval_ttl_seconds,
        )


__all__ = ["DEFAULT_DATA", "OrderRepository", "PolicyBook", "ORDER_ID_RE"]
