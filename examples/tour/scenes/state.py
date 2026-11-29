"""Versions, history, diff and compaction on a small typed artifact."""

from __future__ import annotations

from typing import Annotated, Any, cast

from pydantic import BaseModel
from reactifact import (
    Agent,
    Artifact,
    Binding,
    Budget,
    Consume,
    Context,
    Edit,
    Emit,
    Step,
    When,
)
from reactifact.runtime import Runtime


class Seed(BaseModel):
    text: str


class Draft(BaseModel):
    text: str
    revision: int = 0


class StartDraft(Step):
    reads = (Seed,)
    produces = (Draft,)

    async def run(self, seed: Seed) -> Emit:
        return Emit(Draft(text=seed.text), id="draft:1")


class PolishDraft(Step):
    reads = (Annotated[Draft, When(lambda draft: draft.revision < 2)],)
    produces = (Draft,)

    async def run(self, draft: Artifact[Draft]) -> Edit:
        return Edit(
            draft,
            text=draft.data.text + "!",
            revision=draft.data.revision + 1,
        )


async def run_state() -> dict[str, Any]:
    context = Context()
    context.create(Seed(text="versioned artifacts"), id="seed:1")
    runtime = Runtime(
        context,
        agents=[
            Binding(
                Agent(
                    "state",
                    steps=[StartDraft(), PolishDraft()],
                ),
                consumes=[
                    Consume(Seed),
                    Consume(
                        Draft,
                        condition=lambda artifact: artifact.data.revision < 2,
                    ),
                ],
            )
        ],
        budget=Budget(max_runs=20),
    )
    await runtime.arun()

    draft = context.latest(Draft)
    assert draft is not None
    versions = context.version_history("draft:1")
    historical = context.at(1).get("draft:1")
    diff = context.diff(max(1, context.version - 1), context.version)
    dropped = context.compact(keep_commits=1, keep_versions=1)
    kept = context.version_history("draft:1")

    return {
        "current": draft.data.text,
        "revision": draft.data.revision,
        "versions": [cast(Draft, version.data).revision for version in versions],
        "historical_revision": (
            cast(Draft, historical.data).revision if historical is not None else None
        ),
        "changed": sorted(diff["changed"]),
        "compaction_dropped": dropped,
        "versions_after_compaction": [
            cast(Draft, version.data).revision for version in kept
        ],
    }
