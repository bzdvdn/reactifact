"""Extractor protocol and helpers shared by format modules."""

from __future__ import annotations

from pathlib import Path
from typing import Protocol

from ..models import Document, RawDocument
from ..offload import OffloadPolicy, run_with


class Extractor(Protocol):
    """Turns a raw document into a canonical document."""

    async def extract(self, document: RawDocument) -> Document:
        """Extract heading-anchored sections from `document`."""
        ...


class OffloadedExtractor:
    """Base for format extractors whose parsing is synchronous.

    Subclasses implement `extract_sync`; the public async `extract` runs it
    according to `OffloadPolicy.parsers` (thread by default), so a parse never
    blocks the caller's event loop. Callers that already isolated the work
    (CLI, Celery prefork) can pass `OffloadPolicy(parsers=OffloadMode.INLINE)`.
    """

    def __init__(self, policy: OffloadPolicy | None = None) -> None:
        self.offload = policy or OffloadPolicy()

    def extract_sync(self, document: RawDocument) -> Document:
        """Parse a document; implemented by each format."""
        raise NotImplementedError

    async def extract(self, document: RawDocument) -> Document:
        """Parse off-loop according to the configured policy."""
        return await run_with(
            self.offload.parsers,
            self.extract_sync,
            document,
            timeout=self.offload.timeout,
            max_workers=self.offload.max_workers,
        )


def document_title(document: RawDocument) -> str:
    """The best title available before format-specific parsing."""
    return str(
        document.metadata.get("title")
        or Path(document.uri).stem
        or document.uri
        or "untitled"
    )


__all__ = ["Extractor", "OffloadedExtractor", "document_title"]
