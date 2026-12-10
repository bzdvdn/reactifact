"""Typed DI for `ResourceKey` values: `Annotated[T, FromKey(KEY)]`."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Annotated

import pytest
from pydantic import BaseModel
from reactifact import (
    Context,
    FromKey,
    Pipeline,
    ResourceKey,
    RuntimeResources,
    Step,
    tool,
)
from reactifact.runtime import Runtime
from reactifact.tools import execute_tool


class Query(BaseModel):
    text: str


class Result(BaseModel):
    text: str


class Settings(BaseModel):
    prefix: str


PRIMARY = ResourceKey[str]("primary")
PROVIDERS = ResourceKey[list[str]]("providers")
FORMAT = ResourceKey[Callable[[str], str]]("format")
SETTINGS = ResourceKey[Settings]("settings")
MISSING = ResourceKey[str]("missing")

Primary = Annotated[str, FromKey(PRIMARY)]
Providers = Annotated[list[str], FromKey(PROVIDERS)]
Formatter = Annotated[Callable[[str], str], FromKey(FORMAT)]
Config = Annotated[Settings, FromKey(SETTINGS)]
OptionalMissing = Annotated[str | None, FromKey(MISSING)]


class Build(Step):
    produces = (Result,)
    select = (Query,)

    async def run(
        self,
        query: Query,
        resources: RuntimeResources,
        primary: Primary,
        providers: Providers,
        formatter: Formatter,
        config: Config,
    ) -> Result:
        body = formatter(",".join(providers) + primary + query.text)
        return Result(text=f"{config.prefix}:{body}:{resources.require(PRIMARY)}")


def _resources() -> RuntimeResources:
    resources = RuntimeResources()
    resources.register(PRIMARY, "primary")
    resources.register(PROVIDERS, ["a", "b"])
    resources.register(FORMAT, lambda value: f"[{value}]")
    resources.register(SETTINGS, Settings(prefix="cfg"))
    return resources


def test_from_key_injects_values_with_no_convenient_type():
    context = Context(resources=_resources())
    context.create(Query(text="q"))

    asyncio.run(Runtime(context, steps=[Build()]).arun())

    result = context.latest(Result)
    assert result is not None
    assert result.data.text == "cfg:[a,bprimaryq]:primary"


def test_from_key_params_are_not_artifact_inputs():
    step = Build()
    assert [spec.artifact_type for spec in step.wake_specs() or ()] == [Query]

    pipeline = Pipeline(seed_type=Query, answer_type=Result)
    pipeline.on([Query], step)
    assert pipeline.validate().ok


def test_from_key_optional_missing_returns_none():
    seen: list[str | None] = []

    class OptionalBuild(Step):
        produces = (Result,)
        select = (Query,)

        async def run(self, query: Query, value: OptionalMissing) -> Result:
            seen.append(value)
            return Result(text=query.text)

    context = Context(resources=RuntimeResources())
    context.create(Query(text="q"))
    asyncio.run(Runtime(context, steps=[OptionalBuild()]).arun())

    assert seen == [None]


def test_from_key_required_missing_is_loud():
    class RequiredBuild(Step):
        produces = (Result,)
        select = (Query,)

        async def run(self, query: Query, value: Primary) -> Result:
            return Result(text=value + query.text)

    context = Context(resources=RuntimeResources())
    context.create(Query(text="q"))
    with pytest.raises(LookupError, match="primary"):
        asyncio.run(Runtime(context, steps=[RequiredBuild()]).arun())


def test_tool_from_key_is_excluded_from_schema_and_injected():
    @tool
    async def echo(
        text: str,
        suffix: Annotated[str, FromKey(PRIMARY)],
    ) -> str:
        """Echo text with a keyed suffix."""
        return text + suffix

    assert set(echo.args_model.model_fields) == {"text"}
    result = asyncio.run(execute_tool(echo, {"text": "x"}, resources=_resources()))
    assert result.text == "xprimary"


class BareBuild(Step):
    produces = (Result,)
    select = (Query,)

    async def run(self, query: Query, primary: Annotated[str, PRIMARY]) -> Result:
        return Result(text=primary + query.text)


def test_resource_key_metadata_is_the_marker():
    context = Context(resources=_resources())
    context.create(Query(text="q"))

    asyncio.run(Runtime(context, steps=[BareBuild()]).arun())

    result = context.latest(Result)
    assert result is not None
    assert result.data.text == "primaryq"


def test_bare_resource_key_is_excluded_from_a_tool_schema():
    @tool
    async def echo(
        text: str,
        suffix: Annotated[str, PRIMARY],
    ) -> str:
        """Echo text with a keyed suffix."""
        return text + suffix

    assert set(echo.args_model.model_fields) == {"text"}
    result = asyncio.run(execute_tool(echo, {"text": "x"}, resources=_resources()))
    assert result.text == "xprimary"
