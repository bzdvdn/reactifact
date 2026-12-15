"""Content-free tombstones for erased artifacts."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import ClassVar

from pydantic import BaseModel, Field

from .types import register


class Tombstone(BaseModel):
    """Audit marker left behind after `Context.erase(...)`.

    It records only identity and the content address of what was erased —
    never the payload — so the artifact can be removed from state, history and
    serialized blobs without losing the fact that it existed.
    """

    TYPE_ID: ClassVar[str] = "reactifact.tombstone"

    artifact_id: str
    data_type: str = ""
    version: int | None = None
    content_hash: str | None = None
    reason: str = "erasure"
    erased_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


register(Tombstone, type_id=Tombstone.TYPE_ID)

__all__ = ["Tombstone"]
