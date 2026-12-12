"""Azure Blob Storage connector (optional ``knowledge-azure`` extra)."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from ..._extras import require_extra
from ..errors import SourceError
from ..models import DocumentMeta, RawDocument
from ._util import content_type_for, matches


class AzureBlobConnector:
    """Fetches blobs from one container, using ETag fingerprints."""

    def __init__(
        self,
        container: str,
        *,
        prefix: str = "",
        source_id: str = "azure",
        extensions: Sequence[str] | None = None,
        connection_string: str | None = None,
        account_url: str | None = None,
        credential: Any | None = None,
        client: Any | None = None,
    ) -> None:
        self.container = container
        self.prefix = prefix
        self.source_id = source_id
        self.extensions = (
            tuple(extension.lower() for extension in extensions)
            if extensions is not None
            else None
        )
        if client is None:
            blob = require_extra(
                "AzureBlobConnector", "azure.storage.blob", "knowledge-azure"
            )
            if connection_string:
                client = blob.BlobServiceClient.from_connection_string(
                    connection_string
                )
            elif account_url:
                client = blob.BlobServiceClient(account_url, credential=credential)
            else:
                raise ValueError(
                    "AzureBlobConnector needs connection_string=, account_url= "
                    "or client="
                )
        self._client: Any = client
        self._container: Any = client.get_container_client(container)

    async def aclose(self) -> None:
        """Close the blob service client when it exposes a `close` hook."""
        closer = getattr(self._client, "close", None)
        if callable(closer):
            await asyncio.to_thread(closer)

    async def list_documents(self) -> list[DocumentMeta]:
        """List blobs with their ETag fingerprints."""
        return await asyncio.to_thread(self._list)

    async def fetch(self, *, uris: set[str] | None = None) -> list[RawDocument]:
        """Download the requested names (or every listed blob)."""
        if uris is None:
            names = [meta.uri for meta in await self.list_documents()]
        else:
            names = sorted(uris)
        return [await asyncio.to_thread(self._get, name) for name in names]

    def _list(self) -> list[DocumentMeta]:
        try:
            documents: list[DocumentMeta] = []
            for blob in self._container.list_blobs(name_starts_with=self.prefix):
                if not matches(blob.name, self.extensions):
                    continue
                documents.append(
                    DocumentMeta(
                        uri=blob.name,
                        step_id=blob.name,
                        fingerprint=str(blob.etag or "").strip('"'),
                        content_type=(
                            blob.content_settings.content_type
                            if blob.content_settings is not None
                            else None
                        )
                        or content_type_for(blob.name),
                    )
                )
            return documents
        except Exception as exc:  # noqa: BLE001 — provider errors are domain errors
            raise SourceError(
                f"Azure listing failed for {self.container!r}: {exc}"
            ) from exc

    def _get(self, name: str) -> RawDocument:
        try:
            downloader = self._container.download_blob(name)
            body = downloader.readall()
        except Exception as exc:  # noqa: BLE001 — provider errors are domain errors
            raise SourceError(
                f"Azure download failed for {self.container!r}/{name!r}: {exc}"
            ) from exc
        return RawDocument(
            step_id=name,
            uri=name,
            content_type=content_type_for(name),
            data=body,
            metadata={
                "sourceUrl": f"azure://{self.container}/{name}",
                "title": Path(name).stem,
            },
        )


__all__ = ["AzureBlobConnector"]
