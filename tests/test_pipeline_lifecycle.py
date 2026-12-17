"""Pipeline lifespan and the in-memory test client."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager

import pytest
from pydantic import BaseModel
from reactifact import Application, FakeLLM, RunConfig, RuntimeResources
from reactifact._pipeline import Pipeline
from reactifact._step import step
from reactifact.tracing import SamplingPolicy


class Question(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


class Service:
    def __init__(self, name: str):
        self.name = name


def _mounted(pipeline: Pipeline, *steps: object) -> Pipeline:
    pipeline.mount(list(steps))
    return pipeline


@step(select=Question)
def with_service(question: Question, service: Service) -> Answer:
    return Answer(text=f"{service.name}:{question.text}")


def test_lifespan_resources_are_entered_and_closed():
    closed: list[bool] = []

    @asynccontextmanager
    async def lifespan():
        resources = RuntimeResources()
        resources.register(Service, Service("lifespan"))
        yield resources
        closed.append(True)

    runner = Application(
        _mounted(Pipeline(), with_service),
        config=RunConfig(lifespan=lifespan),
        validate=False,
    )

    async def run() -> Answer | None:
        async with runner:
            result = await runner.arun(Question(text="q"))
            return result.latest(Answer)

    answer = asyncio.run(run())
    assert answer is not None
    assert answer.data.text == "lifespan:q"
    assert closed == [True]


def test_sync_run_requires_entering_a_lifespan_pipeline():
    @asynccontextmanager
    async def lifespan():
        yield RuntimeResources()

    runner = Application(
        _mounted(Pipeline(), with_service),
        config=RunConfig(lifespan=lifespan),
        validate=False,
    )
    with pytest.raises(RuntimeError, match="async with"):
        runner.run(Question(text="q"))


def test_test_client_has_an_in_memory_trace_store():
    runner = Application(
        _mounted(Pipeline(), with_service),
        config=RunConfig(resources=RuntimeResources(llm=FakeLLM())),
        validate=False,
    )
    client = runner.test_client()
    client.override(Service, Service("test"))
    result = client.run(Question(text="q"))
    assert result.latest(Answer).data.text == "test:q"
    assert client.traces is not None
    traces = asyncio.run(client.traces.query())
    assert traces["total"] >= 1
    client.close()


def test_application_test_client_keeps_the_run_config():
    pipeline = _mounted(Pipeline(seed_type=Question, answer_type=Answer), with_service)
    runner = Application(
        pipeline,
        config=RunConfig(
            resources=RuntimeResources().with_overrides({Service: Service("config")})
        ),
        validate=False,
    )

    with runner.test_client() as client:
        result = client.run(Question(text="q"))
        assert result.latest(Answer).data.text == "config:q"
        assert client.traces is not None


def test_application_accepts_run_config():
    pipeline = _mounted(Pipeline(seed_type=Question, answer_type=Answer), with_service)
    runner = Application(
        pipeline,
        config=RunConfig(
            resources=RuntimeResources().with_overrides({Service: Service("config")}),
            traces=True,
        ),
        validate=False,
    )

    result = runner.run(Question(text="q"))

    assert result.latest(Answer).data.text == "config:q"
    assert runner.config is not None
    assert runner.trace_store is not None


def test_pipeline_answer_returns_the_typed_model():
    runner = Application(
        _mounted(Pipeline(seed_type=Question, answer_type=Answer), with_service),
        config=RunConfig(
            resources=RuntimeResources().with_overrides({Service: Service("typed")})
        ),
        validate=False,
    )
    assert runner.answer(Question(text="q")).text == "typed:q"
    assert asyncio.run(runner.aanswer(Question(text="a"))).text == "typed:a"


def test_test_pipeline_answer_and_trace_sample():
    runner = Application(
        _mounted(Pipeline(answer_type=Answer), with_service),
        config=RunConfig(
            resources=RuntimeResources().with_overrides({Service: Service("test")}),
            traces=True,
            trace_sample=SamplingPolicy(rate=0.0),
        ),
        validate=False,
    )
    with runner.test_client() as client:
        assert client.answer(Question(text="q")).text == "test:q"
        assert client.traces is not None
        assert asyncio.run(client.traces.query())["total"] == 0
