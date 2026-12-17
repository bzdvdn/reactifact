"""Versions, history, diff and compaction on a small typed artifact."""

from __future__ import annotations

from typing import Any, cast

from pydantic import BaseModel
from reactifact import Artifact, Budget, Context, Flow


class Seed(BaseModel):
    text: str


class Draft(BaseModel):
    text: str
    revision: int = 0


async def start_draft(seed: Seed) -> Artifact[Draft]:
    return Artifact(Draft(text=seed.text), id="draft:1")


async def polish_draft(draft: Artifact[Draft]) -> Artifact[Draft]:
    return Artifact(
        draft.data.model_copy(
            update={
                "text": draft.data.text + "!",
                "revision": draft.data.revision + 1,
            }
        ),
        id=draft.id,
    )


flow = Flow(name="state", allow_cycles=[Draft])
_seed = flow.input(Seed)
_start = flow.node(
    start_draft,
    inputs={"seed": _seed},
    name="state-start",
    provenance=None,
)
_polish = flow.node(
    polish_draft,
    inputs={"draft": _start.created.changed.where(lambda draft: draft.revision < 2)},
    name="state-polish",
    provenance=None,
)
flow.output(_polish)

FLOW = flow


async def run_state() -> dict[str, Any]:
    context = Context()
    context.create(Seed(text="versioned artifacts"), id="seed:1")
    app = FLOW.compile(budget=Budget(max_runs=20), validate=False)
    await app.runtime(context).arun()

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
