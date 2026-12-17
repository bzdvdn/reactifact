"""Versions, history, diff and compaction on a small typed artifact."""

from __future__ import annotations

from typing import Annotated, Any, cast

from pydantic import BaseModel
from reactifact import Artifact, Budget, Context
from reactifact._step import Select
from reactifact.flow._reactive import Flow
from reactifact.flow.nodes import BaseNode


class Seed(BaseModel):
    text: str


class Draft(BaseModel):
    text: str
    revision: int = 0


async def start_draft(seed: Seed) -> Artifact[Draft]:
    return Artifact(Draft(text=seed.text), id="draft:1")


async def polish_draft(
    draft: Annotated[
        Artifact[Draft], Select[Draft].when(lambda a: a.data.revision < 2)
    ],
) -> Artifact[Draft]:
    return Artifact(
        draft.data.model_copy(
            update={
                "text": draft.data.text + "!",
                "revision": draft.data.revision + 1,
            }
        ),
        id=draft.id,
    )


_START = BaseNode.from_callable(start_draft, provenance=None)
_POLISH = BaseNode.from_callable(polish_draft, provenance=None)

FLOW = Flow(name="state", allow_cycles=[Draft])
FLOW.node_group(
    [_START, _POLISH],
    on=[Seed, Select[Draft].when(lambda a: a.data.revision < 2)],
    name="state",
)
FLOW.start(_START).finish(_POLISH)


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
