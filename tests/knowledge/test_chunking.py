"""Auto, section and size chunkers plus canonical document text rendering."""

from __future__ import annotations

import asyncio

from reactifact.knowledge import AutoChunker, Document, Section, SizeChunker
from reactifact.knowledge.chunk import (
    SectionsChunker,
    document_text,
    section_text,
)


def test_auto_chunker_hard_splits_and_overlaps() -> None:
    long_paragraph = " ".join(f"word{i}" for i in range(80))
    document = Document(
        uri="doc.md",
        title="Doc",
        sections=(
            Section(
                heading="Intro",
                body=(
                    "First paragraph with enough words to split.\n\n"
                    "Second paragraph is also here.\n\n" + long_paragraph
                ),
            ),
            Section(heading="", body="No heading body"),
            Section(heading="Empty", body="   "),
        ),
    )
    chunker = AutoChunker(max_tokens=6, overlap=2)
    assert chunker.signature == "auto:6:2"
    chunks = asyncio.run(chunker.chunk(document))
    assert chunks
    assert chunks[0].metadata["title"] == "Doc"
    assert chunks[0].metadata["heading"] == "Intro"
    assert chunks[0].metadata["section_index"] == 0
    assert any(chunk.metadata["heading"] == "" for chunk in chunks)
    assert all(chunk.text.strip() for chunk in chunks)
    # Long paragraph is split into multiple pieces within the token budget.
    assert sum(1 for chunk in chunks if chunk.metadata["section_index"] == 0) >= 3


def test_sections_chunker_repeats_heading_on_continuations() -> None:
    body = " ".join(f"token{i}" for i in range(100))
    document = Document(
        uri="section.md",
        title="Sectioned",
        sections=(
            Section(heading="Policy", body=body),
            Section(heading="Other", body="short"),
        ),
    )
    chunker = SectionsChunker(max_tokens=5, overlap=1)
    assert chunker.signature == "sections:5:1"
    chunks = asyncio.run(chunker.chunk(document))
    assert len(chunks) > 2
    assert chunks[0].text.startswith("# Policy")
    # Continuations without their own heading prefix get it added back.
    continuation = [chunk for chunk in chunks if chunk.metadata["heading"] == "Policy"][
        1
    ]
    assert continuation.text.startswith("# Policy\n\n")
    assert chunks[-1].text == "# Other\n\nshort"


def test_size_chunker_character_budgets_and_overlap() -> None:
    long_text = " ".join(f"word{i}" for i in range(80))
    document = Document(
        uri="size.md",
        title="Sized",
        sections=(
            Section(heading="Long", body=long_text),
            Section(heading="", body="tiny"),
            Section(heading="Blank", body="   "),
        ),
    )
    chunker = SizeChunker(max_chars=24, overlap_chars=6)
    assert chunker.signature == "size:24:6"
    chunks = asyncio.run(chunker.chunk(document))
    assert chunks
    assert all(len(chunk.text) <= 24 for chunk in chunks)
    assert any(chunk.metadata["heading"] == "" for chunk in chunks)
    assert all(chunk.metadata["title"] == "Sized" for chunk in chunks)

    # Text without spaces and tiny budgets still make progress without looping.
    no_spaces = Document(
        uri="nospace.md",
        title="T",
        sections=(Section(heading="H", body="x" * 30),),
    )
    parts = asyncio.run(SizeChunker(max_chars=8, overlap_chars=4).chunk(no_spaces))
    assert parts and all(len(part.text) <= 8 for part in parts)
    # A section shorter than budget yields one chunk; blank yields none.
    assert not asyncio.run(
        SizeChunker(max_chars=10, overlap_chars=8).chunk(
            Document(
                uri="blank.md",
                title="B",
                sections=(Section(heading="", body="   "),),
            )
        )
    )


def test_section_text_and_document_text_variants() -> None:
    document = Document(
        uri="render.md",
        title="Render",
        sections=(
            Section(heading="Heading", body="Body"),
            Section(heading="", body="Plain"),
            Section(heading="HeadingOnly", body=""),
            Section(heading="", body=""),
        ),
    )
    assert section_text(document, document.sections[0]) == "# Heading\n\nBody"
    assert section_text(document, document.sections[1]) == "Plain"
    assert section_text(document, document.sections[2]) == ""
    assert section_text(document, document.sections[3]) == ""
    assert document_text(document) == "# Heading\n\nBody\n\nPlain"


def test_chunkers_accept_overlap_larger_than_budget() -> None:
    auto = AutoChunker(max_tokens=2, overlap=99)
    assert auto.overlap == 2
    size = SizeChunker(max_chars=10, overlap_chars=99)
    assert size.overlap_chars == 5
    document = Document(
        uri="short.md",
        title="T",
        sections=(Section(heading="H", body="short body"),),
    )
    assert asyncio.run(auto.chunk(document))
    assert asyncio.run(size.chunk(document))
