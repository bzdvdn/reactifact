"""Typed DI for keyed resources: two `TokenBudget`s, a list and a callable.

`ResourceKey` is not a type, so a step cannot ask for it by annotation alone.
Put it in `Annotated[T, KEY]` — the explicit bridge between
`RuntimeResources.register(KEY, ...)` and a typed `run()` parameter:

    primary: Annotated[TokenBudget, PRIMARY_BUDGET]
    providers: Annotated[list[DocProvider], DOCUMENT_PROVIDERS]

Type-based injection stays the default (`clock: Clock`); use a keyed annotation
only when the key matters — the same class registered twice, or a value with no
useful injectable type (`list[...]`, `Callable`, a scalar).
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated, Any, Protocol

from pydantic import BaseModel
from reactifact import Context, ResourceKey, RuntimeResources
from reactifact.flow.legacy import Flow
from reactifact.flow.nodes import BaseNode

#: Two budgets of the same runtime class: only the key disambiguates them.
PRIMARY_BUDGET = ResourceKey["TokenBudget"]("primary_budget")
ARCHIVE_BUDGET = ResourceKey["TokenBudget"]("archive_budget")
#: A list has no useful injectable type of its own.
DOCUMENT_PROVIDERS = ResourceKey[list["DocProvider"]]("document_providers")
#: Neither does a callable.
BRIEF_FORMAT = ResourceKey[Callable[[str, str], str]]("brief_format")


class Ticket(BaseModel):
    topic: str


class Brief(BaseModel):
    text: str


@dataclass(frozen=True)
class TokenBudget:
    """One budget instance; the key decides whether it is primary or archive."""

    name: str
    limit: int

    def spend(self, amount: int) -> str:
        return f"{self.name}:{amount}/{self.limit}"


class DocProvider(Protocol):
    """A collaborator shape; the concrete implementation is an app detail."""

    def fetch(self, topic: str) -> str: ...


@dataclass(frozen=True)
class StaticProvider:
    label: str
    text: str

    def fetch(self, topic: str) -> str:
        return f"{self.label}:{self.text} ({topic})"


class Clock:
    """An ordinary type-based resource: no key needed."""

    def now(self) -> str:
        return "09:41"


#: Reusable aliases keep the signature readable without hiding the key.
PrimaryBudget = Annotated[TokenBudget, PRIMARY_BUDGET]
ArchiveBudget = Annotated[TokenBudget, ARCHIVE_BUDGET]
Providers = Annotated[list[DocProvider], DOCUMENT_PROVIDERS]
BriefFormat = Annotated[Callable[[str, str], str], BRIEF_FORMAT]


class BuildBrief(BaseNode):
    async def run(
        self,
        ticket: Ticket,
        clock: Clock,
        primary: PrimaryBudget,
        archive: ArchiveBudget,
        providers: Providers,
        format_brief: BriefFormat,
    ) -> Brief:
        docs = " + ".join(provider.fetch(ticket.topic) for provider in providers)
        text = format_brief(primary.spend(len(docs)), docs)
        return Brief(text=f"{clock.now()} {text} [{archive.spend(len(providers))}]")


FLOW = Flow(name="brief")
_BUILD_BRIEF = BuildBrief()
FLOW.node(_BUILD_BRIEF, name="brief")
FLOW.start(_BUILD_BRIEF).finish(_BUILD_BRIEF)


def build_resources() -> RuntimeResources:
    resources = RuntimeResources()
    resources.register(PRIMARY_BUDGET, TokenBudget("primary", 1000))
    resources.register(ARCHIVE_BUDGET, TokenBudget("archive", 50))
    providers: list[DocProvider] = [
        StaticProvider("runbook", "restart the worker"),
        StaticProvider("postmortem", "OOMKilled after the batch job"),
    ]
    resources.register(DOCUMENT_PROVIDERS, providers)
    resources.register(
        BRIEF_FORMAT,
        lambda budget, docs: f"{budget} => {docs}",
    )
    resources.register(Clock, Clock())
    return resources


async def run_keyed_resources() -> dict[str, Any]:
    ctx = Context(resources=build_resources())
    ctx.create(Ticket(topic="worker restart"))
    app = FLOW.compile(validate=False)
    await app.runtime(ctx).arun()
    brief = ctx.latest(Brief)
    assert brief is not None
    return {"text": brief.data.text}


def main() -> dict[str, Any]:
    return asyncio.run(run_keyed_resources())


__all__ = [
    "ARCHIVE_BUDGET",
    "BRIEF_FORMAT",
    "Brief",
    "BuildBrief",
    "Clock",
    "DOCUMENT_PROVIDERS",
    "DocProvider",
    "PRIMARY_BUDGET",
    "StaticProvider",
    "Ticket",
    "TokenBudget",
    "build_resources",
    "main",
    "run_keyed_resources",
]
