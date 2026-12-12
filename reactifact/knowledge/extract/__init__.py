"""Extraction: `RawDocument` -> Canonical Content Tree (`Document`)."""

from .auto import AutoExtractor
from .base import Extractor, document_title
from .docx import DocxExtractor
from .pdf import PdfExtractor
from .pptx import PptxExtractor
from .structured import CsvExtractor, JsonExtractor
from .text import HtmlExtractor, MarkdownExtractor
from .xlsx import XlsxExtractor
from .xml import XmlExtractor

__all__ = [
    "AutoExtractor",
    "CsvExtractor",
    "DocxExtractor",
    "Extractor",
    "HtmlExtractor",
    "JsonExtractor",
    "MarkdownExtractor",
    "PdfExtractor",
    "PptxExtractor",
    "XlsxExtractor",
    "XmlExtractor",
    "document_title",
]
