from __future__ import annotations

import asyncio
import io

import pytest
from reactifact.knowledge import (
    AutoExtractor,
    PptxExtractor,
    RawDocument,
    XlsxExtractor,
    XmlExtractor,
)

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
PPTX = "application/vnd.openxmlformats-officedocument.presentationml.presentation"


def _xlsx() -> bytes:
    openpyxl = pytest.importorskip("openpyxl")
    workbook = openpyxl.Workbook()
    first = workbook.active
    first.title = "Orders"
    first.append(["id", "amount"])
    first.append([1, 12.5])
    second = workbook.create_sheet("Notes")
    second.append(["note"])
    second.append(["refund"])
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def _pptx() -> bytes:
    pptx = pytest.importorskip("pptx")
    from pptx.util import Inches

    presentation = pptx.Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[5])
    slide.shapes.title.text = "Refunds"
    box = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(3), Inches(1))
    box.text_frame.text = "within 30 days"
    buffer = io.BytesIO()
    presentation.save(buffer)
    return buffer.getvalue()


def test_xlsx_sections_per_sheet() -> None:
    document = RawDocument(
        step_id="orders.xlsx",
        uri="orders.xlsx",
        content_type=XLSX,
        data=_xlsx(),
    )
    extracted = asyncio.run(XlsxExtractor().extract(document))
    assert [section.heading for section in extracted.sections] == ["Orders", "Notes"]
    assert "id | amount" in extracted.sections[0].body
    assert "refund" in extracted.sections[1].body


def test_xlsx_rejects_oversized_workbooks() -> None:
    document = RawDocument(
        step_id="orders.xlsx",
        uri="orders.xlsx",
        content_type=XLSX,
        data=_xlsx(),
    )
    with pytest.raises(ValueError, match="max_cells"):
        asyncio.run(XlsxExtractor(max_cells=2).extract(document))


def test_pptx_sections_per_slide() -> None:
    document = RawDocument(
        step_id="deck.pptx",
        uri="deck.pptx",
        content_type=PPTX,
        data=_pptx(),
    )
    extracted = asyncio.run(PptxExtractor().extract(document))
    assert extracted.sections[0].heading == "Refunds"
    assert "within 30 days" in extracted.sections[0].body


def test_xml_sections_by_top_level_child() -> None:
    pytest.importorskip("defusedxml")
    document = RawDocument(
        step_id="catalog.xml",
        uri="catalog.xml",
        content_type="application/xml",
        data=(
            b"<catalog><item id='1'><name>Widget</name></item>"
            b"<item id='2'><name>Gadget</name></item></catalog>"
        ),
    )
    extracted = asyncio.run(XmlExtractor().extract(document))
    assert [section.heading for section in extracted.sections] == ["item", "item[2]"]
    assert "Widget" in extracted.sections[0].body
    assert "catalog/item[2]/name: Gadget" in extracted.sections[1].body


def test_xml_rejects_malformed_and_oversized_documents() -> None:
    pytest.importorskip("defusedxml")
    bad = RawDocument(
        step_id="bad.xml", uri="bad.xml", content_type="application/xml", data=b"<a>"
    )
    with pytest.raises(ValueError, match="malformed"):
        asyncio.run(XmlExtractor().extract(bad))

    deep = RawDocument(
        step_id="deep.xml",
        uri="deep.xml",
        content_type="application/xml",
        data=b"<a><b><c>text</c></b></a>",
    )
    with pytest.raises(ValueError, match="max_nodes"):
        asyncio.run(XmlExtractor(max_nodes=1).extract(deep))


def test_auto_extractor_dispatches_new_formats() -> None:
    for content_type, data in ((XLSX, _xlsx()), (PPTX, _pptx())):
        document = RawDocument(
            step_id="doc", uri="doc", content_type=content_type, data=data
        )
        assert asyncio.run(AutoExtractor().extract(document)).sections


def test_ooxml_guard_rejects_bombs_and_non_zip() -> None:
    import io
    import zipfile

    from reactifact.knowledge.extract._ooxml import check_ooxml

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("word/document.xml", b"0" * 2_000_000)
    with pytest.raises(ValueError, match="expansion ratio"):
        check_ooxml(buffer.getvalue(), max_ratio=10)
    with pytest.raises(ValueError, match="not a valid OOXML"):
        check_ooxml(b"not a zip")
