"""Cross-process crash/restart and persisted-outbox conformance tests."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from pathlib import Path

import pytest
from reactifact import PendingAction, RuntimeResources
from reactifact.checkpoints import FileKVBackend, SQLiteKVBackend
from reactifact.session import SessionStore

from tests._durability_app import Answer, Echoed, Question

ROOT = Path(__file__).resolve().parents[1]
BACKENDS = ["sqlite", "file"]


def _db_path(tmp_path: Path, backend: str) -> Path:
    return tmp_path / ("sessions" if backend == "file" else "sessions.sqlite3")


def _child(
    mode: str,
    db: Path,
    session_id: str,
    *,
    backend: str = "sqlite",
    env: dict[str, str] | None = None,
    expect: int = 0,
) -> subprocess.CompletedProcess[str]:
    child_env = os.environ.copy()
    child_env["DURABILITY_BACKEND"] = backend
    if env:
        child_env.update(env)
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "tests._durability_child",
            mode,
            str(db),
            session_id,
        ],
        cwd=ROOT,
        env=child_env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == expect, (result.stdout, result.stderr)
    return result


async def _inspect(db: Path, session_id: str, *, backend: str = "sqlite"):
    kv = FileKVBackend(str(db)) if backend == "file" else SQLiteKVBackend(str(db))
    try:
        store = SessionStore(kv)
        return await store.open(session_id, resources=RuntimeResources())
    finally:
        await kv.aclose()


@pytest.mark.parametrize("backend", BACKENDS)
def test_pending_event_survives_real_process_restart(
    tmp_path: Path, backend: str
) -> None:
    db = _db_path(tmp_path, backend)
    _child("seed_question", db, "s1", backend=backend)

    seeded = asyncio.run(_inspect(db, "s1", backend=backend))
    assert seeded.context.list_artifacts(Question)
    assert len(seeded.context.pending_events()) == 1

    _child("resume_full", db, "s1", backend=backend)

    resumed = asyncio.run(_inspect(db, "s1", backend=backend))
    answers = resumed.context.list_artifacts(Answer)
    echoed = resumed.context.list_artifacts(Echoed)
    assert [answer.data.text for answer in answers] == ["HELLO"]
    assert [item.data.text for item in echoed] == ["HELLO!"]


@pytest.mark.parametrize("backend", BACKENDS)
def test_crash_after_saved_generation_keeps_the_next_trigger(
    tmp_path: Path, backend: str
) -> None:
    db = _db_path(tmp_path, backend)
    _child("seed_question", db, "s1", backend=backend)

    _child("crash_after_save", db, "s1", backend=backend, expect=17)

    after_crash = asyncio.run(_inspect(db, "s1", backend=backend))
    answers = after_crash.context.list_artifacts(Answer)
    echoed = after_crash.context.list_artifacts(Echoed)
    assert [answer.data.text for answer in answers] == ["HELLO"]
    assert echoed == []
    assert any(
        event.artifact_type is Answer for event in after_crash.context.pending_events()
    )

    _child("resume_full", db, "s1", backend=backend)

    resumed = asyncio.run(_inspect(db, "s1", backend=backend))
    assert [answer.data.text for answer in resumed.context.list_artifacts(Answer)] == [
        "HELLO"
    ]
    assert [item.data.text for item in resumed.context.list_artifacts(Echoed)] == [
        "HELLO!"
    ]


@pytest.mark.parametrize("backend", BACKENDS)
def test_crash_before_save_reruns_at_least_once_but_stable_id_is_unique(
    tmp_path: Path, backend: str
) -> None:
    db = _db_path(tmp_path, backend)
    counter = tmp_path / "runs.log"
    _child("seed_question", db, "s1", backend=backend)

    _child(
        "crash_before_save",
        db,
        "s1",
        backend=backend,
        env={"DURABILITY_COUNTER": str(counter)},
        expect=17,
    )
    assert counter.read_text().splitlines() == ["run"]

    after_crash = asyncio.run(_inspect(db, "s1", backend=backend))
    assert after_crash.context.list_artifacts(Answer) == []
    assert any(
        event.artifact_type is Question
        for event in after_crash.context.pending_events()
    )

    _child(
        "resume_counted",
        db,
        "s1",
        backend=backend,
        env={"DURABILITY_COUNTER": str(counter)},
    )
    assert counter.read_text().splitlines() == ["run", "run"]

    resumed = asyncio.run(_inspect(db, "s1", backend=backend))
    assert [answer.data.text for answer in resumed.context.list_artifacts(Answer)] == [
        "HELLO"
    ]
    assert [item.data.text for item in resumed.context.list_artifacts(Echoed)] == [
        "HELLO!"
    ]


@pytest.mark.parametrize("backend", BACKENDS)
def test_per_turn_crash_mid_turn_rolls_back_and_replays_cleanly(
    tmp_path: Path, backend: str
) -> None:
    db = _db_path(tmp_path, backend)
    _child("seed_question", db, "s1", backend=backend)

    _child("crash_mid_turn", db, "s1", backend=backend, expect=17)

    after_crash = asyncio.run(_inspect(db, "s1", backend=backend))
    assert after_crash.context.list_artifacts(Answer) == []
    assert after_crash.context.list_artifacts(Echoed) == []
    assert any(
        event.artifact_type is Question
        for event in after_crash.context.pending_events()
    )

    _child("resume_full", db, "s1", backend=backend)

    resumed = asyncio.run(_inspect(db, "s1", backend=backend))
    assert [answer.data.text for answer in resumed.context.list_artifacts(Answer)] == [
        "HELLO"
    ]
    assert [item.data.text for item in resumed.context.list_artifacts(Echoed)] == [
        "HELLO!"
    ]


@pytest.mark.parametrize("backend", BACKENDS)
def test_persisted_outbox_survives_restart_and_flushes_once(
    tmp_path: Path, backend: str
) -> None:
    db = _db_path(tmp_path, backend)
    log = tmp_path / "sent.log"
    _child("seed_doc", db, "s1", backend=backend)
    _child("outbox_create", db, "s1", backend=backend)

    before = asyncio.run(_inspect(db, "s1", backend=backend))
    actions = before.context.list_artifacts(PendingAction)
    assert len(actions) == 1
    assert actions[0].data.status == "pending"
    assert actions[0].data.idempotency_key == "order:42"
    assert not log.exists()

    first = _child(
        "outbox_flush",
        db,
        "s1",
        backend=backend,
        env={"DURABILITY_LOG": str(log)},
    )
    assert "flushed=1" in first.stdout
    assert log.read_text().splitlines() == ["order:42"]

    second = _child(
        "outbox_flush",
        db,
        "s1",
        backend=backend,
        env={"DURABILITY_LOG": str(log)},
    )
    assert "flushed=0" in second.stdout
    assert log.read_text().splitlines() == ["order:42"]

    after = asyncio.run(_inspect(db, "s1", backend=backend))
    action = after.context.get("action:order:42")
    assert action is not None
    assert action.data.status == "dispatched"


@pytest.mark.parametrize("backend", BACKENDS)
def test_outbox_crash_after_send_retries_with_the_same_idempotency_key(
    tmp_path: Path, backend: str
) -> None:
    db = _db_path(tmp_path, backend)
    log = tmp_path / "sent.log"
    _child("seed_doc", db, "s1", backend=backend)
    _child("outbox_create", db, "s1", backend=backend)

    _child(
        "outbox_crash_after_send",
        db,
        "s1",
        backend=backend,
        env={"DURABILITY_LOG": str(log)},
        expect=17,
    )
    assert log.read_text().splitlines() == ["order:42"]

    after_crash = asyncio.run(_inspect(db, "s1", backend=backend))
    action = after_crash.context.get("action:order:42")
    assert action is not None
    assert action.data.status == "pending"

    _child(
        "outbox_flush",
        db,
        "s1",
        backend=backend,
        env={"DURABILITY_LOG": str(log)},
    )
    # The at-least-once window is visible: the same intent is sent again, with
    # the same idempotency key the external system must deduplicate on.
    assert log.read_text().splitlines() == ["order:42", "order:42"]

    after = asyncio.run(_inspect(db, "s1", backend=backend))
    action = after.context.get("action:order:42")
    assert action is not None
    assert action.data.status == "dispatched"


@pytest.mark.parametrize("backend", BACKENDS)
def test_persisted_outbox_is_drained_by_a_restarted_arun(
    tmp_path: Path, backend: str
) -> None:
    db = _db_path(tmp_path, backend)
    log = tmp_path / "sent.log"
    _child("seed_doc", db, "s1", backend=backend)
    _child("outbox_create", db, "s1", backend=backend)

    result = _child(
        "outbox_run",
        db,
        "s1",
        backend=backend,
        env={"DURABILITY_LOG": str(log)},
    )
    assert "runs=0" in result.stdout
    assert log.read_text().splitlines() == ["order:42"]

    after = asyncio.run(_inspect(db, "s1", backend=backend))
    action = after.context.get("action:order:42")
    assert action is not None
    assert action.data.status == "dispatched"


def test_compaction_crash_at_snapshot_replace_boundary_is_consistent(
    tmp_path: Path,
) -> None:
    db = tmp_path / "sessions.sqlite3"
    _child("seed_question", db, "s1")
    _child("compact_prepare_answer", db, "s1")

    before = asyncio.run(_inspect(db, "s1"))
    assert [a.data.text for a in before.context.list_artifacts(Answer)] == ["HELLO"]
    assert any(
        event.artifact_type is Answer for event in before.context.pending_events()
    )

    # Crash before the atomic snapshot+log replacement: the previous snapshot
    # plus its append log remains intact and replays to the same state.
    _child(
        "compact_crash_before",
        db,
        "s1",
        env={"DURABILITY_COMPACT_EVERY": "2"},
        expect=17,
    )
    survived_before = asyncio.run(_inspect(db, "s1"))
    assert [a.data.text for a in survived_before.context.list_artifacts(Answer)] == [
        "HELLO"
    ]
    assert survived_before.context.list_artifacts(Echoed) == []
    assert any(
        event.artifact_type is Answer
        for event in survived_before.context.pending_events()
    )

    _child("resume_full", db, "s1")
    resumed = asyncio.run(_inspect(db, "s1"))
    assert [a.data.text for a in resumed.context.list_artifacts(Answer)] == ["HELLO"]
    assert [a.data.text for a in resumed.context.list_artifacts(Echoed)] == ["HELLO!"]

    # Crash immediately after the replacement committed but before the caller
    # marked it persisted: the new snapshot alone is complete (no stale log
    # entries remain to replay on top of it).
    _child("seed_question", db, "s2")
    _child("compact_prepare_answer", db, "s2")
    _child(
        "compact_crash_after",
        db,
        "s2",
        env={"DURABILITY_COMPACT_EVERY": "2"},
        expect=17,
    )
    survived_after = asyncio.run(_inspect(db, "s2"))
    assert [a.data.text for a in survived_after.context.list_artifacts(Answer)] == [
        "HELLO"
    ]
    assert [a.data.text for a in survived_after.context.list_artifacts(Echoed)] == [
        "HELLO!"
    ]
    assert not any(
        event.artifact_type is Answer
        for event in survived_after.context.pending_events()
    )


def test_outbox_failure_and_retry_survive_restart(tmp_path: Path) -> None:
    db = tmp_path / "sessions.sqlite3"
    log = tmp_path / "sent.log"
    _child("seed_doc", db, "s1")
    _child("outbox_create_many", db, "s1")

    created = asyncio.run(_inspect(db, "s1"))
    actions = created.context.list_artifacts(PendingAction)
    assert [action.id for action in actions] == [
        "action:order:a",
        "action:order:b",
        "action:order:c",
    ]
    assert all(action.data.status == "pending" for action in actions)

    failed = _child(
        "outbox_flush_fail",
        db,
        "s1",
        env={
            "DURABILITY_LOG": str(log),
            "DURABILITY_FAIL_KEY": "order:a",
        },
    )
    assert "dispatch_error=send failed for order:a" in failed.stdout
    assert "on_error=action:order:a" in failed.stdout
    assert log.read_text().splitlines() == ["order:a"]

    after_fail = asyncio.run(_inspect(db, "s1"))
    action_a = after_fail.context.get("action:order:a")
    action_b = after_fail.context.get("action:order:b")
    action_c = after_fail.context.get("action:order:c")
    assert action_a is not None and action_a.data.status == "failed"
    assert action_a.data.attempts == 1
    assert action_a.data.error is not None and "order:a" in action_a.data.error
    assert action_b is not None and action_b.data.status == "pending"
    assert action_c is not None and action_c.data.status == "pending"

    retried = _child(
        "outbox_retry",
        db,
        "s1",
        env={"DURABILITY_RETRY_ID": "action:order:a"},
    )
    assert "retried=action:order:a:pending" in retried.stdout
    after_retry = asyncio.run(_inspect(db, "s1"))
    rearmed = after_retry.context.get("action:order:a")
    assert rearmed is not None
    assert rearmed.data.status == "pending"
    assert rearmed.data.attempts == 0
    assert rearmed.data.error is None

    flushed = _child(
        "outbox_flush",
        db,
        "s1",
        env={"DURABILITY_LOG": str(log)},
    )
    assert "flushed=3" in flushed.stdout
    # Retrying the failed intent sends the same idempotency key again; the
    # external receiver must deduplicate on it.
    assert log.read_text().splitlines() == [
        "order:a",
        "order:a",
        "order:b",
        "order:c",
    ]
    after_flush = asyncio.run(_inspect(db, "s1"))
    assert all(
        action.data.status == "dispatched"
        for action in after_flush.context.list_artifacts(PendingAction)
    )
    again = _child(
        "outbox_flush",
        db,
        "s1",
        env={"DURABILITY_LOG": str(log)},
    )
    assert "flushed=0" in again.stdout
    assert log.read_text().splitlines() == [
        "order:a",
        "order:a",
        "order:b",
        "order:c",
    ]


def test_arun_outbox_failure_persists_failed_status(tmp_path: Path) -> None:
    db = tmp_path / "sessions.sqlite3"
    log = tmp_path / "sent.log"
    _child("seed_doc", db, "s1")
    _child("outbox_create", db, "s1")

    failed = _child(
        "outbox_run_fail",
        db,
        "s1",
        env={
            "DURABILITY_LOG": str(log),
            "DURABILITY_FAIL_KEY": "order:42",
        },
    )
    assert "dispatch_error=send failed for order:42" in failed.stdout
    assert "on_error=action:order:42" in failed.stdout

    after_fail = asyncio.run(_inspect(db, "s1"))
    action = after_fail.context.get("action:order:42")
    assert action is not None
    assert action.data.status == "failed"
    assert action.data.attempts == 1

    _child(
        "outbox_retry",
        db,
        "s1",
        env={"DURABILITY_RETRY_ID": "action:order:42"},
    )
    _child("outbox_flush", db, "s1", env={"DURABILITY_LOG": str(log)})
    assert log.read_text().splitlines() == ["order:42", "order:42"]
    after = asyncio.run(_inspect(db, "s1"))
    action = after.context.get("action:order:42")
    assert action is not None and action.data.status == "dispatched"


@pytest.mark.parametrize("mode", ["deadline_progress", "deadline_progress_turn"])
def test_deadline_mid_turn_preserves_committed_progress_for_resume(
    tmp_path: Path, mode: str
) -> None:
    db = tmp_path / "sessions.sqlite3"
    _child("seed_question", db, "s1")

    result = _child(
        mode,
        db,
        "s1",
        env={"DURABILITY_DEADLINE": "0.25"},
    )
    assert "outcome=budget_time_exceeded" in result.stdout

    after = asyncio.run(_inspect(db, "s1"))
    assert [a.data.text for a in after.context.list_artifacts(Answer)] == ["HELLO"]
    assert after.context.list_artifacts(Echoed) == []
    assert any(
        event.artifact_type is Answer for event in after.context.pending_events()
    )

    _child("resume_full", db, "s1")
    resumed = asyncio.run(_inspect(db, "s1"))
    assert [a.data.text for a in resumed.context.list_artifacts(Answer)] == ["HELLO"]
    assert [a.data.text for a in resumed.context.list_artifacts(Echoed)] == ["HELLO!"]
