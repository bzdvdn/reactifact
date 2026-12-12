"""Google Cloud Storage connector (optional ``knowledge-gcs`` extra)."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from ..._extras import require_extra
from ..errors import SourceError
from ..models import DocumentMeta, RawDocument
from ._util import content_type_for, matches


class GcsConnector:
    """Fetches objects from one GCS bucket, using generation/ETag fingerprints."""

    def __init__(
        self,
        bucket: str,
        *,
        prefix: str = "",
        source_id: str = "gcs",
        extensions: Sequence[str] | None = None,
        client: Any | None = None,
        project: str | None = None,
    ) -> None:
        self.bucket = bucket
        self.prefix = prefix
        self.source_id = source_id
        self.extensions = (
            tuple(extension.lower() for extension in extensions)
            if extensions is not None
            else None
        )
        if client is None:
            storage = require_extra(
                "GcsConnector", "google.cloud.storage", "knowledge-gcs"
            )
            client = storage.Client(project=project)
        self._client: Any = client

    async def aclose(self) -> None:
        """Close the storage client when it exposes a `close` hook."""
        closer = getattr(self._client, "close", None)
        if callable(closer):
            await asyncio.to_thread(closer)

    async def list_documents(self) -> list[DocumentMeta]:
        """List objects with their generation or ETag fingerprint."""
        return await asyncio.to_thread(self._list)

    async def fetch(self, *, uris: set[str] | None = None) -> list[RawDocument]:
        """Download the requested keys (or every listed object)."""
        if uris is None:
            keys = [meta.uri for meta in await self.list_documents()]
        else:
            keys = sorted(uris)
        return [await asyncio.to_thread(self._get, key) for key in keys]

    def _list(self) -> list[DocumentMeta]:
        try:
            blobs = self._client.list_blobs(self.bucket, prefix=self.prefix)
            documents: list[DocumentMeta] = []
            for blob in blobs:
                if not matches(blob.name, self.extensions):
                    continue
                fingerprint = str(
                    getattr(blob, "generation", None) or getattr(blob, "etag", "") or ""
                )
                documents.append(
                    DocumentMeta(
                        uri=blob.name,
                        step_id=blob.name,
                        fingerprint=fingerprint,
                        content_type=blob.content_type or content_type_for(blob.name),
                    )
                )
            return documents
        except Exception as exc:  # noqa: BLE001 — provider errors are domain errors
            raise SourceError(f"GCS listing failed for {self.bucket!r}: {exc}") from exc

    def _get(self, key: str) -> RawDocument:
        try:
            blob = self._client.bucket(self.bucket).blob(key)
            body = blob.download_as_bytes()
        except Exception as exc:  # noqa: BLE001 — provider errors are domain errors
            raise SourceError(
                f"GCS download failed for {self.bucket!r}/{key!r}: {exc}"
            ) from exc
        return RawDocument(
            step_id=key,
            uri=key,
            content_type=str(blob.content_type or content_type_for(key)),
            data=body,
            metadata={
                "sourceUrl": f"gs://{self.bucket}/{key}",
                "title": Path(key).stem,
            },
        )


__all__ = ["GcsConnector"]
