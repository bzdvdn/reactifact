"""`Pipeline`: ordered stages, reactive within each stage, opt-in re-entry."""

from __future__ import annotations

import asyncio

from pydantic import BaseModel
from reactifact import (
    Application,
    Artifact,
    Binding,
    Chat,
    Consume,
    Context,
    Pipeline,
    ReactiveSchedule,
    RunConfig,
    RunOutcome,
    RuntimeResources,
    Stage,
    StagedSchedule,
    Step,
)
from reactifact.chat import ChatMemory
from reactifact.checkpoints import InMemoryKVBackend
from reactifact.runtime import Runtime
from reactifact.session import SessionStore


class Seed(BaseModel):
    text: str


class A(BaseModel):
    text: str


class B(BaseModel):
    text: str


class C(BaseModel):
    text: str


class Unused(BaseModel):
    text: str


class ProduceUnused(Step[Unused]):
    reads = (Seed,)

    async def run(self, seed: Seed) -> Unused:
        return Unused(text=seed.text)


class MakeA(Step[A]):
    reads = (Seed,)

    async def run(self, seed: Seed) -> A:
        return A(text=f"a:{seed.text}")


class MakeB(Step[B]):
    reads = (A,)

    async def run(self, a: A) -> B:
        return B(text=f"b:{a.text}")


class MakeC(Step[C]):
    reads = (B,)

    async def run(self, b: B) -> C:
        return C(text=f"c:{b.text}")


def _pipeline(stages: list[Stage]) -> Pipeline:
    pipeline = Pipeline(seed_type=Seed, answer_type=C)
    for stage in stages:
        with pipeline.stage(stage.name, reopen=stage.reopen, wake=stage.wake):
            for binding in stage.bindings:
                pipeline.mount(binding)
    return pipeline


def test_staged_pipeline_flattens_agents_and_uses_a_staged_schedule():
    a = Binding(Binding("a", steps=[MakeA()]), consumes=[Consume(Seed)])
    b = Binding(Binding("b", steps=[MakeB()]), consumes=[Consume(A)])
    pipeline = _pipeline(
        [
            Stage("one", [a]),
            Stage("two", [b]),
        ]
    )

    assert pipeline.bindings == [a, b]
    assert pipeline.agents == [a, b]
    assert isinstance(pipeline.turn_schedule, StagedSchedule)
    flat = Pipeline()
    flat.mount([a, b])
    assert isinstance(flat.turn_schedule, ReactiveSchedule)


def test_staged_runner_runs_each_stage_to_completion():
    order: list[str] = []

    class TrackA(MakeA):
        async def run(self, seed: Seed) -> A:
            order.append("a")
            return await super().run(seed)

    class TrackB(MakeB):
        async def run(self, a: A) -> B:
            order.append("b")
            return await super().run(a)

    class TrackC(MakeC):
        async def run(self, b: B) -> C:
            order.append("c")
            return await super().run(b)

    pipeline = _pipeline(
        [
            Stage(
                "one",
                [Binding(Binding("a", steps=[TrackA()]), consumes=[Consume(Seed)])],
            ),
            Stage(
                "two",
                [Binding(Binding("b", steps=[TrackB()]), consumes=[Consume(A)])],
            ),
            Stage(
                "three",
                [Binding(Binding("c", steps=[TrackC()]), consumes=[Consume(B)])],
            ),
        ]
    )
    runner = Application(pipeline, config=RunConfig(resources=RuntimeResources()))
    result = runner.run(Seed(text="x"))

    assert order == ["a", "b", "c"]
    assert result.context.latest(C).data.text == "c:b:a:x"


def test_later_stage_sees_an_artifact_whose_event_was_consumed_earlier():
    """The wake pass covers artifacts created before the stage started."""

    class AlsoConsumesA(Step[C]):
        reads = (A,)

        async def run(self, a: A) -> C:
            return C(text=f"early:{a.text}")

    pipeline = _pipeline(
        [
            Stage(
                "one",
                [Binding(Binding("a", steps=[MakeA()]), consumes=[Consume(Seed)])],
            ),
            Stage(
                "two",
                [
                    Binding(
                        Binding(
                            "reader",
                            steps=[AlsoConsumesA()],
                        ),
                        consumes=[Consume(A)],
                    ),
                    Binding(Binding("b", steps=[MakeB()]), consumes=[Consume(A)]),
                ],
            ),
        ]
    )
    runner = Application(pipeline, config=RunConfig(resources=RuntimeResources()))
    result = runner.run(Seed(text="x"))

    assert result.context.latest(B).data.text == "b:a:x"
    assert result.context.latest(C).data.text == "early:a:x"


def test_reopen_lets_a_later_stage_feed_an_earlier_one():
    class FeedBack(Step[C]):
        reads = (B,)

        async def run(self, b: B) -> C:
            return C(text=f"reopened:{b.text}")

    pipeline = _pipeline(
        [
            Stage(
                "one",
                [
                    Binding(Binding("a", steps=[MakeA()]), consumes=[Consume(Seed)]),
                    Binding(
                        Binding("feedback", steps=[FeedBack()]), consumes=[Consume(B)]
                    ),
                ],
                reopen=True,
            ),
            Stage(
                "two",
                [Binding(Binding("b", steps=[MakeB()]), consumes=[Consume(A)])],
            ),
        ]
    )
    runner = Application(pipeline, config=RunConfig(resources=RuntimeResources()))
    result = runner.run(Seed(text="x"))

    assert result.context.latest(C).data.text == "reopened:b:a:x"


def test_chat_uses_the_pipeline_schedule():
    order: list[str] = []

    class TrackA(MakeA):
        async def run(self, seed: Seed) -> A:
            order.append("a")
            return await super().run(seed)

    class TrackB(MakeB):
        async def run(self, a: A) -> B:
            order.append("b")
            return await super().run(a)

    pipeline = Pipeline(seed_type=Seed, answer_type=B)
    with pipeline.stage("one"):
        pipeline.mount(
            Binding(Binding("a", steps=[TrackA()]), consumes=[Consume(Seed)])
        )
    with pipeline.stage("two"):
        pipeline.mount(Binding(Binding("b", steps=[TrackB()]), consumes=[Consume(A)]))
    chat = Chat(
        pipeline=pipeline,
        store=SessionStore(InMemoryKVBackend()),
        reply=lambda ctx, mid: {
            "reply": ctx.latest(B).data.text if ctx.latest(B) else ""
        },
        config=RunConfig(resources=RuntimeResources()),
    )
    payload = asyncio.run(chat.invoke("hello", session_id="staged-chat"))

    assert order == ["a", "b"]
    assert payload["reply"] == "b:a:hello"


def test_pipeline_requires_bindings_to_build():
    try:
        Application(Pipeline())
    except ValueError as exc:
        assert "has no bindings" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("expected ValueError")


def test_stage_requires_agents():
    try:
        Stage("empty", [])
    except ValueError as exc:
        assert "binding" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("expected ValueError")


def test_staged_stop_reports_stopped() -> None:
    stage = Stage(
        "make", [Binding(Binding("a", steps=[MakeA()]), consumes=[Consume(Seed)])]
    )
    runtime = Runtime(
        Context(),
        bindings=list(stage.bindings),
        turn_schedule=StagedSchedule([stage]),
    )
    runtime.request_stop()

    asyncio.run(runtime.arun())

    assert runtime.outcome is RunOutcome.STOPPED


def test_second_staged_run_on_the_same_context_is_quiescent():
    one = Stage(
        "one", [Binding(Binding("a", steps=[MakeA()]), consumes=[Consume(Seed)])]
    )
    two = Stage("two", [Binding(Binding("b", steps=[MakeB()]), consumes=[Consume(A)])])
    runtime = Runtime(
        Context(resources=RuntimeResources()),
        bindings=[*one.bindings, *two.bindings],
        turn_schedule=StagedSchedule([one, two]),
    )
    runtime.context.create(Seed(text="x"))

    assert asyncio.run(runtime.arun()) > 0
    assert len(runtime.context.list_artifacts(A)) == 1
    assert len(runtime.context.list_artifacts(B)) == 1

    runs = asyncio.run(runtime.arun())

    assert runs == 0
    assert len(runtime.context.list_artifacts(A)) == 1
    assert len(runtime.context.list_artifacts(B)) == 1


def test_stage_wake_context_can_see_a_long_lived_artifact():
    class Settings(BaseModel):
        text: str

    class MakeFromSettings(Step[A]):
        reads = (Settings,)

        async def run(self, settings: Artifact[Settings]) -> A:
            return A(text=settings.data.text)

    def run_with(wake: str) -> int:
        stage = Stage(
            "one",
            [
                Binding(
                    Binding("a", steps=[MakeFromSettings()]),
                    consumes=[Consume(Settings)],
                )
            ],
            wake=wake,
        )
        runtime = Runtime(
            Context(resources=RuntimeResources()),
            bindings=list(stage.bindings),
            turn_schedule=StagedSchedule([stage]),
        )
        runtime.context.create(Settings(text="config"))
        # Simulate an artifact loaded from a persisted session: it is in the
        # context but has no pending creation event for this turn.
        runtime.context.consume_events(runtime.context.pending_events())
        asyncio.run(runtime.arun())
        return len(runtime.context.list_artifacts(A))

    assert run_with("turn") == 0
    assert run_with("context") == 1


def test_stage_wake_events_skips_the_synthetic_pass():
    class AlsoConsumesA(Step[C]):
        reads = (A,)

        async def run(self, a: A) -> C:
            return C(text=f"early:{a.text}")

    pipeline = _pipeline(
        [
            Stage(
                "one",
                [
                    Binding(Binding("a", steps=[MakeA()]), consumes=[Consume(Seed)]),
                    Binding(
                        Binding("early", steps=[AlsoConsumesA()]), consumes=[Consume(A)]
                    ),
                ],
            ),
            Stage(
                "two",
                [Binding(Binding("b", steps=[MakeB()]), consumes=[Consume(A)])],
                wake="events",
            ),
        ]
    )
    result = Application(pipeline, config=RunConfig(resources=RuntimeResources())).run(
        Seed(text="x")
    )

    assert result.context.latest(C) is not None
    assert result.context.latest(B) is None


def test_runtime_agents_outside_stages_run_in_a_tail_stage():
    one = Stage(
        "one", [Binding(Binding("a", steps=[MakeA()]), consumes=[Consume(Seed)])]
    )
    two = Stage("two", [Binding(Binding("b", steps=[MakeB()]), consumes=[Consume(A)])])
    extra = Binding(Binding("c", steps=[MakeC()]), consumes=[Consume(B)])
    runtime = Runtime(
        Context(resources=RuntimeResources()),
        bindings=[*one.bindings, *two.bindings, extra],
        turn_schedule=StagedSchedule([one, two]),
    )
    runtime.context.create(Seed(text="x"))

    asyncio.run(runtime.arun())

    assert runtime.context.latest(C).data.text == "c:b:a:x"


def test_tail_stage_name_does_not_collide_with_a_user_stage():
    class FromA(Step[C]):
        reads = (A,)

        async def run(self, a: A) -> C:
            return C(text=f"c:{a.text}")

    stage = Stage(
        "extras",
        [Binding(Binding("a", steps=[MakeA()]), consumes=[Consume(Seed)])],
    )
    extra = Binding(Binding("c", steps=[FromA()]), consumes=[Consume(A)])
    runtime = Runtime(
        Context(resources=RuntimeResources()),
        bindings=[*stage.bindings, Binding(extra)],
        turn_schedule=StagedSchedule([stage]),
    )
    runtime.context.create(Seed(text="x"))

    asyncio.run(runtime.arun())

    assert runtime.context.latest(C).data.text == "c:a:x"


def test_chat_memory_runs_in_a_staged_pipeline():
    pipeline = _pipeline(
        [
            Stage(
                "one",
                [Binding(Binding("a", steps=[MakeA()]), consumes=[Consume(Seed)])],
            ),
            Stage(
                "two",
                [Binding(Binding("b", steps=[MakeB()]), consumes=[Consume(A)])],
            ),
            Stage(
                "three",
                [Binding(Binding("c", steps=[MakeC()]), consumes=[Consume(B)])],
            ),
        ]
    )
    store = SessionStore(InMemoryKVBackend())
    chat = Chat(
        pipeline=pipeline,
        store=store,
        memory=ChatMemory(message_type=Seed, keep=1),
    )

    for index in range(3):
        asyncio.run(chat.invoke(f"m{index}", session_id="s"))

    context = asyncio.run(store.open("s")).context
    assert len(context.list_artifacts(Seed)) <= 1


def test_tail_coverage_is_by_agent_name():
    first = Binding(Binding("a", steps=[MakeA()]), consumes=[Consume(Seed)])
    same_name = Binding(Binding("a", steps=[MakeA()]), consumes=[Consume(Seed)])
    stage = Stage("one", [first])
    runtime = Runtime(
        Context(resources=RuntimeResources()),
        agents=[first, same_name],
        turn_schedule=StagedSchedule([stage]),
    )
    runtime.context.create(Seed(text="x"))

    asyncio.run(runtime.arun())

    assert len(runtime.context.list_artifacts(A)) == 1


def test_staged_turn_drains_events_no_binding_consumes():
    pipeline = Pipeline(seed_type=Seed, answer_type=Unused)
    with pipeline.stage("produce"):
        pipeline.bind(ProduceUnused(), consumes=[Consume(Seed)])

    context = Context()
    context.create(Seed(text="x"))
    runtime = Runtime(context, pipeline=pipeline)
    asyncio.run(runtime.arun())

    assert len(context.list_artifacts(Unused)) == 1
    assert context.pending_events() == []
    assert runtime.outcome is RunOutcome.COMPLETED


def test_staged_turn_can_keep_unmatched_events_for_debugging():
    pipeline = Pipeline(seed_type=Seed, answer_type=Unused)
    with pipeline.stage("produce"):
        pipeline.bind(ProduceUnused(), consumes=[Consume(Seed)])

    context = Context()
    context.create(Seed(text="x"))
    runtime = Runtime(context, pipeline=pipeline, drain_unmatched_events=False)
    asyncio.run(runtime.arun())

    assert [event.artifact_type for event in context.pending_events()] == [Unused]


def test_staged_turn_saves_after_draining_unmatched_events():
    async def _run() -> None:
        pipeline = Pipeline(seed_type=Seed, answer_type=Unused)
        with pipeline.stage("produce"):
            pipeline.bind(ProduceUnused(), consumes=[Consume(Seed)])
        store = SessionStore(InMemoryKVBackend())
        session = await store.open("s", resources=RuntimeResources())
        session.context.create(Seed(text="x"))
        runtime = Runtime(session.context, session=session, pipeline=pipeline)
        await runtime.arun()

        loaded = await store.load_session("s")
        assert loaded is not None
        assert loaded.pending_events() == []

    asyncio.run(_run())


def test_post_turn_runs_once_after_the_schedule():
    calls: list[int] = []

    def post_turn(context: Context) -> None:
        calls.append(len(context.pending_events()))

    pipeline = _pipeline([Stage("one", [MakeA()])])
    context = Context()
    context.create(Seed(text="x"))
    runtime = Runtime(context, pipeline=pipeline, post_turn=post_turn)
    asyncio.run(runtime.arun())

    assert calls == [0]


def test_staged_validation_flags_an_edge_that_only_goes_backwards():
    class UseB(Step[C]):
        reads = (B,)

        async def run(self, b: B) -> C:
            return C(text=b.text)

    pipeline = Pipeline(seed_type=Seed, answer_type=C)
    with pipeline.stage("use"):
        pipeline.bind(UseB(), consumes=[Consume(B)])
    with pipeline.stage("produce"):
        pipeline.bind(MakeA(), consumes=[Consume(Seed)])
        pipeline.bind(MakeB(), consumes=[Consume(A)])

    report = pipeline.validate()

    issue = next(issue for issue in report.warnings if issue.code == "staged_dead_edge")
    assert issue.artifact == "B"
    assert "produce" in issue.agents


def test_staged_validation_allows_a_backwards_edge_with_reopen():
    class UseB(Step[C]):
        reads = (B,)

        async def run(self, b: B) -> C:
            return C(text=b.text)

    pipeline = Pipeline(seed_type=Seed, answer_type=C)
    with pipeline.stage("use", reopen=True):
        pipeline.bind(UseB(), consumes=[Consume(B)])
    with pipeline.stage("produce"):
        pipeline.bind(MakeA(), consumes=[Consume(Seed)])
        pipeline.bind(MakeB(), consumes=[Consume(A)])

    report = pipeline.validate()

    assert not any(issue.code == "staged_dead_edge" for issue in report.warnings)


def test_post_turn_changes_are_saved_with_per_commit():
    async def _run() -> None:
        pipeline = _pipeline([Stage("one", [MakeA()])])
        store = SessionStore(InMemoryKVBackend())
        session = await store.open("s", resources=RuntimeResources())
        session.context.create(Seed(text="x"))

        def post_turn(context: Context) -> None:
            context.create(B(text="post"), id="post:1")

        runtime = Runtime(
            session.context,
            session=session,
            pipeline=pipeline,
            post_turn=post_turn,
        )
        await runtime.arun()

        loaded = await store.load_session("s")
        assert loaded is not None
        assert loaded.get("post:1") is not None

    asyncio.run(_run())
