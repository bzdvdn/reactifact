"""Optimistic concurrency: a parallel-write conflict, then a merge policy."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from pydantic import BaseModel
from reactifact import (
    Artifact,
    ArtifactConflict,
    Context,
    Flow,
    MergeConflict,
    RunConfig,
    Updated,
)


class Note(BaseModel):
    text: str


class Trigger(BaseModel):
    text: str


def _writer(
    text: str,
) -> Callable[[Trigger, Artifact[Note] | None], Awaitable[Updated[Note] | None]]:
    async def write(
        signal: Trigger,
        note: Artifact[Note] | None,
    ) -> Updated[Note] | None:
        if note is None:
            return None
        return Updated(
            Note(text=text),
            id=note.id,
            expected_version=note.version,
        )

    write.__name__ = f"writer_{text}"
    return write


def _build_flow() -> Flow:
    flow = Flow(name="conflicts")
    trigger = flow.input(Trigger)
    note = flow.input(Note)
    writer_a = flow.node(
        _writer("a"),
        inputs={"signal": trigger, "note": note.readonly()},
        name="writer-a",
    )
    flow.node(
        _writer("b"),
        inputs={"signal": trigger, "note": note.readonly()},
        name="writer-b",
    )
    flow.output(writer_a)
    return flow


async def run_conflicts() -> dict[str, Any]:
    context = Context()
    context.create(Note(text="base"), id="note:1")
    context.create(Trigger(text="go"), id="trigger:1")
    flow = _build_flow()
    app = flow.compile(
        config=RunConfig(max_concurrency=2),
        validate=False,
    )
    runtime = app.runtime(context)

    conflict_raised = False
    conflict_actual = None
    try:
        await runtime.arun()
    except ArtifactConflict as exc:
        conflict_raised = True
        conflict_actual = exc.actual

    base = Context()
    base.create(Note(text="base"), id="note:1")
    left = base.branch(name="left")
    right = base.branch(name="right")
    left.update("note:1", Note(text="left"))
    right.update("note:1", Note(text="right"))

    merge_conflict = False
    try:
        left.merge(right)
    except MergeConflict:
        merge_conflict = True

    left.merge(
        right,
        policies={Note: lambda a, b: Note(text=f"{a.text}+{b.text}")},
    )
    merged = left.get("note:1")
    artifact = context.get("note:1")
    return {
        "conflict_raised": conflict_raised,
        "conflict_actual": conflict_actual,
        "artifact_after": artifact.data.text if artifact is not None else None,
        "merge_conflict": merge_conflict,
        "merged": merged.data.text if merged is not None else None,
    }
