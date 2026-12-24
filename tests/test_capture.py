"""Source capture receipts: raw digest, extractor identity and provenance."""

from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path

import httpx
from pydantic import BaseModel
from reactifact import Context, Flow, RuntimeResources
from reactifact.audit import data_hash
from reactifact.capture import (
    CaptureStatus,
    ExtractorIdentity,
    ResolvedSource,
    SourceCapture,
    build_capture,
    verify_capture_bytes,
)
from reactifact.recipes import add_materialize_doc
from reactifact.sources import CSVSource, FileSystemSource, Source, SourceRef, WebSource


class Doc(BaseModel):
    path: str = ""
    content: str = ""


def test_filesystem_and_csv_resolve_captured_pin_raw_bytes(tmp_path: Path) -> None:
    page = tmp_path / "a.md"
    page.write_text("vitamin D prevents colds.", encoding="utf-8")
    fs = FileSystemSource(str(tmp_path), source_id="docs")
    ref = SourceRef(source_id="docs", locator="a.md", query_id="q1")
    resolution = asyncio.run(fs.resolve_captured(ref))
    assert resolution.content == "vitamin D prevents colds."
    assert resolution.complete is True
    assert resolution.raw == page.read_bytes()
    assert resolution.content_type == "text/markdown"
    capture = build_capture(
        source_id=ref.source_id,
        locator=ref.locator,
        resolution=resolution,
        extractor=fs.capture_identity(ref),
    )
    assert capture.status == CaptureStatus.OK
    assert capture.raw_sha256 == hashlib.sha256(page.read_bytes()).hexdigest()
    assert capture.raw_bytes == len(page.read_bytes())
    assert capture.extractor is not None
    assert capture.extractor.id == "FileSystemSource"
    assert capture.extractor.version
    assert verify_capture_bytes(capture, page.read_bytes())
    assert not verify_capture_bytes(capture, b"tampered")

    csv_path = tmp_path / "t.csv"
    csv_path.write_bytes(b"name,amount\na,1\nb,2\n")
    csv_source = CSVSource(str(tmp_path), source_id="tables")
    csv_ref = SourceRef(source_id="tables", locator="t.csv")
    csv_resolution = asyncio.run(csv_source.resolve_captured(csv_ref))
    assert csv_resolution.content == {
        "columns": ["name", "amount"],
        "rows": [["a", "1"], ["b", "2"]],
    }
    csv_capture = build_capture(
        source_id=csv_ref.source_id,
        locator=csv_ref.locator,
        resolution=csv_resolution,
        extractor=csv_source.capture_identity(csv_ref),
    )
    assert csv_capture.raw_sha256 == hashlib.sha256(csv_path.read_bytes()).hexdigest()
    assert csv_capture.content_type == "text/csv"


def test_web_source_resolve_captured_pins_response_bytes_and_revision() -> None:
    body = b"<html><title>T</title><body><p>hello</p></body></html>"

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=body,
            headers={
                "content-type": "text/html; charset=utf-8",
                "etag": '"v1"',
            },
        )

    source = WebSource(
        urls=["https://example.test/page"],
        source_id="web",
        transport=httpx.MockTransport(handler),
    )
    ref = SourceRef(source_id="web", locator="https://example.test/page")
    resolution = asyncio.run(source.resolve_captured(ref))
    assert "hello" in resolution.content
    assert resolution.raw == body
    assert resolution.content_type == "text/html"
    assert resolution.source_revision == '"v1"'
    assert resolution.complete is True


def test_generic_source_falls_back_to_partial_capture() -> None:
    class MemorySource(Source):
        async def resolve(self, ref: SourceRef) -> str:
            return f"payload:{ref.locator}"

    source = MemorySource("memory")
    ref = SourceRef(source_id="memory", locator="x")
    resolution = asyncio.run(source.resolve_captured(ref))
    assert resolution.content == "payload:x"
    assert resolution.complete is False
    capture = build_capture(
        source_id=ref.source_id,
        locator=ref.locator,
        resolution=resolution,
        extractor=source.capture_identity(ref),
    )
    assert capture.status == CaptureStatus.PARTIAL
    assert capture.raw_sha256
    assert resolution.raw is not None


def test_extractor_identity_changes_capture_hash() -> None:
    resolution = ResolvedSource(
        content="text",
        raw=b"text",
        content_type="text/plain",
        complete=True,
    )
    first = build_capture(
        source_id="s",
        locator="l",
        resolution=resolution,
        extractor=ExtractorIdentity(id="parser", version="1"),
    )
    second = build_capture(
        source_id="s",
        locator="l",
        resolution=resolution,
        extractor=ExtractorIdentity(id="parser", version="2"),
    )
    assert first.raw_sha256 == second.raw_sha256
    assert data_hash(first) != data_hash(second)


def test_add_materialize_doc_capture_creates_linked_receipts(tmp_path: Path) -> None:
    page = tmp_path / "a.md"
    page.write_text("vitamin D prevents colds.", encoding="utf-8")
    source = FileSystemSource(str(tmp_path), source_id="docs")

    def build() -> Context:
        flow = Flow("captured")
        refs = flow.input(SourceRef)
        docs = add_materialize_doc(
            flow,
            source=refs,
            doc_type=Doc,
            text_field="content",
            field_map={"path": "locator"},
            capture=True,
        )
        flow.output(docs)
        ctx = Context(resources=RuntimeResources(sources={"docs": source}))
        ctx.create(SourceRef(source_id="docs", locator="a.md"), id="ref:a")
        asyncio.run(flow.compile(validate=False).runtime(ctx).arun())
        return ctx

    ctx = build()
    captures = ctx.list_artifacts(SourceCapture)
    assert len(captures) == 1
    capture = captures[0]
    assert capture.id == "capture:resolved:ref:a"
    assert capture.data.status == CaptureStatus.OK
    assert capture.data.raw_sha256 == hashlib.sha256(page.read_bytes()).hexdigest()
    assert capture.data.extractor is not None
    assert capture.data.extractor.id == "FileSystemSource"
    assert capture.data.retrieval["locator"] == "a.md"

    docs = ctx.list_artifacts(Doc)
    assert len(docs) == 1
    assert ctx.get("resolved:ref:a") is not None
    assert [a.id for a in ctx.related(docs[0].id, relation="extracted_from")] == [
        capture.id
    ]
    assert [a.id for a in ctx.related(capture.id, relation="materialized_from")] == [
        "ref:a"
    ]
    # Two identical runs produce the same capture and context hash.
    second = build()
    assert second.latest(SourceCapture) is not None
    assert data_hash(second.latest(SourceCapture).data) == data_hash(capture.data)


def test_add_materialize_doc_capture_records_failure() -> None:
    class BrokenSource(Source):
        async def resolve(self, ref: SourceRef) -> str:
            raise OSError("disk unreadable")

    errors: list[tuple[SourceRef, BaseException | None]] = []
    flow = Flow("failed-capture")
    refs = flow.input(SourceRef)
    docs = add_materialize_doc(
        flow,
        source=refs,
        doc_type=Doc,
        text_field="content",
        capture=True,
        on_error=lambda ref, exc: errors.append((ref, exc)),
    )
    flow.output(docs)
    ctx = Context(
        resources=RuntimeResources(sources={"broken": BrokenSource("broken")})
    )
    ctx.create(SourceRef(source_id="broken", locator="x"), id="ref:x")
    asyncio.run(flow.compile(validate=False).runtime(ctx).arun())

    assert errors
    assert isinstance(errors[0][1], OSError)
    capture = ctx.latest(SourceCapture)
    assert capture is not None
    assert capture.data.status == CaptureStatus.FAILED
    assert "disk unreadable" in capture.data.error
    assert ctx.list_artifacts(Doc) == []


def test_capture_store_roundtrip_and_verify_extraction(tmp_path: Path) -> None:
    from reactifact.artifacts import artifact_content_hash
    from reactifact.capture import (
        Attestation,
        ExtractionKind,
        FileCaptureStore,
        InMemoryCaptureStore,
        duplicate_attestation_keys,
        duplicate_attestation_outputs,
        verify_attestation,
        verify_extraction,
    )

    raw = b"name,amount\na,1\n"
    mem = InMemoryCaptureStore()
    digest = asyncio.run(mem.put(raw))
    assert digest == hashlib.sha256(raw).hexdigest()
    assert asyncio.run(mem.get(digest)) == raw
    store = FileCaptureStore(tmp_path / "captures")
    assert asyncio.run(store.put(raw)) == digest
    assert asyncio.run(store.get(digest)) == raw

    doc = Doc(path="a", content="parsed")
    extractor = ExtractorIdentity(
        id="csv", version="1", kind=ExtractionKind.DETERMINISTIC
    )
    capture = build_capture(
        source_id="s",
        locator="a",
        resolution=ResolvedSource(content=doc, raw=raw, complete=True),
        extractor=extractor,
    )
    expected_hash = artifact_content_hash(doc)
    matched = verify_extraction(
        capture,
        raw,
        artifact_hash=expected_hash,
        extractor=lambda data: Doc(path="a", content="parsed"),
    )
    assert matched.status == "match"
    drifted = verify_extraction(
        capture,
        raw,
        artifact_hash=expected_hash,
        extractor=lambda data: Doc(path="a", content="different"),
    )
    assert drifted.status == "drift"
    tampered = verify_extraction(
        capture,
        b"tampered",
        artifact_hash=expected_hash,
        extractor=lambda data: doc,
    )
    assert tampered.status == "drift"
    model_capture = build_capture(
        source_id="s",
        locator="a",
        resolution=ResolvedSource(content=doc, raw=raw, complete=True),
        extractor=ExtractorIdentity(
            id="llm", kind=ExtractionKind.MODEL, model_id="m", prompt_hash="p"
        ),
    )
    assert (
        verify_extraction(
            model_capture, raw, artifact_hash=expected_hash, extractor=lambda data: doc
        ).status
        == "unverifiable"
    )

    first = Attestation(
        attestor_id="a1",
        key_id="key-1",
        nonce="n1",
        subject_sha256=expected_hash,
        signature="sig-1",
    )
    assert verify_attestation(
        first, expected_hash, lambda att, subject: att.signature == "sig-1"
    )
    assert not verify_attestation(
        first, "other", lambda att, subject: att.signature == "sig-1"
    )
    alias = Attestation(
        attestor_id="a2",
        key_id="key-1",
        nonce="n2",
        subject_sha256=expected_hash,
        signature="sig-2",
    )
    assert "key-1" in duplicate_attestation_keys([first, alias])
    first.output_sha256 = "same-output"
    alias.output_sha256 = "same-output"
    collisions = duplicate_attestation_outputs([first, alias])
    assert collisions["same-output"] == [first, alias]
    single = Attestation(attestor_id="solo", output_sha256="unique-output")
    assert duplicate_attestation_outputs([single]) == {}


def test_add_materialize_doc_archives_raw_capture(tmp_path: Path) -> None:
    from reactifact.capture import FileCaptureStore

    page = tmp_path / "a.md"
    page.write_text("archived body", encoding="utf-8")
    source = FileSystemSource(str(tmp_path), source_id="docs")
    capture_store = FileCaptureStore(tmp_path / "captures")
    flow = Flow("archived")
    refs = flow.input(SourceRef)
    docs = add_materialize_doc(
        flow,
        source=refs,
        doc_type=Doc,
        text_field="content",
        field_map={"path": "locator"},
        capture=True,
        capture_store=capture_store,
    )
    flow.output(docs)
    ctx = Context(resources=RuntimeResources(sources={"docs": source}))
    ctx.create(SourceRef(source_id="docs", locator="a.md"), id="ref:a")
    asyncio.run(flow.compile(validate=False).runtime(ctx).arun())

    capture = ctx.latest(SourceCapture)
    assert capture is not None
    assert capture.data.raw_archived is True
    raw = asyncio.run(capture_store.get(capture.data.raw_sha256))
    assert raw == page.read_bytes()


def test_audit_receipt_flags_attestation_collisions_kind_aware() -> None:
    from reactifact.audit import build_report
    from reactifact.capture import Attestation, ExtractionKind

    def attestors() -> list[Attestation]:
        return [
            Attestation(
                attestor_id="a1",
                key_id="shared",
                output_sha256="same-output",
            ),
            Attestation(
                attestor_id="a2",
                key_id="shared",
                output_sha256="same-output",
            ),
        ]

    def report_for(kind: ExtractionKind):
        context = Context()
        doc = context.create(Doc(path="a", content="x"), id="doc:a")
        capture = context.create(
            SourceCapture(
                source_id="s",
                locator="a",
                extractor=ExtractorIdentity(id="ext", kind=kind),
                attestations=attestors(),
            ),
            id="capture:a",
        )
        context.link(doc.id, "extracted_from", capture.id)
        return build_report(context, doc)

    model_capture = report_for(ExtractionKind.MODEL).captures[0]
    assert model_capture.attestation_key_collisions == ["shared"]
    assert model_capture.attestation_output_collisions == ["same-output"]

    deterministic = report_for(ExtractionKind.DETERMINISTIC).captures[0]
    assert deterministic.attestation_key_collisions == ["shared"]
    assert deterministic.attestation_output_collisions == []
