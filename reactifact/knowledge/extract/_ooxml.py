"""Cheap guards for OOXML (zip) containers before parsing."""

from __future__ import annotations

import io
import zipfile

_MAX_UNCOMPRESSED = 64 * 1024 * 1024
_MAX_RATIO = 200


def check_ooxml(
    data: bytes,
    *,
    max_uncompressed: int = _MAX_UNCOMPRESSED,
    max_ratio: int = _MAX_RATIO,
) -> None:
    """Reject a non-zip or a zip bomb before handing bytes to a parser.

    DOCX/XLSX/PPTX are zip archives. A tiny upload can declare gigabytes of
    uncompressed content, so the size and expansion ratio are checked from the
    central directory without extracting anything.
    """
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise ValueError("not a valid OOXML document (zip container)") from exc
    with archive:
        entries = archive.infolist()
        total = sum(info.file_size for info in entries)
        compressed = sum(max(1, info.compress_size) for info in entries)
    if total > max_uncompressed:
        raise ValueError(
            f"OOXML document declares {total} uncompressed bytes "
            f"(limit {max_uncompressed})"
        )
    if total / compressed > max_ratio:
        raise ValueError(
            f"OOXML expansion ratio {total / compressed:.0f}x exceeds {max_ratio}x"
        )


__all__ = ["check_ooxml"]
