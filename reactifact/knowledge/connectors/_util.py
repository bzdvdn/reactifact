"""Small helpers shared by object-store connectors."""

from __future__ import annotations

import mimetypes
from collections.abc import Sequence
from pathlib import Path

_FORMAT_TYPES = {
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


def content_type_for(key: str) -> str:
    """Best-effort content type from the suffix, then `mimetypes`."""
    suffix = Path(key).suffix.lower()
    if suffix in _FORMAT_TYPES:
        return _FORMAT_TYPES[suffix]
    guessed, _ = mimetypes.guess_type(key)
    return guessed or "application/octet-stream"


def matches(key: str, extensions: Sequence[str] | None) -> bool:
    """Whether `key` has one of the allowed extensions (case-insensitive)."""
    if not extensions:
        return True
    return key.lower().endswith(tuple(extensions))


__all__ = ["content_type_for", "matches"]
