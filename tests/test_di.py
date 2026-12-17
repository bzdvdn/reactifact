"""Typed resource injection and Pipeline overrides (FastAPI-style DI)."""

from __future__ import annotations

from pydantic import BaseModel
from reactifact import Application, FakeLLM, LLMProvider, RunConfig, RuntimeResources
from reactifact._pipeline import Pipeline
from reactifact._step import step


class Question(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


def _mounted(pipeline: Pipeline, *steps: object) -> Pipeline:
    pipeline.mount(list(steps))
    return pipeline


class Service:
    def __init__(self, name: str):
        self.name = name


@step(select=Question)
def with_service(question: Question, service: Service) -> Answer:
    return Answer(text=f"{service.name}:{question.text}")


@step(select=Question)
def with_llm(question: Question, llm: LLMProvider) -> Answer:
    return Answer(text=f"{type(llm).__name__}:{question.text}")


def test_registered_typed_resource_is_injected():
    resources = RuntimeResources()
    resources.register(Service, Service("base"))
    result = Application(
        _mounted(Pipeline(), with_service),
        config=RunConfig(resources=resources),
        validate=False,
    ).run(Question(text="q"))
    assert result.latest(Answer).data.text == "base:q"


def test_pipeline_override_replaces_a_resource():
    resources = RuntimeResources()
    resources.register(Service, Service("base"))
    runner = Application(
        _mounted(Pipeline(), with_service),
        config=RunConfig(resources=resources),
        validate=False,
    ).override(Service, Service("override"))
    result = runner.run(Question(text="q"))
    assert result.latest(Answer).data.text == "override:q"

    runner.clear_overrides()
    result = runner.run(Question(text="q"))
    assert result.latest(Answer).data.text == "base:q"


def test_builtin_llm_is_resolved_by_protocol():
    resources = RuntimeResources(llm=FakeLLM())
    result = Application(
        _mounted(Pipeline(), with_llm),
        config=RunConfig(resources=resources),
        validate=False,
    ).run(Question(text="q"))
    assert result.latest(Answer).data.text.startswith("FakeLLM:")


def test_pipeline_llm_shortcut():
    result = Application(
        _mounted(Pipeline(), with_llm),
        config=RunConfig(resources=RuntimeResources(llm=FakeLLM())),
        validate=False,
    ).run(Question(text="q"))
    assert result.latest(Answer).data.text.startswith("FakeLLM:")


class OverrideLLM(FakeLLM):
    pass


def test_override_wins_over_the_pipeline_llm():
    runner = Application(
        _mounted(Pipeline(), with_llm),
        config=RunConfig(resources=RuntimeResources(llm=FakeLLM())),
        validate=False,
    ).override(LLMProvider, OverrideLLM())
    result = runner.run(Question(text="q"))
    assert result.latest(Answer).data.text.startswith("OverrideLLM:")
