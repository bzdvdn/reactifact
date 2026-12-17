"""Optimistic concurrency: a parallel-write conflict, then a merge policy."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel
from reactifact import (
    Artifact,
    ArtifactConflict,
    Context,
    Effects,
    MergeConflict,
    RunConfig,
)
from reactifact.flow._reactive import Flow
from reactifact.flow.nodes import BaseNode


class Note(BaseModel):
    text: str


class Trigger(BaseModel):
    text: str


class Writer(BaseNode):
    produces = (Note,)

    def __init__(self, text: str):
        self.text = text
        super().__init__()

    async def run(
        self,
        trigger: Trigger,
        note: Artifact[Note],
        effects: Effects,
    ) -> None:
        effects.update(
            note,
            expected_version=note.version,
            text=self.text,
        )


def _build_flow() -> Flow:
    flow = Flow(name="conflicts")
    writer_a = Writer("a")
    writer_b = Writer("b")
    flow.node(writer_a, on=Trigger, name="writer-a")
    flow.node(writer_b, on=Trigger, name="writer-b")
    flow.start(writer_a, seed=Trigger).finish(writer_a, answer=Note)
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
    return {
        "conflict_raised": conflict_raised,
        "conflict_actual": conflict_actual,
        "artifact_after": context.get("note:1").data.text,  # type: ignore[union-attr]
        "merge_conflict": merge_conflict,
        "merged": merged.data.text if merged is not None else None,
    }
