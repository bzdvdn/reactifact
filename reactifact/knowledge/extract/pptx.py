"""PPTX extractor (optional ``knowledge-office`` extra)."""

from __future__ import annotations

import io

from ..._extras import require_extra
from ..models import Document, RawDocument, Section
from ..offload import OffloadPolicy
from ._ooxml import check_ooxml
from .base import OffloadedExtractor, document_title


class PptxExtractor(OffloadedExtractor):
    """One section per slide: title, text frames and tables."""

    def __init__(
        self,
        *,
        include_notes: bool = False,
        policy: OffloadPolicy | None = None,
    ) -> None:
        super().__init__(policy)
        self.include_notes = include_notes

    def extract_sync(self, document: RawDocument) -> Document:
        """Render all slides as `Slide N` (or title) sections."""
        pptx = require_extra("PptxExtractor", "pptx", "knowledge-office")
        check_ooxml(document.data)
        presentation = pptx.Presentation(io.BytesIO(document.data))
        sections: list[Section] = []
        for index, slide in enumerate(presentation.slides, start=1):
            title_shape = slide.shapes.title
            title = (title_shape.text.strip() if title_shape is not None else "") or ""
            parts: list[str] = []
            for shape in slide.shapes:
                if getattr(shape, "has_text_frame", False):
                    text = shape.text_frame.text.strip()
                    if text and text != title:
                        parts.append(text)
                if getattr(shape, "has_table", False):
                    rows = [
                        " | ".join(cell.text.strip() for cell in row.cells)
                        for row in shape.table.rows
                    ]
                    if rows:
                        parts.append("\n".join(rows))
            if self.include_notes and getattr(slide, "has_notes_slide", False):
                notes = slide.notes_slide.notes_text_frame.text.strip()
                if notes:
                    parts.append("Notes: " + notes)
            if title or parts:
                sections.append(
                    Section(
                        heading=title or f"Slide {index}",
                        body="\n\n".join(parts),
                    )
                )
        if not sections:
            return Document(
                uri=document.uri,
                title=document_title(document),
                sections=(),
                metadata=document.metadata,
            )
        declared = getattr(getattr(presentation, "core_properties", None), "title", "")
        return Document(
            uri=document.uri,
            title=str(declared or document_title(document)),
            sections=tuple(sections),
            metadata=document.metadata,
        )


__all__ = ["PptxExtractor"]
