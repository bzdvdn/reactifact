"""In-memory connector for tests, profiles and small static corpora."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from pathlib import Path

from ..models import DocumentMeta, RawDocument
from ._util import content_type_for


class InMemoryConnector:
    """A `ListingConnector` over a ``{uri: text | bytes}`` mapping.

    Useful for a product profile, a policy document, a test fixture or a
    query-only demo where a real filesystem/bucket would be overkill. Values
    may be strings (encoded as UTF-8) or raw bytes; the content type comes from
    the URI suffix.
    """

    def __init__(
        self,
        documents: Mapping[str, str | bytes],
        *,
        source_id: str = "memory",
        content_types: Mapping[str, str] | None = None,
    ) -> None:
        self.source_id = source_id
        self._documents = dict(documents)
        self._content_types = dict(content_types or {})

    def _data(self, uri: str) -> bytes:
        value = self._documents[uri]
        return value.encode("utf-8") if isinstance(value, str) else value

    def _content_type(self, uri: str) -> str:
        return self._content_types.get(uri) or content_type_for(uri)

    async def list_documents(self) -> list[DocumentMeta]:
        """Fingerprint the in-memory bodies so incremental runs skip them."""
        return [
            DocumentMeta(
                uri=uri,
                step_id=uri,
                fingerprint=hashlib.sha256(self._data(uri)).hexdigest(),
                content_type=self._content_type(uri),
            )
            for uri in sorted(self._documents)
        ]

    async def fetch(self, *, uris: set[str] | None = None) -> list[RawDocument]:
        """Return the requested documents (or the whole mapping)."""
        selected = sorted(self._documents) if uris is None else sorted(uris)
        return [
            RawDocument(
                step_id=uri,
                uri=uri,
                content_type=self._content_type(uri),
                data=self._data(uri),
                metadata={"sourceUrl": uri, "title": Path(uri).stem},
            )
            for uri in selected
            if uri in self._documents
        ]


__all__ = ["InMemoryConnector"]
