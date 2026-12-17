"""`Application(Pipeline)` returns a runnable `Application`."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from contextlib import asynccontextmanager
from typing import Any

import pytest
from pydantic import BaseModel
from reactifact import (
    Application,
    Chat,
    Consume,
    Context,
    ResourceContext,
    RunConfig,
    RuntimeResources,
    ValidationError,
)
from reactifact._group import Group
from reactifact._pipeline import Pipeline, ReactiveSchedule, StagedSchedule
from reactifact._step import Step
from reactifact.providers import FakeLLM, LLMProvider
from reactifact.runtime import Runtime
from reactifact.testing import run_agents


class Query(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


class Missing(BaseModel):
    text: str


class Echo(Step):
    produces = (Answer,)
    select = (Query,)

    async def run(self, query: Query) -> Answer:
        return Answer(text=query.text.upper())


class NeedsMissing(Step):
    produces = (Answer,)
    select = (Query, Missing)

    async def run(self, query: Query, missing: Missing) -> Answer:
        return Answer(text=f"{query.text}:{missing.text}")


class Settings(BaseModel):
    prefix: str = ""


class NeedsSettings(Step):
    produces = (Answer,)
    select = (Query,)

    async def run(self, query: Query, settings: Settings | None = None) -> Answer:
        return Answer(text=f"{settings.prefix if settings else ''}{query.text}")


def _pipeline(*, terminal: bool = True) -> Pipeline:
    pipeline = Pipeline(
        seed_type=Query,
        answer_type=Answer if terminal else None,
    )
    pipeline.mount([Echo()])
    return pipeline


def test_pipeline_builds_a_runnable_app():
    pipeline = _pipeline()

    app = Application(pipeline)

    assert isinstance(app, Application)
    assert app.pipeline is pipeline
    assert app.validation is not None
    assert app.validation.ok
    result = app.run(Query(text="hello"))
    assert result.latest(Answer).data.text == "HELLO"


def test_pipeline_wiring_builds_an_app():
    flow = Pipeline(seed_type=Query, answer_type=Answer, name="echo")
    flow.on(Query, Group("echo", steps=[Echo()]))

    app = Application(flow)

    assert isinstance(app, Application)
    assert app.pipeline.name == "echo"
    assert [agent.name for agent in app.groups] == ["echo"]
    assert app.run(Query(text="hi")).latest(Answer).data.text == "HI"


def test_application_rejects_an_unknown_input_and_allows_skipping():
    pipeline = Pipeline(seed_type=Query, answer_type=Answer)
    pipeline.on(Query, NeedsMissing())

    with pytest.raises(ValidationError):
        Application(pipeline)

    app = Application(pipeline, validate=False)
    assert app.validation is None


def test_application_keeps_warnings_and_strict_raises_on_them():
    pipeline = _pipeline(terminal=False)

    app = Application(pipeline)

    assert app.validation is not None
    assert any(issue.code == "dead_output" for issue in app.validation.warnings)
    with pytest.raises(ValidationError):
        Application(pipeline, strict=True)


def test_application_opens_chat_without_touching_runtime():
    pipeline = _pipeline()
    app = Application(pipeline)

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

    assert runtime.groups == pipeline.groups
    asyncio.run(runtime.arun())
    assert context.latest(Answer).data.text == "HELLO"


def test_runtime_pipeline_is_exclusive_with_agents_and_steps():
    pipeline = _pipeline()
    context = Context()

    with pytest.raises(TypeError, match="not both"):
        Runtime(context, pipeline=pipeline, groups=pipeline.groups)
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


def test_application_shares_the_definition_and_freezes_it():
    pipeline = _pipeline()

    app = Application(pipeline)

    assert app.pipeline is pipeline
    with pytest.raises(RuntimeError, match="frozen"):
        pipeline.on(Query, Echo())


def test_pipeline_has_no_compile_method():
    assert not hasattr(Pipeline, "compile")


def test_stages_live_on_the_same_pipeline_object():
    from reactifact._pipeline import StagedSchedule

    pipeline = Pipeline(seed_type=Query, answer_type=Answer, name="staged")
    with pipeline.stage("collect"):
        pipeline.on(Query, Group("echo", steps=[Echo()]))

    assert [stage.name for stage in pipeline.stages] == ["collect"]
    assert isinstance(pipeline.turn_schedule, StagedSchedule)
    app = Application(pipeline)
    assert app.pipeline is pipeline


def test_flow_is_exported_as_the_new_authoring_surface():
    import reactifact

    assert reactifact.Flow is not None


def test_runtime_rejects_an_application_but_chat_accepts_it():
    app = Application(_pipeline())

    with pytest.raises(TypeError, match="Pipeline definition"):
        Runtime(Context(), pipeline=app)

    chat = Chat(pipeline=app)
    assert chat.pipeline is app.pipeline
    assert chat.validation is app.validation
    assert chat.config is app.config


def test_pipeline_init_is_metadata_only():
    with pytest.raises(TypeError):
        Pipeline(agents=[Group("echo", steps=[Echo()])])
    with pytest.raises(TypeError):
        Pipeline(steps=[Echo()])


def test_pipeline_exposes_one_agent_per_unit():
    pipeline = Pipeline(seed_type=Query, answer_type=Answer)
    agent = pipeline.on(Query, Group("echo", steps=[Echo()]))

    assert pipeline.groups == [agent]
    assert agent.consumes[0].artifact_type is Query
    pipeline.mount(Group("echo2", steps=[Echo()], on=[Consume(Query)]))
    assert [group.name for group in pipeline.groups] == ["echo", "echo2"]


def test_application_derives_the_turn_schedule_from_stages():
    flat = _pipeline()
    assert isinstance(flat.turn_schedule, ReactiveSchedule)
    assert isinstance(Application(flat).turn_schedule, ReactiveSchedule)

    staged = Pipeline(seed_type=Query, answer_type=Answer)
    with staged.stage("echo"):
        staged.mount(Group("echo", steps=[Echo()], on=[Consume(Query)]))
    assert isinstance(staged.turn_schedule, StagedSchedule)
    assert isinstance(Application(staged).turn_schedule, StagedSchedule)


def test_runtime_accepts_explicit_agents():
    pipeline = Pipeline(seed_type=Query, answer_type=Answer)
    agent = pipeline.on(Query, Group("echo", steps=[Echo()]))
    context = Context()
    context.create(Query(text="hello"))

    runtime = Runtime(context, groups=[agent])

    assert runtime.groups == [agent]
    assert runtime.groups == [agent]
    asyncio.run(runtime.arun())
    assert context.latest(Answer).data.text == "HELLO"


def test_chat_validates_a_raw_pipeline_and_can_skip():
    pipeline = Pipeline(seed_type=Query, answer_type=Answer)
    pipeline.on(Query, NeedsMissing())

    with pytest.raises(ValidationError):
        Chat(pipeline=pipeline)

    chat = Chat(pipeline=pipeline, validate=False)
    assert chat.validation is None


def test_chat_uses_an_applications_config_and_validation():
    config = RunConfig(max_concurrency=2)
    app = Application(_pipeline(), config=config)

    chat = Chat(pipeline=app)

    assert chat.pipeline is app.pipeline
    assert chat.config is config
    assert chat.validation is app.validation


def test_run_agents_runs_explicit_agents_on_a_context():
    pipeline = _pipeline()
    context = Context()
    context.create(Query(text="hello"))

    runtime = run_agents(context, list(pipeline.groups))

    assert runtime.groups == pipeline.groups
    assert context.latest(Answer).data.text == "HELLO"


def test_chat_inherits_an_applications_trace_store():
    app = Application(_pipeline(), config=RunConfig(traces=True))

    chat = app.chat()

    assert chat.tracer is app.tracer
    assert chat.trace_store is app.trace_store

    chat.close()
    asyncio.run(app.trace_store.query())  # the app still owns the store


def test_chat_uses_registered_resource_types_as_validation_seeds():
    pipeline = Pipeline(seed_type=Query, answer_type=Answer)
    pipeline.on(Query, NeedsMissing())
    resources = RuntimeResources()
    resources.register(Missing, Missing(text="provided"))

    chat = Chat(pipeline=pipeline, config=RunConfig(resources=resources))

    assert chat.validation is not None
    assert chat.validation.ok


def test_run_agents_accepts_a_single_agent():
    pipeline = _pipeline()
    context = Context()
    context.create(Query(text="hello"))

    runtime = run_agents(context, pipeline.groups[0])

    assert runtime.groups == [pipeline.groups[0]]
    assert context.latest(Answer).data.text == "HELLO"


def test_app_runtime_binds_the_config_to_an_existing_context():
    app = Application(_pipeline(), config=RunConfig(max_concurrency=2))
    context = Context()
    context.create(Query(text="hello"))

    runtime = app.runtime(context)

    assert runtime.context is context
    assert runtime.groups == app.groups
    assert runtime.max_concurrency == 2
    asyncio.run(runtime.arun())
    assert context.latest(Answer).data.text == "HELLO"


def test_app_runtime_rejects_a_pipeline_override():
    app = Application(_pipeline())

    with pytest.raises(TypeError, match="supplies its own pipeline"):
        app.runtime(Context(), pipeline=_pipeline())


def test_app_run_context_runs_a_prepared_context():
    app = Application(_pipeline())
    context = Context()
    context.create(Query(text="hello"), id="query:1")

    result = app.run_context(context)

    assert result.context is context
    assert result.latest(Answer).data.text == "HELLO"
    assert app.last_context is context
    assert app.last_result is result


def test_app_arun_context_runs_a_prepared_context():
    app = Application(_pipeline())
    context = Context()
    context.create(Query(text="hello"))

    result = asyncio.run(app.arun_context(context))

    assert result.context is context
    assert result.latest(Answer).data.text == "HELLO"


class WhoLLM(Step):
    produces = (Answer,)
    select = (Query,)

    async def run(self, query: Query, llm: LLMProvider | None) -> Answer:
        return Answer(text=type(llm).__name__)


def _llm_pipeline() -> Pipeline:
    pipeline = Pipeline(seed_type=Query, answer_type=Answer)
    pipeline.mount([WhoLLM()])
    return pipeline


def test_app_runtime_fills_a_missing_llm_from_config():
    app = Application(
        _llm_pipeline(), config=RunConfig(resources=RuntimeResources(llm=FakeLLM()))
    )
    context = Context()
    context.create(Query(text="hello"))

    app.run_context(context)

    assert context.latest(Answer).data.text == "FakeLLM"


def test_app_runtime_keeps_the_contexts_own_llm():
    app = Application(
        _llm_pipeline(), config=RunConfig(resources=RuntimeResources(llm=FakeLLM()))
    )
    own = FakeLLM()
    context = Context(resources=RuntimeResources(llm=own))
    context.create(Query(text="hello"))

    app.runtime(context)

    assert context.resources.llm is own


def test_app_override_applies_to_context_runs_and_chat():
    app = Application(
        _llm_pipeline(), config=RunConfig(resources=RuntimeResources(llm=FakeLLM()))
    )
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
    app = Application(_pipeline())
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

    app = Application(_pipeline(), config=RunConfig(lifespan=lifespan))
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
    app = Application(_llm_pipeline()).override(LLMProvider, "OVERRIDE")

    chat = Chat(
        pipeline=app, config=RunConfig(resources=lambda _ctx: RuntimeResources())
    )
    payload = asyncio.run(chat.invoke("hello", session_id="s"))

    assert payload["answer"]["text"] == "str"


def test_app_override_applies_to_a_two_arg_resources_factory():
    app = Application(_llm_pipeline()).override(LLMProvider, "OVERRIDE")
    seen: list[tuple[str, Mapping[str, Any]]] = []

    def resources(ctx: ResourceContext):
        seen.append((ctx.session_id, ctx.request))
        return RuntimeResources()

    chat = Chat(pipeline=app, config=RunConfig(resources=resources))
    payload = asyncio.run(
        chat.invoke("hello", session_id="s", request={"tenant": "acme"})
    )

    assert payload["answer"]["text"] == "str"
    assert seen and seen[0][0] == "s"


def test_chat_borrows_a_caller_supplied_trace_store():
    from reactifact.tracing import TraceStore

    store = TraceStore(":memory:")
    app = Application(_pipeline(), config=RunConfig(traces=True))

    chat = Chat(pipeline=app, trace_store=store)

    assert chat.trace_store is store
    chat.close()
    asyncio.run(store.query())  # the caller still owns it


def test_application_passes_the_config_budget_to_cycle_validation():
    from reactifact import Budget

    class Back(Step):
        produces = (Query,)
        select = (Answer,)

        async def run(self, answer: Answer) -> Query:
            return Query(text=answer.text)

    pipeline = Pipeline(seed_type=Query, answer_type=Answer)
    pipeline.mount([Echo(), Back()])

    unbounded = Application(pipeline)
    bounded = Application(pipeline, config=RunConfig(budget=Budget(max_runs=5)))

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

    pipeline.on(Query, NeedsMissing())
    app = Application(pipeline)
    assert app.seed_types == (Query, Missing)
    assert app.terminal_types == (Answer, "Metric")
    assert app.validation.ok


def test_pipeline_owns_allow_cycles():
    class Back(Step):
        produces = (Query,)
        select = (Answer,)

        async def run(self, answer: Answer) -> Query:
            return Query(text=answer.text)

    pipeline = Pipeline(
        seed_type=Query,
        answer_type=Answer,
        allow_cycles=True,
    )
    pipeline.mount([Echo(), Back()])

    app = Application(pipeline)

    assert not any(issue.code == "cycle" for issue in app.validation.warnings)


def test_application_closes_only_owned_app_resources():
    class Closer:
        def __init__(self) -> None:
            self.closed = 0

        async def aclose(self) -> None:
            self.closed += 1

    owned = Closer()
    injected = Closer()

    app = Application(_pipeline())
    app.resources.llm = owned
    asyncio.run(app.aclose())
    assert owned.closed == 1

    injected_app = Application(
        _pipeline(), config=RunConfig(resources=RuntimeResources(llm=injected))
    )
    asyncio.run(injected_app.aclose())
    assert injected.closed == 0


def test_application_closes_a_per_run_resources_factory():
    class Closer:
        def __init__(self) -> None:
            self.closed = 0
            self.seen: list[object] = []

        async def aclose(self) -> None:
            self.closed += 1

    closer = Closer()
    seen: list[ResourceContext] = []

    def factory(ctx: ResourceContext) -> RuntimeResources:
        seen.append(ctx)
        return RuntimeResources(llm=closer)

    app = Application(_pipeline(), config=RunConfig(resources=factory))
    app.run(Query(text="hello"))

    assert closer.closed == 1
    assert seen and isinstance(seen[0].request, object)


def test_application_accepts_a_zero_arg_resources_factory():
    calls: list[int] = []

    def factory() -> RuntimeResources:
        calls.append(1)
        return RuntimeResources()

    app = Application(_pipeline(), config=RunConfig(resources=factory))
    app.run(Query(text="hello"))

    assert calls == [1]


def test_application_exposes_the_canonical_daemon():
    from reactifact import Daemon

    app = Application(_pipeline())

    daemon = app.daemon(seed_source=lambda _tick: None, interval=0)

    assert isinstance(daemon, Daemon)
    assert daemon.app is app


def test_validation_understands_registered_pydantic_resources():
    pipeline = Pipeline(seed_type=Query, answer_type=Answer)
    pipeline.mount([NeedsSettings()])

    with pytest.raises(ValidationError):
        Application(pipeline)

    report = pipeline.validate(resource_types=[Settings])
    assert report.ok

    resources = RuntimeResources()
    resources.register(Settings, Settings(prefix="cfg:"))
    app = Application(pipeline, config=RunConfig(resources=resources))
    assert app.resource_types == (Settings,)
    assert app.validation is not None and app.validation.ok
    assert app.run(Query(text="x")).latest(Answer).data.text == "cfg:x"
