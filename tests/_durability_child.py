"""Child-process entry point for the cross-process durability tests."""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

from reactifact import (
    Artifact,
    Budget,
    Consume,
    Context,
    PendingAction,
    RuntimeResources,
)
from reactifact._group import Group
from reactifact._step import Ensure, step
from reactifact.checkpoints import FileKVBackend, SQLiteKVBackend
from reactifact.runtime import Runtime
from reactifact.session import SessionStore

from tests._durability_app import (
    ANSWER_GROUP,
    ECHO_GROUP,
    MULTI_NOTIFY_GROUP,
    NOTIFY_GROUP,
    Answer,
    Doc,
    Echoed,
    Question,
)


@step(produces=Answer)
async def counted_answer(question: Artifact[Question]) -> Ensure[Answer]:
    counter = Path(os.environ["DURABILITY_COUNTER"])
    with counter.open("a", encoding="utf-8") as handle:
        handle.write("run\n")
    return Ensure(Answer(text=question.data.text.upper()), id=f"answer:{question.id}")


@step(produces=Echoed)
async def crashing_echo(answer: Artifact[Answer]) -> Ensure[Echoed]:
    os._exit(17)


COUNTED_GROUP = Group(
    Group("counted-answerer", steps=[counted_answer]),
    on=[Consume(Question)],
)
CRASHING_ECHO_GROUP = Group(
    Group("crashing-echoer", steps=[crashing_echo]),
    on=[Consume(Answer)],
)


@step(produces=Echoed)
async def slow_echo(answer: Artifact[Answer]) -> Ensure[Echoed]:
    await asyncio.sleep(30)
    return Ensure(Echoed(text=answer.data.text + "!"), id=f"echo:{answer.id}")


SLOW_ECHO_GROUP = Group(
    Group("slow-echoer", steps=[slow_echo]),
    on=[Consume(Answer)],
)


async def open_session(db: str, sid: str):
    backend = (
        FileKVBackend(db)
        if os.environ.get("DURABILITY_BACKEND", "sqlite") == "file"
        else SQLiteKVBackend(db)
    )
    compact = os.environ.get("DURABILITY_COMPACT_EVERY")
    store = (
        SessionStore(backend, compact_every=int(compact))
        if compact is not None
        else SessionStore(backend)
    )
    session = await store.open(sid, resources=RuntimeResources())
    return store, session


def _outbox_dispatcher(log: Path, fail_key: str = ""):
    async def dispatcher(_context: Context, action: Artifact[PendingAction]) -> None:
        key = action.data.idempotency_key
        with log.open("a", encoding="utf-8") as handle:
            handle.write(key + "\n")
        if fail_key and key == fail_key:
            raise RuntimeError(f"send failed for {key}")

    return dispatcher


async def run_child(mode: str, db: str, sid: str) -> None:
    store, session = await open_session(db, sid)
    try:
        if mode == "seed_question":
            session.context.create(Question(text="hello"), id="question:1")
            await session.save()
        elif mode == "seed_doc":
            session.context.create(Doc(text="42"), id="doc:1")
            await session.save()
        elif mode == "resume_full":
            runtime = Runtime(
                session.context,
                groups=[ANSWER_GROUP, ECHO_GROUP],
                session=session,
            )
            await runtime.arun()
        elif mode == "crash_after_save":
            original_save = session.save
            saved = 0

            async def crash_after_save() -> None:
                nonlocal saved
                await original_save()
                saved += 1
                if saved == 1:
                    os._exit(17)

            session.save = crash_after_save  # type: ignore[method-assign]
            runtime = Runtime(
                session.context,
                groups=[ANSWER_GROUP, ECHO_GROUP],
                session=session,
            )
            await runtime.arun()
        elif mode == "crash_before_save":

            async def crash_before_save() -> None:
                os._exit(17)

            session.save = crash_before_save  # type: ignore[method-assign]
            runtime = Runtime(
                session.context,
                groups=[COUNTED_GROUP, ECHO_GROUP],
                session=session,
            )
            await runtime.arun()
        elif mode == "resume_counted":
            runtime = Runtime(
                session.context,
                groups=[COUNTED_GROUP, ECHO_GROUP],
                session=session,
            )
            await runtime.arun()
        elif mode == "crash_mid_turn":
            runtime = Runtime(
                session.context,
                groups=[ANSWER_GROUP, CRASHING_ECHO_GROUP],
                session=session,
                session_save_policy="per_turn",
            )
            await runtime.arun()
        elif mode in {
            "compact_prepare_answer",
            "compact_crash_before",
            "compact_crash_after",
        }:
            if mode == "compact_prepare_answer":
                runtime = Runtime(
                    session.context,
                    groups=[ANSWER_GROUP],
                    session=session,
                )
                # One generation: commit+save the Answer while its emitted event
                # stays pending for the next save/compaction boundary.
                await runtime.arun_once()
            else:
                original_replace = store.backend._replace_snapshot  # type: ignore[attr-defined]

                async def replace_and_crash(key: str, data: dict) -> None:
                    if mode == "compact_crash_before":
                        os._exit(17)
                    await original_replace(key, data)
                    if mode == "compact_crash_after":
                        os._exit(17)

                store.backend._replace_snapshot = replace_and_crash  # type: ignore[attr-defined]
                runtime = Runtime(
                    session.context,
                    groups=[ECHO_GROUP],
                    session=session,
                )
                await runtime.arun()
        elif mode == "outbox_create":
            runtime = Runtime(
                session.context,
                groups=[NOTIFY_GROUP],
                session=session,
            )
            await runtime.arun()
        elif mode == "outbox_create_many":
            runtime = Runtime(
                session.context,
                groups=[MULTI_NOTIFY_GROUP],
                session=session,
            )
            await runtime.arun()
        elif mode in {"outbox_flush", "outbox_run"}:
            log = Path(os.environ["DURABILITY_LOG"])
            dispatcher = _outbox_dispatcher(log)
            runtime = Runtime(
                session.context,
                groups=[NOTIFY_GROUP],
                session=session,
                dispatcher=dispatcher,
            )
            if mode == "outbox_flush":
                count = await runtime.flush_pending_actions()
                print(f"flushed={count}")
            else:
                count = await runtime.arun()
                print(f"runs={count}")
        elif mode in {"outbox_flush_fail", "outbox_run_fail"}:
            log = Path(os.environ["DURABILITY_LOG"])
            fail_key = os.environ["DURABILITY_FAIL_KEY"]

            def on_error(action: Artifact[PendingAction], exc: BaseException) -> None:
                print(f"on_error={action.id}:{exc}")

            runtime = Runtime(
                session.context,
                groups=[NOTIFY_GROUP],
                session=session,
                dispatcher=_outbox_dispatcher(log, fail_key),
                on_dispatch_error=on_error,
            )
            try:
                if mode == "outbox_flush_fail":
                    count = await runtime.flush_pending_actions()
                    print(f"flushed={count}")
                else:
                    count = await runtime.arun()
                    print(f"runs={count}")
            except Exception as exc:
                print(f"dispatch_error={exc}")
        elif mode == "outbox_retry":
            action_id = os.environ.get("DURABILITY_RETRY_ID", "action:order:a")
            action = session.context.retry_action(action_id)
            await session.save()
            status = action.data.status if action is not None else "missing"
            print(f"retried={action_id}:{status}")
        elif mode in {"deadline_progress", "deadline_progress_turn"}:
            policy = "per_commit" if mode == "deadline_progress" else "per_turn"
            deadline = float(os.environ.get("DURABILITY_DEADLINE", "0.25"))
            runtime = Runtime(
                session.context,
                groups=[ANSWER_GROUP, SLOW_ECHO_GROUP],
                session=session,
                budget=Budget(max_seconds=deadline),
                session_save_policy=policy,
            )
            await runtime.arun()
            print(f"outcome={runtime.outcome.value}")
        elif mode == "outbox_crash_after_send":
            log = Path(os.environ["DURABILITY_LOG"])

            async def dispatcher(
                _context: Context, action: Artifact[PendingAction]
            ) -> None:
                with log.open("a", encoding="utf-8") as handle:
                    handle.write(action.data.idempotency_key + "\n")
                os._exit(17)

            runtime = Runtime(
                session.context,
                groups=[NOTIFY_GROUP],
                session=session,
                dispatcher=dispatcher,
            )
            await runtime.flush_pending_actions()
        else:
            raise SystemExit(f"unknown durability child mode: {mode}")
    finally:
        await store.backend.aclose()


def main() -> None:
    if len(sys.argv) != 4:
        raise SystemExit("usage: _durability_child.py MODE DB SESSION_ID")
    asyncio.run(run_child(sys.argv[1], sys.argv[2], sys.argv[3]))


if __name__ == "__main__":
    main()
