"""`Pipeline.compile()` / `Flow.compile()` return a runnable app."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from contextlib import asynccontextmanager
from typing import Any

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
    RuntimeResources,
    StagedSchedule,
    Step,
    ValidationError,
)
from reactifact.providers import FakeLLM, LLMProvider
from reactifact.runtime import Runtime
from reactifact.testing import run_bindings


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


def test_runtime_rejects_a_compiled_app_but_chat_accepts_it():
    app = _pipeline().compile()

    with pytest.raises(TypeError, match="Pipeline definition"):
        Runtime(Context(), pipeline=app)

    chat = Chat(pipeline=app)
    assert chat.pipeline is app.pipeline
    assert chat.validation is app.validation
    assert chat.config is app.config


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


def test_chat_validates_a_raw_pipeline_and_can_skip():
    pipeline = Pipeline(seed_type=Query, answer_type=Answer)
    pipeline.mount([NeedsMissing()])

    with pytest.raises(ValidationError):
        Chat(pipeline=pipeline)

    chat = Chat(pipeline=pipeline, validate=False)
    assert chat.validation is None


def test_chat_uses_a_compiled_apps_config_and_validation():
    config = RunConfig(max_concurrency=2)
    app = _pipeline().compile(config=config)

    chat = Chat(pipeline=app)

    assert chat.pipeline is app.pipeline
    assert chat.config is config
    assert chat.validation is app.validation


def test_run_bindings_runs_explicit_bindings_on_a_context():
    pipeline = _pipeline()
    context = Context()
    context.create(Query(text="hello"))

    runtime = run_bindings(context, list(pipeline.bindings))

    assert runtime.bindings == pipeline.bindings
    assert context.latest(Answer).data.text == "HELLO"


def test_chat_inherits_a_compiled_apps_trace_store():
    app = _pipeline().compile(config=RunConfig(traces=True))

    chat = app.chat()

    assert chat.tracer is app.tracer
    assert chat.trace_store is app.trace_store

    chat.close()
    asyncio.run(app.trace_store.query())  # the app still owns the store


def test_chat_uses_registered_resource_types_as_validation_seeds():
    pipeline = Pipeline(seed_type=Query, answer_type=Answer)
    pipeline.mount([NeedsMissing()])
    resources = RuntimeResources()
    resources.register(Missing, Missing(text="provided"))

    chat = Chat(pipeline=pipeline, resources=resources)

    assert chat.validation is not None
    assert chat.validation.ok


def test_run_bindings_accepts_a_single_binding():
    pipeline = _pipeline()
    context = Context()
    context.create(Query(text="hello"))

    runtime = run_bindings(context, pipeline.bindings[0])

    assert runtime.bindings == [pipeline.bindings[0]]
    assert context.latest(Answer).data.text == "HELLO"


def test_app_runtime_binds_the_config_to_an_existing_context():
    app = _pipeline().compile(config=RunConfig(max_concurrency=2))
    context = Context()
    context.create(Query(text="hello"))

    runtime = app.runtime(context)

    assert runtime.context is context
    assert runtime.bindings == app.bindings
    assert runtime.max_concurrency == 2
    asyncio.run(runtime.arun())
    assert context.latest(Answer).data.text == "HELLO"


def test_app_runtime_rejects_a_pipeline_override():
    app = _pipeline().compile()

    with pytest.raises(TypeError, match="supplies its own pipeline"):
        app.runtime(Context(), pipeline=_pipeline())


def test_app_run_context_runs_a_prepared_context():
    app = _pipeline().compile()
    context = Context()
    context.create(Query(text="hello"), id="query:1")

    result = app.run_context(context)

    assert result.context is context
    assert result.latest(Answer).data.text == "HELLO"
    assert app.last_context is context
    assert app.last_result is result


def test_app_arun_context_runs_a_prepared_context():
    app = _pipeline().compile()
    context = Context()
    context.create(Query(text="hello"))

    result = asyncio.run(app.arun_context(context))

    assert result.context is context
    assert result.latest(Answer).data.text == "HELLO"


class WhoLLM(Step[Answer]):
    reads = (Query,)

    async def run(self, query: Query, llm: LLMProvider | None) -> Answer:
        return Answer(text=type(llm).__name__)


def _llm_pipeline() -> Pipeline:
    pipeline = Pipeline(seed_type=Query, answer_type=Answer)
    pipeline.mount([WhoLLM()])
    return pipeline


def test_app_runtime_fills_a_missing_llm_from_config():
    app = _llm_pipeline().compile(config=RunConfig(llm=FakeLLM()))
    context = Context()
    context.create(Query(text="hello"))

    app.run_context(context)

    assert context.latest(Answer).data.text == "FakeLLM"


def test_app_runtime_keeps_the_contexts_own_llm():
    app = _llm_pipeline().compile(config=RunConfig(llm=FakeLLM()))
    own = FakeLLM()
    context = Context(resources=RuntimeResources(llm=own))
    context.create(Query(text="hello"))

    app.runtime(context)

    assert context.resources.llm is own


def test_app_override_applies_to_context_runs_and_chat():
    app = _llm_pipeline().compile(config=RunConfig(llm=FakeLLM()))
    app.override(LLMProvider, "OVERRIDE")
    context = Context()
    context.create(Query(text="hello"))

    app.run_context(context)

    assert context.latest(Answer).data.text == "str"
    assert app.overrides[LLMProvider] == "OVERRIDE"

    chat = Chat(pipeline=app)
    payload = asyncio.run(chat.invoke("hello", session_id="s"))
    assert payload["answer"]["text"] == "str"


def test_context_streams_and_tracks_the_last_result():
    app = _pipeline().compile()
    context = Context()
    context.create(Query(text="hello"))

    async def drain() -> list[Any]:
        return [event async for event in app.astream_context(context)]

    events = asyncio.run(drain())

    assert events
    assert app.last_context is context
    assert app.last_result is not None
    assert context.latest(Answer).data.text == "HELLO"


def test_context_paths_require_the_lifespan_to_be_entered():
    @asynccontextmanager
    async def lifespan():
        yield RuntimeResources()

    app = _pipeline().compile(config=RunConfig(lifespan=lifespan))
    context = Context()
    context.create(Query(text="hello"))

    with pytest.raises(RuntimeError, match="lifespan"):
        app.run_context(context)
    with pytest.raises(RuntimeError, match="lifespan"):
        app.runtime(context)

    async def drain() -> None:
        async for _ in app.astream_context(context):
            pass

    with pytest.raises(RuntimeError, match="lifespan"):
        asyncio.run(drain())


def test_app_override_applies_to_a_callable_resources_factory():
    app = _llm_pipeline().compile().override(LLMProvider, "OVERRIDE")

    chat = Chat(pipeline=app, resources=lambda: RuntimeResources())
    payload = asyncio.run(chat.invoke("hello", session_id="s"))

    assert payload["answer"]["text"] == "str"


def test_app_override_applies_to_a_two_arg_resources_factory():
    app = _llm_pipeline().compile().override(LLMProvider, "OVERRIDE")
    seen: list[tuple[str, Mapping[str, Any]]] = []

    def resources(session_id: str, request: Mapping[str, Any]):
        seen.append((session_id, request))
        return RuntimeResources()

    chat = Chat(pipeline=app, resources=resources)
    payload = asyncio.run(
        chat.invoke("hello", session_id="s", request={"tenant": "acme"})
    )

    assert payload["answer"]["text"] == "str"
    assert seen and seen[0][0] == "s"


def test_chat_borrows_a_caller_supplied_trace_store():
    from reactifact.tracing import TraceStore

    store = TraceStore(":memory:")
    app = _pipeline().compile(config=RunConfig(traces=True))

    chat = Chat(pipeline=app, trace_store=store)

    assert chat.trace_store is store
    chat.close()
    asyncio.run(store.query())  # the caller still owns it


def test_compile_passes_the_config_budget_to_cycle_validation():
    from reactifact import Budget

    class Back(Step[Query]):
        reads = (Answer,)

        async def run(self, answer: Answer) -> Query:
            return Query(text=answer.text)

    pipeline = Pipeline(seed_type=Query, answer_type=Answer).add([Echo(), Back()])

    unbounded = pipeline.compile()
    bounded = pipeline.compile(config=RunConfig(budget=Budget(max_runs=5)))

    assert any(issue.code == "cycle" for issue in unbounded.validation.warnings)
    assert not any(issue.code == "cycle" for issue in bounded.validation.warnings)


def test_pipeline_owns_extra_contract_types():
    pipeline = Pipeline(
        seed_type=Query,
        answer_type=Answer,
        extra_seed_types=[Missing],
        extra_terminal_types=["Metric"],
    )

    assert pipeline.seed_types == (Query, Missing)
    assert pipeline.terminal_types == (Answer, "Metric")

    pipeline.mount([NeedsMissing()])
    app = pipeline.compile()
    assert app.seed_types == (Query, Missing)
    assert app.terminal_types == (Answer, "Metric")
    assert app.validation.ok


def test_pipeline_owns_allow_cycles():
    class Back(Step[Query]):
        reads = (Answer,)

        async def run(self, answer: Answer) -> Query:
            return Query(text=answer.text)

    pipeline = Pipeline(
        seed_type=Query,
        answer_type=Answer,
        allow_cycles=True,
    ).add([Echo(), Back()])

    app = pipeline.compile()

    assert not any(issue.code == "cycle" for issue in app.validation.warnings)
