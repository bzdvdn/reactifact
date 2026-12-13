"""A local connector that reads bytes, not only text.

The built-in `FilesystemConnector` is deliberately text-only (`.md`/`.txt`).
This connector keeps the same `ListingConnector` contract — SHA-256 listing
fingerprints and per-URI fetch for incremental runs — but returns the raw bytes
of every supported file with the right content type. `AutoExtractor` then
dispatches to the Markdown, CSV, XLSX, PPTX or XML extractor.

Pass it anywhere a connector is accepted:

    pipeline = build_pipeline(LocalCorpusConnector("corpus"))
"""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Sequence
from pathlib import Path

from reactifact.knowledge import DocumentMeta, RawDocument
from reactifact.knowledge.errors import SourceError

SUPPORTED_EXTENSIONS = (
    ".md",
    ".markdown",
    ".txt",
    ".html",
    ".htm",
    ".csv",
    ".json",
    ".xml",
    ".pdf",
    ".docx",
    ".xlsx",
    ".xlsm",
    ".pptx",
)

_CONTENT_TYPES = {
    ".md": "text/markdown",
    ".markdown": "text/markdown",
    ".txt": "text/plain",
    ".html": "text/html",
    ".htm": "text/html",
    ".csv": "text/csv",
    ".json": "application/json",
    ".xml": "application/xml",
    ".pdf": "application/pdf",
    ".docx": (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    ),
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".xlsm": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".pptx": (
        "application/vnd.openxmlformats-officedocument.presentationml.presentation"
    ),
}


def content_type_for(uri: str) -> str:
    """Map a corpus file name to the type `AutoExtractor` expects."""
    return _CONTENT_TYPES.get(Path(uri).suffix.lower(), "application/octet-stream")


class LocalCorpusConnector:
    """A `ListingConnector` over a directory of mixed-format files."""

    def __init__(
        self,
        root: str | Path,
        *,
        source_id: str = "corpus",
        extensions: Sequence[str] = SUPPORTED_EXTENSIONS,
        include_hidden: bool = False,
    ) -> None:
        self.root = Path(root)
        self.source_id = source_id
        self.extensions = tuple(extension.lower() for extension in extensions)
        self.include_hidden = include_hidden

    def _paths(self) -> list[Path]:
        if not self.root.exists():
            raise SourceError(f"corpus root does not exist: {self.root}")
        if not self.root.is_dir():
            raise SourceError(f"corpus root is not a directory: {self.root}")
        paths: list[Path] = []
        for path in sorted(self.root.rglob("*")):
            if not path.is_file() or path.suffix.lower() not in self.extensions:
                continue
            relative = path.relative_to(self.root)
            if not self.include_hidden and any(
                part.startswith(".") for part in relative.parts
            ):
                continue
            paths.append(path)
        return paths

    async def list_documents(self) -> list[DocumentMeta]:
        """Fingerprint every file so incremental runs skip unchanged bytes."""
        return await asyncio.to_thread(self._list)

    def _list(self) -> list[DocumentMeta]:
        documents: list[DocumentMeta] = []
        for path in self._paths():
            uri = path.relative_to(self.root).as_posix()
            documents.append(
                DocumentMeta(
                    uri=uri,
                    step_id=uri,
                    fingerprint=hashlib.sha256(path.read_bytes()).hexdigest(),
                    content_type=content_type_for(uri),
                )
            )
        return documents

    async def fetch(self, *, uris: set[str] | None = None) -> list[RawDocument]:
        """Read the requested files (or the whole corpus) as raw bytes."""
        return await asyncio.to_thread(self._fetch, uris)

    def _fetch(self, uris: set[str] | None) -> list[RawDocument]:
        documents: list[RawDocument] = []
        for path in self._paths():
            uri = path.relative_to(self.root).as_posix()
            if uris is not None and uri not in uris:
                continue
            documents.append(
                RawDocument(
                    step_id=uri,
                    uri=uri,
                    content_type=content_type_for(uri),
                    data=path.read_bytes(),
                    metadata={"sourceUrl": str(path.resolve()), "title": path.stem},
                )
            )
        return documents


__all__ = [
    "LocalCorpusConnector",
    "SUPPORTED_EXTENSIONS",
    "content_type_for",
]
