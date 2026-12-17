"""Deadlines, cancellation and shutdown with a session-backed Context."""

from __future__ import annotations

import asyncio
import contextlib
from pathlib import Path

from reactifact import Consume, Patch, RuntimeResources
from reactifact._group import Group
from reactifact.checkpoints import SQLiteKVBackend
from reactifact.runtime import Runtime, cancel_run
from reactifact.session import SessionStore

from tests._durability_app import (
    ANSWER_GROUP,
    ECHO_GROUP,
    Answer,
    Echoed,
    Question,
)


async def _seed(db: Path) -> None:
    backend = SQLiteKVBackend(str(db))
    try:
        store = SessionStore(backend)
        session = await store.open("s1", resources=RuntimeResources())
        session.context.create(Question(text="hello"), id="question:1")
        await session.save()
    finally:
        await backend.aclose()


async def _load(db: Path):
    backend = SQLiteKVBackend(str(db))
    store = SessionStore(backend)
    session = await store.open("s1", resources=RuntimeResources())
    return backend, session


def _slow_echo(started: asyncio.Event, *, delay: float = 30.0):
    class SlowEcho(Group):
        async def run(self, event, context):
            started.set()
            await asyncio.sleep(delay)
            return Patch().create(Echoed(text="late"))

    return Group(SlowEcho(), on=[Consume(Answer)])


def test_cancel_run_mid_turn_keeps_last_committed_generation_and_trigger(
    tmp_path: Path,
) -> None:
    db = tmp_path / "sessions.sqlite3"

    async def scenario() -> None:
        await _seed(db)
        backend, session = await _load(db)
        started = asyncio.Event()
        runtime = Runtime(
            session.context,
            groups=[ANSWER_GROUP, _slow_echo(started)],
            session=session,
        )
        task = asyncio.create_task(runtime.arun())
        await asyncio.wait_for(started.wait(), 1.0)
        assert cancel_run(runtime.run_id) is True
        with contextlib.suppress(asyncio.CancelledError):
            await task
        await backend.aclose()

        backend2, session2 = await _load(db)
        try:
            assert [a.data.text for a in session2.context.list_artifacts(Answer)] == [
                "HELLO"
            ]
            assert session2.context.list_artifacts(Echoed) == []
            assert any(
                event.artifact_type is Answer
                for event in session2.context.pending_events()
            )
            runtime2 = Runtime(session2.context, groups=[ECHO_GROUP], session=session2)
            await runtime2.arun()
            assert [a.data.text for a in session2.context.list_artifacts(Echoed)] == [
                "HELLO!"
            ]
        finally:
            await backend2.aclose()

        backend3, session3 = await _load(db)
        try:
            assert [a.data.text for a in session3.context.list_artifacts(Answer)] == [
                "HELLO"
            ]
            assert [a.data.text for a in session3.context.list_artifacts(Echoed)] == [
                "HELLO!"
            ]
        finally:
            await backend3.aclose()

    asyncio.run(scenario())


def test_cancel_run_per_turn_rolls_back_the_unfinished_turn(tmp_path: Path) -> None:
    db = tmp_path / "sessions.sqlite3"

    async def scenario() -> None:
        await _seed(db)
        backend, session = await _load(db)
        started = asyncio.Event()
        runtime = Runtime(
            session.context,
            groups=[ANSWER_GROUP, _slow_echo(started)],
            session=session,
            session_save_policy="per_turn",
        )
        task = asyncio.create_task(runtime.arun())
        await asyncio.wait_for(started.wait(), 1.0)
        assert cancel_run(runtime.run_id) is True
        with contextlib.suppress(asyncio.CancelledError):
            await task
        await backend.aclose()

        backend2, session2 = await _load(db)
        try:
            assert session2.context.list_artifacts(Answer) == []
            assert session2.context.list_artifacts(Echoed) == []
            assert any(
                event.artifact_type is Question
                for event in session2.context.pending_events()
            )
            runtime2 = Runtime(
                session2.context,
                groups=[ANSWER_GROUP, ECHO_GROUP],
                session=session2,
            )
            await runtime2.arun()
        finally:
            await backend2.aclose()

        backend3, session3 = await _load(db)
        try:
            assert [a.data.text for a in session3.context.list_artifacts(Answer)] == [
                "HELLO"
            ]
            assert [a.data.text for a in session3.context.list_artifacts(Echoed)] == [
                "HELLO!"
            ]
        finally:
            await backend3.aclose()

    asyncio.run(scenario())


def test_shutdown_timeout_mid_turn_preserves_committed_progress(tmp_path: Path) -> None:
    db = tmp_path / "sessions.sqlite3"

    async def scenario() -> None:
        await _seed(db)
        backend, session = await _load(db)
        started = asyncio.Event()
        runtime = Runtime(
            session.context,
            groups=[ANSWER_GROUP, _slow_echo(started)],
            session=session,
        )
        task = asyncio.create_task(runtime.arun())
        await asyncio.wait_for(started.wait(), 1.0)
        await runtime.ashutdown(timeout=0.05)
        with contextlib.suppress(asyncio.CancelledError):
            await task
        await backend.aclose()

        backend2, session2 = await _load(db)
        try:
            assert [a.data.text for a in session2.context.list_artifacts(Answer)] == [
                "HELLO"
            ]
            assert session2.context.list_artifacts(Echoed) == []
            assert any(
                event.artifact_type is Answer
                for event in session2.context.pending_events()
            )
        finally:
            await backend2.aclose()

    asyncio.run(scenario())


def test_graceful_shutdown_persists_the_finished_turn(tmp_path: Path) -> None:
    db = tmp_path / "sessions.sqlite3"

    async def scenario() -> None:
        await _seed(db)
        backend, session = await _load(db)
        started = asyncio.Event()
        runtime = Runtime(
            session.context,
            groups=[ANSWER_GROUP, _slow_echo(started, delay=0.05)],
            session=session,
        )
        task = asyncio.create_task(runtime.arun())
        await asyncio.wait_for(started.wait(), 1.0)
        await runtime.ashutdown()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        await backend.aclose()

        backend2, session2 = await _load(db)
        try:
            assert [a.data.text for a in session2.context.list_artifacts(Answer)] == [
                "HELLO"
            ]
            assert [a.data.text for a in session2.context.list_artifacts(Echoed)] == [
                "late"
            ]
        finally:
            await backend2.aclose()

    asyncio.run(scenario())
