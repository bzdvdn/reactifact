"""Generate a small mixed-format corpus on demand.

The corpus is created at runtime instead of committing binary fixtures: a fresh
checkout, CI and a container all start from the same files, and the example
stays small. Five formats cover the 0.38 extractor set:

- Markdown (headings -> sections)
- CSV (rows -> a Markdown table)
- XLSX (one section per sheet)
- PPTX (one section per slide)
- XML (path-addressed leaves)
"""

from __future__ import annotations

import csv
import importlib
from pathlib import Path

DEFAULT_ROOT = Path(".reactifact/knowledge_formats/corpus")
FILES = ("handbook.md", "orders.csv", "orders.xlsx", "deck.pptx", "catalog.xml")


def ensure_corpus(root: str | Path | None = None) -> Path:
    """Create the demo corpus when missing and return its directory."""
    target = Path(root) if root is not None else DEFAULT_ROOT
    if all((target / name).exists() for name in FILES):
        return target
    target.mkdir(parents=True, exist_ok=True)
    _write_markdown(target / "handbook.md")
    _write_csv(target / "orders.csv")
    _write_xml(target / "catalog.xml")
    _write_xlsx(target / "orders.xlsx")
    _write_pptx(target / "deck.pptx")
    return target


def _write_markdown(path: Path) -> None:
    path.write_text(
        "# Refund handbook\n\n"
        "## Window\n\n"
        "A refund is available within 30 days of delivery. The clock starts at\n"
        "the delivery timestamp on the order.\n\n"
        "## Approval\n\n"
        "Refunds above $100 require a manager approval before the refund is\n"
        "issued. Approved refunds settle on the original payment method within\n"
        "five business days.\n\n"
        "## Escalation\n\n"
        "Route pending refunds to the support queue after two failed capture\n"
        "attempts.\n",
        encoding="utf-8",
    )


def _write_csv(path: Path) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["order_id", "amount", "status"])
        writer.writerow(["ORD-1042", "349.00", "approved"])
        writer.writerow(["ORD-2087", "42.50", "refunded"])
        writer.writerow(["ORD-3301", "89.00", "delivered"])


def _write_xml(path: Path) -> None:
    path.write_text(
        "<catalog>\n"
        "  <item id='starter'>\n"
        "    <name>Starter</name>\n"
        "    <price currency='USD'>9.99</price>\n"
        "    <seats>1</seats>\n"
        "  </item>\n"
        "  <item id='team'>\n"
        "    <name>Team</name>\n"
        "    <price currency='USD'>49.00</price>\n"
        "    <seats>10</seats>\n"
        "  </item>\n"
        "</catalog>\n",
        encoding="utf-8",
    )


def _write_xlsx(path: Path) -> None:
    try:
        from openpyxl import Workbook  # type: ignore[import-untyped]
    except ModuleNotFoundError as exc:  # pragma: no cover - extra-gated
        raise ImportError(
            "XLSX needs the knowledge-office extra: pip install "
            '"reactifact[knowledge-office]"'
        ) from exc

    workbook = Workbook()
    orders = workbook.create_sheet("Orders")
    orders.append(["order_id", "amount", "status"])
    orders.append(["ORD-1042", 349.0, "approved"])
    orders.append(["ORD-2087", 42.5, "refunded"])
    orders.append(["ORD-3301", 89.0, "delivered"])

    notes = workbook.create_sheet("Notes")
    notes.append(["note", "value"])
    notes.append(["manager approval", "above $100"])
    notes.append(["settlement", "five business days"])
    default = workbook.active
    if default is not None:
        workbook.remove(default)
    workbook.save(path)


def _write_pptx(path: Path) -> None:
    try:
        # Imported dynamically so type-checking the example does not require the
        # optional `knowledge-office` extra (python-pptx has no stubs).
        pptx = importlib.import_module("pptx")
        pptx_util = importlib.import_module("pptx.util")
    except ModuleNotFoundError as exc:  # pragma: no cover - extra-gated
        raise ImportError(
            "PPTX needs the knowledge-office extra: pip install "
            '"reactifact[knowledge-office]"'
        ) from exc

    Presentation = pptx.Presentation
    Inches = pptx_util.Inches

    presentation = Presentation()
    first = presentation.slides.add_slide(presentation.slide_layouts[5])
    first.shapes.title.text = "Refund policy"
    body = first.shapes.add_textbox(Inches(1), Inches(1.5), Inches(6), Inches(1))
    body.text_frame.text = "30 days from delivery. Manager approval above $100."

    second = presentation.slides.add_slide(presentation.slide_layouts[5])
    second.shapes.title.text = "Escalation"
    body = second.shapes.add_textbox(Inches(1), Inches(1.5), Inches(6), Inches(1))
    body.text_frame.text = "Route pending refunds to the support queue."

    third = presentation.slides.add_slide(presentation.slide_layouts[5])
    third.shapes.title.text = "Settlement"
    body = third.shapes.add_textbox(Inches(1), Inches(1.5), Inches(6), Inches(1))
    body.text_frame.text = "Refunds settle within five business days."

    presentation.save(str(path))


__all__ = ["DEFAULT_ROOT", "FILES", "ensure_corpus"]
