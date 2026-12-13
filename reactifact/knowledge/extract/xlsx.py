"""XLSX extractor (optional ``knowledge-office`` extra)."""

from __future__ import annotations

import io
from datetime import date, datetime

from ..._extras import require_extra
from ..models import Document, RawDocument, Section
from ..offload import OffloadPolicy
from ._ooxml import check_ooxml
from .base import OffloadedExtractor, document_title

_MAX_CELLS = 200_000


class XlsxExtractor(OffloadedExtractor):
    """One section per worksheet, rows rendered as pipe-separated cells.

    Read-only mode keeps memory bounded; `max_cells` rejects pathological
    exports instead of turning them into an unretrievable wall of text.
    """

    def __init__(
        self,
        *,
        max_cells: int = _MAX_CELLS,
        max_rows: int = 5_000,
        policy: OffloadPolicy | None = None,
    ) -> None:
        super().__init__(policy)
        self.max_cells = max(1, max_cells)
        self.max_rows = max(1, max_rows)

    def extract_sync(self, document: RawDocument) -> Document:
        """Render each sheet as `Sheet: <name>` sections."""
        openpyxl = require_extra("XlsxExtractor", "openpyxl", "knowledge-office")
        check_ooxml(document.data)
        workbook = openpyxl.load_workbook(
            io.BytesIO(document.data), read_only=True, data_only=True
        )
        try:
            title = document_title(document)
            sections: list[Section] = []
            cells = 0
            for worksheet in workbook.worksheets:
                rows: list[str] = []
                for index, row in enumerate(worksheet.iter_rows(values_only=True)):
                    if index >= self.max_rows:
                        raise ValueError(
                            f"sheet {worksheet.title!r} exceeds max_rows="
                            f"{self.max_rows}"
                        )
                    cells += len(row)
                    if cells > self.max_cells:
                        raise ValueError(f"workbook exceeds max_cells={self.max_cells}")
                    values = [_cell(value) for value in row]
                    if not any(values):
                        continue
                    rows.append(" | ".join(values))
                if rows:
                    sections.append(
                        Section(heading=worksheet.title, body="\n".join(rows))
                    )
            return Document(
                uri=document.uri,
                title=title,
                sections=tuple(sections),
                metadata=document.metadata,
            )
        finally:
            workbook.close()


def _cell(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).replace("\n", " ").strip()


__all__ = ["XlsxExtractor"]
