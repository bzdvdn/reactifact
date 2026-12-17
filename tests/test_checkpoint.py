import asyncio
import contextlib
import os
import tempfile

import pytest
from pydantic import BaseModel
from reactifact.checkpoints import FileBackend
from reactifact.commit import Commit
from reactifact.context import Context
from reactifact.patches import Update


class Doc(BaseModel):
    title: str
    content: str


def test_checkpoint_roundtrip():
    asyncio.run(_test_checkpoint_roundtrip())


async def _test_checkpoint_roundtrip():
    ws = Context()
    doc = ws.create(Doc(title="Test", content="Hello"))
    # update the artifact
    ws.update(doc.id, Doc(title="Test", content="Updated"))
    ws.log_commit(
        Commit(
            author="test",
            message="test commit",
            operations=[Update(doc.id, Doc(title="Test", content="Updated"))],
        )
    )

    with tempfile.TemporaryDirectory() as tmpdir:
        path = os.path.join(tmpdir, "checkpoint.json")
        await ws.save_checkpoint(path)

        # load into a new Context
        ws2 = await Context.load_checkpoint(path)

    # verify that the artifact was restored
    assert len(ws2.list_artifacts(Doc)) == 1
    restored_doc = ws2.list_artifacts(Doc)[0]
    assert restored_doc.id == doc.id
    assert restored_doc.data.content == "Updated"
    # check the version history
    versions = ws2.version_history(restored_doc.id)
    assert len(versions) == 2
    assert versions[0].data.content == "Hello"
    # check the commits
    commits = ws2.commit_log()
    assert len(commits) == 1
    assert commits[0].author == "test"
    assert len(commits[0].operations) == 1
    op = commits[0].operations[0]
    assert isinstance(op, Update)
    assert op.artifact_id == doc.id
    assert op.new_data.content == "Updated"


def test_file_backend_write_is_atomic_no_leftover_tmp():
    asyncio.run(_test_file_backend_write_is_atomic_no_leftover_tmp())


async def _test_file_backend_write_is_atomic_no_leftover_tmp():
    with tempfile.TemporaryDirectory() as tmpdir:
        path = os.path.join(tmpdir, "sub", "checkpoint.json")
        backend = FileBackend(path)
        await backend.save({"hello": "world"})

        assert os.path.exists(path)
        assert not os.path.exists(path + ".tmp")
        assert await backend.load() == {"hello": "world"}

        # a second save (overwrite) also leaves no .tmp behind and the
        # final file is never a half-written truncation of the old content
        await backend.save({"hello": "again"})
        assert not os.path.exists(path + ".tmp")
        assert await backend.load() == {"hello": "again"}


def test_postgres_kv_requires_dsn_and_lazy_driver():
    """The backend exists in the public API; psycopg is imported only at use.

    Run against a real Postgres with TEST_PG_DSN set:
      TEST_PG_DSN=postgresql://user:pass@localhost/reactifact pytest tests/test_checkpoint.py
    """
    import os

    dsn = os.environ.get("TEST_PG_DSN")
    if not dsn:
        pytest.skip("TEST_PG_DSN not set — skipping Postgres KV integration")
    import psycopg  # noqa: F401  (ensure the extra is installed)

    asyncio.run(_test_postgres_kv_roundtrip(dsn))


async def _test_postgres_kv_roundtrip(dsn: str) -> None:
    from reactifact.checkpoints import PostgreSQLKVBackend

    backend = PostgreSQLKVBackend(dsn)
    try:
        await backend.set("k1", {"hello": "world"})
        assert await backend.get("k1") == {"hello": "world"}
        assert await backend.keys() == ["k1"]
        assert await backend.set_if_absent("k2", {"v": 1}) is True
        assert await backend.set_if_absent("k2", {"v": 2}) is False
        assert await backend.get("k2") == {"v": 1}
        await backend.delete("k1")
        await backend.delete("k2")
        assert await backend.get("k1") is None
    finally:
        await backend.aclose()


def test_postgres_kv_self_heals_after_a_cancelled_query():
    """A poisoned shared connection must not wedge the store.

    A query cancelled mid-flight (a client that drops a streaming turn) leaves
    libpq busy/aborted; before the fix every later session read/write failed
    forever with ``InFailedSqlTransaction`` / "another command is already in
    progress". The backend must reconnect and retry instead.
    """
    dsn = os.environ.get("TEST_PG_DSN")
    if not dsn:
        pytest.skip("TEST_PG_DSN not set — skipping Postgres KV integration")
    import psycopg  # noqa: F401  (ensure the extra is installed)

    asyncio.run(_test_postgres_kv_self_heal(dsn))


async def _test_postgres_kv_self_heal(dsn: str) -> None:
    from reactifact.checkpoints import PostgreSQLKVBackend

    backend = PostgreSQLKVBackend(dsn)
    try:
        await backend.set("heal", {"v": 1})
        conn = await backend._connection()

        async def slow() -> None:
            async with conn.cursor() as cur:
                await cur.execute("SELECT pg_sleep(10)")

        task = asyncio.create_task(slow())
        await asyncio.sleep(0.3)
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

        assert await backend.get("heal") == {"v": 1}
        assert backend._conn is not conn  # reconnected, not the poisoned one
        await backend.delete("heal")
        assert await backend.get("heal") is None
    finally:
        await backend.aclose()


def test_require_extra_readable_error():
    """Missing extra dependency → a hint, not a bare ModuleNotFoundError."""
    from unittest import mock

    from reactifact._extras import require_extra

    def _boom(name, *a, **kw):
        raise ModuleNotFoundError(f"No module named '{name}'", name=name)

    with mock.patch("reactifact._extras.importlib.import_module", side_effect=_boom):
        try:
            require_extra("PostgreSQLKVBackend", "psycopg", "pg")
        except ImportError as exc:
            message = str(exc)
            assert 'pip install "reactifact[pg]"' in message
            assert "PostgreSQLKVBackend requires" in message
        else:  # pragma: no cover
            raise AssertionError("expected ImportError with the install hint")


def test_postgres_session_append_backend_roundtrip():
    dsn = os.environ.get("TEST_PG_DSN")
    if not dsn:
        pytest.skip("TEST_PG_DSN not set — skipping Postgres KV integration")
    import uuid

    import psycopg  # noqa: F401  (ensure the extra is installed)
    from reactifact.checkpoints import PostgreSQLKVBackend
    from reactifact.session import SessionStore

    session_id = f"pg-session-{uuid.uuid4().hex[:8]}"

    async def scenario() -> None:
        backend = PostgreSQLKVBackend(dsn)
        try:
            store = SessionStore(backend)
            ctx = Context()
            await store.save_session(session_id, ctx)
            assert await backend.entry_count(session_id) == 0

            doc = ctx.create(Doc(title="work", content="hello"))
            await store.save_session(session_id, ctx)
            assert await backend.entry_count(session_id) == 1

            loaded = await store.load_session(session_id)
            assert loaded is not None
            restored = loaded.get(doc.id)
            assert restored is not None
            assert restored.data.content == "hello"

            await store.delete_session(session_id)
            assert await store.load_session(session_id) is None
        finally:
            await backend.aclose()

    asyncio.run(scenario())


def test_postgres_compaction_boundary_crash_is_consistent():
    dsn = os.environ.get("TEST_PG_DSN")
    if not dsn:
        pytest.skip("TEST_PG_DSN not set — skipping Postgres KV integration")
    import uuid

    import psycopg  # noqa: F401  (ensure the extra is installed)
    from reactifact.checkpoints import PostgreSQLKVBackend
    from reactifact.patches import Create
    from reactifact.session import SessionStore

    session_id = f"pg-compact-{uuid.uuid4().hex[:8]}"

    async def scenario() -> None:
        def commit_doc(context: Context, text: str, artifact_id: str) -> None:
            context.apply_commit(
                Commit(
                    author="test",
                    message=f"add {text}",
                    operations=[
                        Create(
                            Doc(title=text, content="c"),
                            id=artifact_id,
                            artifact_id=artifact_id,
                        )
                    ],
                )
            )

        # Prepare snapshot v0 + one append entry (v1).
        backend = PostgreSQLKVBackend(dsn)
        try:
            store = SessionStore(backend, compact_every=None)
            context = Context()
            await store.save_session(session_id, context)
            commit_doc(context, "a", "doc:1")
            await store.save_session(session_id, context)
            assert await backend.entry_count(session_id) == 1
        finally:
            await backend.aclose()

        # Crash before the atomic snapshot+log replacement.
        backend = PostgreSQLKVBackend(dsn)
        try:
            store = SessionStore(backend, compact_every=2)
            loaded = await store.load_session(session_id)
            assert loaded is not None
            original = backend._replace_snapshot

            async def crash_before(key, data):
                raise RuntimeError("crash before replace")

            backend._replace_snapshot = crash_before
            with pytest.raises(RuntimeError, match="crash before replace"):
                commit_doc(loaded, "b", "doc:2")
                await store.save_session(session_id, loaded)
            assert original is not None
        finally:
            await backend.aclose()

        backend = PostgreSQLKVBackend(dsn)
        try:
            store = SessionStore(backend, compact_every=None)
            loaded_before = await store.load_session(session_id)
            assert loaded_before is not None
            assert [doc.data.title for doc in loaded_before.list_artifacts(Doc)] == [
                "a"
            ]
            assert await backend.entry_count(session_id) == 1
        finally:
            await backend.aclose()

        # Crash after the replacement committed but before mark_persisted.
        backend = PostgreSQLKVBackend(dsn)
        try:
            store = SessionStore(backend, compact_every=2)
            loaded = await store.load_session(session_id)
            assert loaded is not None
            original = backend._replace_snapshot

            async def crash_after(key, data):
                await original(key, data)
                raise RuntimeError("crash after replace")

            backend._replace_snapshot = crash_after
            with pytest.raises(RuntimeError, match="crash after replace"):
                commit_doc(loaded, "b", "doc:2")
                await store.save_session(session_id, loaded)
        finally:
            await backend.aclose()

        backend = PostgreSQLKVBackend(dsn)
        try:
            store = SessionStore(backend, compact_every=None)
            loaded_after = await store.load_session(session_id)
            assert loaded_after is not None
            assert [doc.data.title for doc in loaded_after.list_artifacts(Doc)] == [
                "a",
                "b",
            ]
            assert await backend.entry_count(session_id) == 0
            assert await backend.get(session_id) is not None
            await backend.delete(session_id)
            assert await backend.get(session_id) is None
        finally:
            await backend.aclose()

    asyncio.run(scenario())
