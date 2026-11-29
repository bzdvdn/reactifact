"""`Pipeline.compile()` / `Flow.compile()` return a runnable app."""

from __future__ import annotations

import asyncio

import pytest
from pydantic import BaseModel
from reactifact import (
    Agent,
    Chat,
    CompiledPipeline,
    Context,
    Pipeline,
    ReactiveSchedule,
    RunConfig,
    StagedSchedule,
    Step,
    ValidationError,
)
from reactifact.runtime import Runtime


class Query(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


class Missing(BaseModel):
    text: str


class Echo(Step[Answer]):
    reads = (Query,)

    async def run(self, query: Query) -> Answer:
        return Answer(text=query.text.upper())


class NeedsMissing(Step[Answer]):
    reads = (Query, Missing)

    async def run(self, query: Query, missing: Missing) -> Answer:
        return Answer(text=f"{query.text}:{missing.text}")


def _pipeline(*, terminal: bool = True) -> Pipeline:
    pipeline = Pipeline(
        seed_type=Query,
        answer_type=Answer if terminal else None,
    )
    pipeline.mount([Echo()])
    return pipeline


def test_pipeline_compile_returns_a_runnable_app():
    pipeline = _pipeline()

    app = pipeline.compile()

    assert isinstance(app, CompiledPipeline)
    assert app.pipeline is pipeline
    assert app.validation is not None
    assert app.validation.ok
    result = app.run(Query(text="hello"))
    assert result.latest(Answer).data.text == "HELLO"


def test_pipeline_wiring_compiles_to_an_app():
    flow = Pipeline(seed_type=Query, answer_type=Answer, name="echo")
    flow.bind(Agent("echo", steps=[Echo()]), consumes=Query)

    app = flow.compile()

    assert isinstance(app, CompiledPipeline)
    assert app.pipeline.name == "echo"
    assert [agent.name for agent in app.agents] == ["echo"]
    assert app.run(Query(text="hi")).latest(Answer).data.text == "HI"


def test_compile_rejects_an_unknown_input_and_allows_skipping():
    pipeline = Pipeline(seed_type=Query, answer_type=Answer)
    pipeline.mount([NeedsMissing()])

    with pytest.raises(ValidationError):
        pipeline.compile()

    app = pipeline.compile(validate=False)
    assert app.validation is None


def test_compile_keeps_warnings_and_strict_raises_on_them():
    pipeline = _pipeline(terminal=False)

    app = pipeline.compile()

    assert app.validation is not None
    assert any(issue.code == "dead_output" for issue in app.validation.warnings)
    with pytest.raises(ValidationError):
        pipeline.compile(strict=True)


def test_compiled_app_opens_chat_without_touching_runtime():
    pipeline = _pipeline()
    app = pipeline.compile()

    chat = app.chat()

    assert chat.pipeline is pipeline
    assert chat.seed_type is Query
    assert chat.answer_type is Answer
    assert asyncio.run(chat.answer("hello", session_id="s")).text == "HELLO"


def test_runtime_accepts_a_pipeline_definition():
    pipeline = _pipeline()
    context = Context()
    context.create(Query(text="hello"))

    runtime = Runtime(context, pipeline=pipeline)

    assert runtime.agents == pipeline.agents
    asyncio.run(runtime.arun())
    assert context.latest(Answer).data.text == "HELLO"


def test_runtime_pipeline_is_exclusive_with_agents_and_steps():
    pipeline = _pipeline()
    context = Context()

    with pytest.raises(TypeError, match="not both"):
        Runtime(context, pipeline=pipeline, agents=pipeline.agents)
    with pytest.raises(TypeError, match="not both"):
        Runtime(context, pipeline=pipeline, steps=[Echo()])


def test_runtime_turn_schedule_overrides_the_pipeline():
    pipeline = _pipeline()
    custom = ReactiveSchedule()

    runtime = Runtime(Context(), pipeline=pipeline, turn_schedule=custom)

    assert runtime.turn_schedule is custom


def test_run_config_has_no_turn_schedule_setting():
    config = RunConfig()

    assert not hasattr(config, "turn_schedule")


def test_compiled_app_shares_the_definition_and_freezes_it():
    pipeline = _pipeline()

    app = pipeline.compile()

    assert app.pipeline is pipeline
    with pytest.raises(RuntimeError, match="compiled"):
        pipeline.bind(Echo(), consumes=Query)


def test_stages_live_on_the_same_pipeline_object():
    from reactifact import StagedSchedule

    pipeline = Pipeline(seed_type=Query, answer_type=Answer, name="staged")
    with pipeline.stage("collect"):
        pipeline.bind(Agent("echo", steps=[Echo()]), consumes=Query)

    assert [stage.name for stage in pipeline.stages] == ["collect"]
    assert isinstance(pipeline.turn_schedule, StagedSchedule)
    app = pipeline.compile()
    assert app.pipeline is pipeline


def test_flow_is_no_longer_exported():
    import reactifact

    assert not hasattr(reactifact, "Flow")


def test_low_level_facades_reject_a_compiled_app():
    app = _pipeline().compile()

    with pytest.raises(TypeError, match="Pipeline definition"):
        Runtime(Context(), pipeline=app)
    with pytest.raises(TypeError, match="app.chat"):
        Chat(pipeline=app)


def test_pipeline_init_is_metadata_only():
    with pytest.raises(TypeError):
        Pipeline(agents=[Agent("echo", steps=[Echo()])])
    with pytest.raises(TypeError):
        Pipeline(steps=[Echo()])


def test_pipeline_exposes_pure_agents_and_wiring_bindings():
    pipeline = Pipeline(seed_type=Query, answer_type=Answer)
    binding = pipeline.bind(Agent("echo", steps=[Echo()]), consumes=Query)

    assert pipeline.bindings == [binding]
    assert pipeline.agents == [binding.agent]
    assert not isinstance(binding, Agent)
    assert pipeline.add(Agent("echo2", steps=[Echo()])) is pipeline


def test_compile_derives_the_turn_schedule_from_stages():
    flat = _pipeline()
    assert isinstance(flat.turn_schedule, ReactiveSchedule)
    assert isinstance(flat.compile().turn_schedule, ReactiveSchedule)

    staged = Pipeline(seed_type=Query, answer_type=Answer)
    with staged.stage("echo"):
        staged.mount(Agent("echo", steps=[Echo()]))
    assert isinstance(staged.turn_schedule, StagedSchedule)
    assert isinstance(staged.compile().turn_schedule, StagedSchedule)


def test_runtime_accepts_explicit_bindings():
    pipeline = Pipeline(seed_type=Query, answer_type=Answer)
    binding = pipeline.bind(Agent("echo", steps=[Echo()]), consumes=Query)
    context = Context()
    context.create(Query(text="hello"))

    runtime = Runtime(context, bindings=[binding])

    assert runtime.bindings == [binding]
    assert runtime.agents == [binding.agent]
    asyncio.run(runtime.arun())
    assert context.latest(Answer).data.text == "HELLO"
