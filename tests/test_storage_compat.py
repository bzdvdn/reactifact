"""Compatibility tests against storage artifacts written by reactifact 0.40.0."""

from __future__ import annotations

import asyncio
import json
import shutil
import sqlite3
from pathlib import Path

from reactifact import Context, RuntimeResources
from reactifact.checkpoints import (
    FileBackend,
    FileKVBackend,
    SQLiteBackend,
    SQLiteKVBackend,
)
from reactifact.knowledge import (
    Document,
    JobStatus,
    SqliteDocumentArchive,
    SqliteJobLedger,
)
from reactifact.runtime import Runtime
from reactifact.session import SessionStore
from reactifact.tracing import TraceStore

from tests._storage_models import ANSWER_GROUP, Answer, Question

FIXTURES = Path(__file__).parent / "fixtures" / "storage"


def _copy_fixture(tmp_path: Path, name: str) -> Path:
    source = FIXTURES / name
    assert source.exists(), f"missing 0.40 storage fixture: {source}"
    target = tmp_path / name
    if source.is_dir():
        shutil.copytree(source, target)
    else:
        shutil.copy2(source, target)
    return target


def _check_session_fixture(make_backend) -> None:
    async def scenario() -> None:
        backend = make_backend()
        try:
            store = SessionStore(backend)
            session = await store.open("legacy-040", resources=RuntimeResources())
            assert [
                artifact.data.text
                for artifact in session.context.list_artifacts(Question)
            ] == ["first-040", "pending-040"]
            assert [
                artifact.data.text
                for artifact in session.context.list_artifacts(Answer)
            ] == ["FIRST-040"]
            assert any(
                event.artifact_type is Question
                for event in session.context.pending_events()
            )

            runtime = Runtime(
                session.context,
                groups=[ANSWER_GROUP],
                session=session,
            )
            await runtime.arun()
        finally:
            await backend.aclose()

        reopened_backend = make_backend()
        try:
            reopened = await SessionStore(reopened_backend).open(
                "legacy-040", resources=RuntimeResources()
            )
            assert [
                artifact.data.text
                for artifact in reopened.context.list_artifacts(Answer)
            ] == ["FIRST-040", "PENDING-040"]
        finally:
            await reopened_backend.aclose()

    asyncio.run(scenario())


def test_040_sqlite_session_fixture_loads_and_resumes(tmp_path: Path) -> None:
    db = _copy_fixture(tmp_path, "sessions_040.sqlite3")
    _check_session_fixture(lambda: SQLiteKVBackend(str(db)))


def test_040_file_session_fixture_loads_and_resumes(tmp_path: Path) -> None:
    directory = _copy_fixture(tmp_path, "sessions_file_040")
    _check_session_fixture(lambda: FileKVBackend(str(directory)))


def test_040_checkpoint_fixtures_load(tmp_path: Path) -> None:
    sqlite_db = _copy_fixture(tmp_path, "checkpoint_040.sqlite3")
    file_path = _copy_fixture(tmp_path, "checkpoint_040.json")

    async def scenario() -> None:
        for backend in (SQLiteBackend(str(sqlite_db)), FileBackend(str(file_path))):
            try:
                context = await Context.load_checkpoint(backend)
            finally:
                await backend.aclose()
            assert context.version >= 1
            assert [
                artifact.data.text for artifact in context.list_artifacts(Answer)
            ] == ["CHECKPOINT-040"]

    asyncio.run(scenario())


def test_040_fixtures_reject_future_context_format(tmp_path: Path) -> None:
    """Every context-carrying fixture rejects a payload from a newer format."""
    session_db = _copy_fixture(tmp_path, "sessions_040.sqlite3")
    session_dir = _copy_fixture(tmp_path, "sessions_file_040")
    checkpoint_db = _copy_fixture(tmp_path, "checkpoint_040.sqlite3")
    checkpoint_file = _copy_fixture(tmp_path, "checkpoint_040.json")

    def bump(payload: dict) -> dict:
        payload["format_version"] = 999
        return payload

    with sqlite3.connect(session_db) as connection:
        raw = connection.execute(
            "SELECT data FROM kv_entries WHERE key = ?", ("legacy-040",)
        ).fetchone()[0]
        connection.execute(
            "UPDATE kv_entries SET data = ? WHERE key = ?",
            (json.dumps(bump(json.loads(raw))), "legacy-040"),
        )
        connection.commit()

    file_session = session_dir / "legacy-040.json"
    envelope = json.loads(file_session.read_text(encoding="utf-8"))
    envelope["data"] = bump(envelope["data"])
    file_session.write_text(json.dumps(envelope), encoding="utf-8")

    with sqlite3.connect(checkpoint_db) as connection:
        raw = connection.execute("SELECT data FROM checkpoint WHERE id = 1").fetchone()[
            0
        ]
        connection.execute(
            "UPDATE checkpoint SET data = ? WHERE id = 1",
            (json.dumps(bump(json.loads(raw))),),
        )
        connection.commit()

    checkpoint_file.write_text(
        json.dumps(bump(json.loads(checkpoint_file.read_text(encoding="utf-8")))),
        encoding="utf-8",
    )

    async def scenario() -> None:
        for backend, session_id in (
            (SQLiteKVBackend(str(session_db)), "legacy-040"),
            (FileKVBackend(str(session_dir)), "legacy-040"),
        ):
            try:
                store = SessionStore(backend)
                await store.open(session_id, resources=RuntimeResources())
                raise AssertionError(f"session {session_id} unexpectedly loaded")
            except ValueError as exc:
                assert "newer than this reactifact" in str(exc)
            finally:
                await backend.aclose()

        for backend in (
            SQLiteBackend(str(checkpoint_db)),
            FileBackend(str(checkpoint_file)),
        ):
            try:
                await Context.load_checkpoint(backend)
                raise AssertionError("future checkpoint unexpectedly loaded")
            except ValueError as exc:
                assert "newer than this reactifact" in str(exc)
            finally:
                await backend.aclose()

    asyncio.run(scenario())


def test_040_knowledge_archive_fixture_loads(tmp_path: Path) -> None:
    db = _copy_fixture(tmp_path, "archive_040.sqlite3")

    async def scenario() -> Document | None:
        archive = SqliteDocumentArchive(db)
        try:
            document = await archive.get("guide.md", source_id="docs")
            if document is not None:
                assert document.title == "Guide"
                assert document.sections[0].body == "Refunds within 30 days."
                assert document.metadata == {
                    "sourceUrl": "https://example.test/guide.md",
                    "updated_at": "2026-12-10T10:00:00+00:00",
                }
                assert "Refunds within 30 days." in (
                    await archive.get_text("guide.md", source_id="docs") or ""
                )
            return document
        finally:
            await archive.aclose()

    assert asyncio.run(scenario()) is not None


def test_040_knowledge_ledger_fixture_loads(tmp_path: Path) -> None:
    db = _copy_fixture(tmp_path, "ledger_040.sqlite3")

    async def scenario() -> None:
        ledger = SqliteJobLedger(db)
        jobs = await ledger.list()
        finished = next(job for job in jobs if job.source_id == "docs")
        assert finished.status == JobStatus.OK
        assert finished.stats["chunks_indexed"] == 5

        fresh = await ledger.active("fresh-source")
        assert fresh is not None
        assert fresh.status == JobStatus.QUEUED
        assert fresh.source_id == "fresh-source"

    asyncio.run(scenario())


def test_040_trace_store_fixture_loads(tmp_path: Path) -> None:
    db = _copy_fixture(tmp_path, "traces_040.sqlite3")

    async def scenario() -> None:
        store = TraceStore(str(db))
        try:
            page = await store.query()
            assert page["total"] >= 1
            item = page["items"][0]
            trace = await store.get(item["id"])
            assert trace is not None
            assert [span.agent for span in trace.spans] == ["answerer"]
        finally:
            store.close()

    asyncio.run(scenario())
