"""`NewType` resource keys: type-level keys resolved from RuntimeResources."""

from __future__ import annotations

import asyncio
from typing import NewType

import pytest
from pydantic import BaseModel
from reactifact import Context, Injected, RuntimeResources, tool
from reactifact._step import Step
from reactifact._step.resolve import MissingResourceError
from reactifact.runtime import Runtime
from reactifact.tools import execute_tool


class Question(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


Providers = NewType("Providers", list[str])
ArchiveProviders = NewType("ArchiveProviders", list[str])


class UsesBareProviders(Step):
    produces = (Answer,)
    select = (Question,)

    async def run(self, providers: Providers) -> Answer:
        return Answer(text=",".join(providers))


class UsesOptionalProviders(Step):
    produces = (Answer,)
    select = (Question,)

    async def run(self, providers: Providers | None = None) -> Answer:
        return Answer(text=",".join(providers or []) or "none")


class UsesInjectedProviders(Step):
    produces = (Answer,)
    select = (Question,)

    async def run(self, providers: Injected[Providers]) -> Answer:
        return Answer(text=",".join(providers))


class UsesInnerOptionalInjectedProviders(Step):
    produces = (Answer,)
    select = (Question,)

    async def run(self, providers: Injected[Providers | None] = None) -> Answer:
        return Answer(text=",".join(providers or []) or "none")


class UsesTwoBrands(Step):
    produces = (Answer,)
    select = (Question,)

    async def run(
        self,
        providers: Injected[Providers],
        archive: Injected[ArchiveProviders],
    ) -> Answer:
        return Answer(text=f"{','.join(providers)}|{','.join(archive)}")


def _context(registrations: dict[object, object] | None = None) -> Context:
    resources = RuntimeResources()
    for key, value in (registrations or {}).items():
        resources.register(key, value)  # type: ignore[arg-type]
    context = Context(resources=resources)
    context.create(Question(text="q"))
    return context


def _answer(context: Context) -> str:
    answer = context.latest(Answer)
    assert answer is not None
    return answer.data.text


def test_bare_newtype_is_resolved_from_resources() -> None:
    context = _context({Providers: ["a", "b"]})

    asyncio.run(Runtime(context, steps=[UsesBareProviders()]).arun())

    assert _answer(context) == "a,b"


def test_optional_newtype_without_registration_is_none() -> None:
    context = _context()

    asyncio.run(Runtime(context, steps=[UsesOptionalProviders()]).arun())

    assert _answer(context) == "none"


def test_required_newtype_without_registration_fails_loudly() -> None:
    context = _context()

    with pytest.raises(MissingResourceError, match="Providers"):
        asyncio.run(Runtime(context, steps=[UsesBareProviders()]).arun())


def test_injected_newtype_is_resolved() -> None:
    context = _context({Providers: ["a", "b"]})

    asyncio.run(Runtime(context, steps=[UsesInjectedProviders()]).arun())

    assert _answer(context) == "a,b"


def test_inner_optional_injected_newtype_is_resolved_or_none() -> None:
    context = _context({Providers: ["a", "b"]})
    asyncio.run(Runtime(context, steps=[UsesInnerOptionalInjectedProviders()]).arun())
    assert _answer(context) == "a,b"

    missing = _context()
    asyncio.run(Runtime(missing, steps=[UsesInnerOptionalInjectedProviders()]).arun())
    assert _answer(missing) == "none"


def test_two_newtypes_over_the_same_payload_do_not_collide() -> None:
    context = _context({Providers: ["a", "b"], ArchiveProviders: ["old"]})

    asyncio.run(Runtime(context, steps=[UsesTwoBrands()]).arun())

    assert _answer(context) == "a,b|old"


@tool(name="branded")
async def branded_tool(providers: Injected[Providers]) -> str:
    return ",".join(providers)


def test_injected_newtype_stays_out_of_the_tool_schema() -> None:
    resources = RuntimeResources()
    resources.register(Providers, ["a", "b"])

    output = asyncio.run(execute_tool(branded_tool, {}, resources=resources))

    assert output.text == "a,b"
    assert "providers" not in branded_tool.schema["properties"]


@tool(name="bare_brand")
async def bare_brand_tool(providers: Providers) -> str:
    return ",".join(providers)


def test_bare_newtype_in_a_tool_remains_a_model_argument() -> None:
    """A NewType over data is still data unless marked `Injected`."""

    assert "providers" in bare_brand_tool.schema["properties"]

    output = asyncio.run(execute_tool(bare_brand_tool, {"providers": ["a", "b"]}))
    assert output.text == "a,b"
