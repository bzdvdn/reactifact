"""Content-type dispatch across the built-in extractors."""

from __future__ import annotations

from pathlib import Path

from ..models import Document, RawDocument
from ..offload import OffloadPolicy
from .docx import DocxExtractor
from .pdf import PdfExtractor
from .pptx import PptxExtractor
from .structured import CsvExtractor, JsonExtractor
from .text import HtmlExtractor, MarkdownExtractor
from .xlsx import XlsxExtractor
from .xml import XmlExtractor

_MARKDOWN_TYPES = {"text/markdown", "text/plain", "text/x-markdown"}
_HTML_TYPES = {"text/html", "application/xhtml+xml"}
_CSV_TYPES = {"text/csv", "application/csv"}
_JSON_TYPES = {"application/json", "text/json"}
_PDF_TYPES = {"application/pdf"}
_DOCX_TYPES = {
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
}
_XLSX_TYPES = {"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}
_PPTX_TYPES = {
    "application/vnd.openxmlformats-officedocument.presentationml.presentation"
}
_XML_TYPES = {"application/xml", "text/xml"}


class AutoExtractor:
    """Dispatches to a format extractor by content type, then by extension."""

    def __init__(self, policy: OffloadPolicy | None = None) -> None:
        self.offload = policy or OffloadPolicy()

    async def extract(self, document: RawDocument) -> Document:
        """Extract using the declared content type or the URI suffix."""
        content_type = document.content_type.split(";", 1)[0].strip().lower()
        suffix = Path(document.uri).suffix.lower()

        if content_type in _MARKDOWN_TYPES or (
            not content_type and suffix in {".md", ".markdown", ".txt"}
        ):
            return await MarkdownExtractor(self.offload).extract(document)
        if content_type in _HTML_TYPES or suffix in {".html", ".htm"}:
            return await HtmlExtractor(self.offload).extract(document)
        if content_type in _CSV_TYPES or suffix == ".csv":
            return await CsvExtractor(policy=self.offload).extract(document)
        if (
            content_type in _JSON_TYPES
            or content_type.endswith("+json")
            or (suffix == ".json")
        ):
            return await JsonExtractor(self.offload).extract(document)
        if content_type in _PDF_TYPES or suffix == ".pdf":
            return await PdfExtractor(self.offload).extract(document)
        if content_type in _DOCX_TYPES or suffix == ".docx":
            return await DocxExtractor(self.offload).extract(document)
        if content_type in _XLSX_TYPES or suffix in {".xlsx", ".xlsm"}:
            return await XlsxExtractor(policy=self.offload).extract(document)
        if content_type in _PPTX_TYPES or suffix == ".pptx":
            return await PptxExtractor(policy=self.offload).extract(document)
        if (
            content_type in _XML_TYPES
            or suffix == ".xml"
            or (content_type.endswith("+xml") and not content_type.startswith("image/"))
        ):
            return await XmlExtractor(policy=self.offload).extract(document)
        raise ValueError(
            f"unsupported content type {document.content_type!r} for "
            f"{document.uri!r}; install an extractor extra or pass extractor="
        )


__all__ = ["AutoExtractor"]
