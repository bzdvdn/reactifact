"""Required services fail loudly; optional services return None."""

from __future__ import annotations

import asyncio

import pytest
from pydantic import BaseModel
from reactifact import Context, Injected, RuntimeResources
from reactifact._step import Step
from reactifact._step.resolve import MissingResourceError
from reactifact.providers import FakeLLM, LLMProvider
from reactifact.runtime import Runtime


class Question(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


class Settings(BaseModel):
    prefix: str = ""


class UsesLLM(Step):
    produces = (Answer,)
    select = (Question,)

    async def run(self, question: Question, llm: LLMProvider) -> Answer:
        return Answer(text=type(llm).__name__)


class UsesOptionalLLM(Step):
    produces = (Answer,)
    select = (Question,)

    async def run(self, question: Question, llm: LLMProvider | None) -> Answer:
        return Answer(text=type(llm).__name__ if llm is not None else "none")


class UsesOptionalSettings(Step):
    produces = (Answer,)
    select = (Question,)

    async def run(self, question: Question, settings: Settings | None) -> Answer:
        return Answer(text=(settings.prefix if settings else "no-settings"))


class UsesInjectedSettings(Step):
    produces = (Answer,)
    select = (Question,)

    async def run(self, settings: Injected[Settings]) -> Answer:
        return Answer(text=settings.prefix or "injected")


class UsesBareSettings(Step):
    produces = (Answer,)
    select = (Question,)

    async def run(self, settings: Settings) -> Answer:
        return Answer(text=settings.prefix or "bare")


class UsesOuterOptionalInjectedSettings(Step):
    produces = (Answer,)
    select = (Question,)

    async def run(self, settings: Injected[Settings] | None = None) -> Answer:
        return Answer(text=settings.prefix if settings is not None else "none")


def _context(llm: LLMProvider | None = None) -> Context:
    context = Context(resources=RuntimeResources(llm=llm))
    context.create(Question(text="q"))
    return context


def test_plain_provider_is_injected_when_configured():
    context = _context(FakeLLM("unused"))

    asyncio.run(Runtime(context, steps=[UsesLLM()]).arun())

    answer = context.latest(Answer)
    assert answer is not None
    assert answer.data.text == "FakeLLM"


def test_plain_provider_missing_fails_loudly_not_as_a_trigger():
    context = _context()

    with pytest.raises(MissingResourceError, match="LLMProvider"):
        asyncio.run(Runtime(context, steps=[UsesLLM()]).arun())


def test_optional_provider_missing_is_none():
    context = _context()

    asyncio.run(Runtime(context, steps=[UsesOptionalLLM()]).arun())

    answer = context.latest(Answer)
    assert answer is not None
    assert answer.data.text == "none"


def test_pydantic_models_remain_optional_artifacts():
    context = _context()

    asyncio.run(Runtime(context, steps=[UsesOptionalSettings()]).arun())

    answer = context.latest(Answer)
    assert answer is not None
    assert answer.data.text == "no-settings"


def test_injected_pydantic_settings_resolve_in_a_step():
    resources = RuntimeResources()
    resources.register(Settings, Settings(prefix="cfg"))
    context = Context(resources=resources)
    context.create(Question(text="q"))

    asyncio.run(Runtime(context, steps=[UsesInjectedSettings()]).arun())

    answer = context.latest(Answer)
    assert answer is not None
    assert answer.data.text == "cfg"


def test_bare_pydantic_settings_resolve_at_runtime_when_registered():
    """Runtime resolves a registered model; static validation still needs a seed."""

    resources = RuntimeResources()
    resources.register(Settings, Settings(prefix="bare"))
    context = Context(resources=resources)
    context.create(Question(text="q"))

    asyncio.run(Runtime(context, steps=[UsesBareSettings()]).arun())

    answer = context.latest(Answer)
    assert answer is not None
    assert answer.data.text == "bare"


def test_injected_marker_inside_an_outer_optional_union_resolves():
    resources = RuntimeResources()
    resources.register(Settings, Settings(prefix="cfg"))
    context = Context(resources=resources)
    context.create(Question(text="q"))

    asyncio.run(Runtime(context, steps=[UsesOuterOptionalInjectedSettings()]).arun())

    answer = context.latest(Answer)
    assert answer is not None
    assert answer.data.text == "cfg"

    missing = _context()
    asyncio.run(Runtime(missing, steps=[UsesOuterOptionalInjectedSettings()]).arun())
    answer = missing.latest(Answer)
    assert answer is not None
    assert answer.data.text == "none"
