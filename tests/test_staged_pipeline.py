"""`StagedPipeline`: ordered stages, reactive within each stage, opt-in re-entry."""

from __future__ import annotations

import asyncio

from pydantic import BaseModel
from reactifact import (
    Agent,
    AgentBinding,
    Artifact,
    Chat,
    Consume,
    Context,
    Pipeline,
    PipelineRunner,
    ReactiveSchedule,
    RunConfig,
    RunOutcome,
    Runtime,
    RuntimeResources,
    Stage,
    StagedPipeline,
    StagedSchedule,
    Step,
)
from reactifact.chat import ChatMemory
from reactifact.checkpoints import InMemoryKVBackend
from reactifact.session import SessionStore


class Seed(BaseModel):
    text: str


class A(BaseModel):
    text: str


class B(BaseModel):
    text: str


class C(BaseModel):
    text: str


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


def _pipeline(stages: list[Stage]) -> StagedPipeline:
    return StagedPipeline(stages, seed_type=Seed, answer_type=C)


def test_staged_pipeline_flattens_agents_and_uses_a_staged_schedule():
    a = AgentBinding(Agent("a", steps=[MakeA()]), consumes=[Consume(Seed)])
    b = AgentBinding(Agent("b", steps=[MakeB()]), consumes=[Consume(A)])
    pipeline = _pipeline(
        [
            Stage("one", [a]),
            Stage("two", [b]),
        ]
    )

    assert pipeline.agents == [a, b]
    assert isinstance(pipeline.schedule(), StagedSchedule)
    assert isinstance(Pipeline(agents=[a, b]).schedule(), ReactiveSchedule)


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
                [AgentBinding(Agent("a", steps=[TrackA()]), consumes=[Consume(Seed)])],
            ),
            Stage(
                "two",
                [AgentBinding(Agent("b", steps=[TrackB()]), consumes=[Consume(A)])],
            ),
            Stage(
                "three",
                [AgentBinding(Agent("c", steps=[TrackC()]), consumes=[Consume(B)])],
            ),
        ]
    )
    runner = PipelineRunner(pipeline, config=RunConfig(resources=RuntimeResources()))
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
                [AgentBinding(Agent("a", steps=[MakeA()]), consumes=[Consume(Seed)])],
            ),
            Stage(
                "two",
                [
                    AgentBinding(
                        Agent(
                            "reader",
                            steps=[AlsoConsumesA()],
                        ),
                        consumes=[Consume(A)],
                    ),
                    AgentBinding(Agent("b", steps=[MakeB()]), consumes=[Consume(A)]),
                ],
            ),
        ]
    )
    runner = PipelineRunner(pipeline, config=RunConfig(resources=RuntimeResources()))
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
                    AgentBinding(Agent("a", steps=[MakeA()]), consumes=[Consume(Seed)]),
                    AgentBinding(
                        Agent("feedback", steps=[FeedBack()]), consumes=[Consume(B)]
                    ),
                ],
                reopen=True,
            ),
            Stage(
                "two",
                [AgentBinding(Agent("b", steps=[MakeB()]), consumes=[Consume(A)])],
            ),
        ]
    )
    runner = PipelineRunner(pipeline, config=RunConfig(resources=RuntimeResources()))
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

    pipeline = StagedPipeline(
        [
            Stage(
                "one",
                [AgentBinding(Agent("a", steps=[TrackA()]), consumes=[Consume(Seed)])],
            ),
            Stage(
                "two",
                [AgentBinding(Agent("b", steps=[TrackB()]), consumes=[Consume(A)])],
            ),
        ],
        seed_type=Seed,
        answer_type=B,
    )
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


def test_staged_pipeline_requires_stages():
    try:
        StagedPipeline([])
    except TypeError as exc:
        assert "stages" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("expected TypeError")


def test_stage_requires_agents():
    try:
        Stage("empty", [])
    except ValueError as exc:
        assert "agent" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("expected ValueError")


def test_staged_stop_reports_stopped() -> None:
    stage = Stage(
        "make", [AgentBinding(Agent("a", steps=[MakeA()]), consumes=[Consume(Seed)])]
    )
    runtime = Runtime(
        Context(),
        agents=list(stage.agents),
        schedule=StagedSchedule([stage]),
    )
    runtime.request_stop()

    asyncio.run(runtime.arun())

    assert runtime.outcome is RunOutcome.STOPPED


def test_second_staged_run_on_the_same_context_is_quiescent():
    one = Stage(
        "one", [AgentBinding(Agent("a", steps=[MakeA()]), consumes=[Consume(Seed)])]
    )
    two = Stage(
        "two", [AgentBinding(Agent("b", steps=[MakeB()]), consumes=[Consume(A)])]
    )
    runtime = Runtime(
        Context(resources=RuntimeResources()),
        agents=[*one.agents, *two.agents],
        schedule=StagedSchedule([one, two]),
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
                AgentBinding(
                    Agent("a", steps=[MakeFromSettings()]), consumes=[Consume(Settings)]
                )
            ],
            wake=wake,
        )
        runtime = Runtime(
            Context(resources=RuntimeResources()),
            agents=list(stage.agents),
            schedule=StagedSchedule([stage]),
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
                    AgentBinding(Agent("a", steps=[MakeA()]), consumes=[Consume(Seed)]),
                    AgentBinding(
                        Agent("early", steps=[AlsoConsumesA()]), consumes=[Consume(A)]
                    ),
                ],
            ),
            Stage(
                "two",
                [AgentBinding(Agent("b", steps=[MakeB()]), consumes=[Consume(A)])],
                wake="events",
            ),
        ]
    )
    result = PipelineRunner(
        pipeline, config=RunConfig(resources=RuntimeResources())
    ).run(Seed(text="x"))

    assert result.context.latest(C) is not None
    assert result.context.latest(B) is None


def test_runtime_agents_outside_stages_run_in_a_tail_stage():
    one = Stage(
        "one", [AgentBinding(Agent("a", steps=[MakeA()]), consumes=[Consume(Seed)])]
    )
    two = Stage(
        "two", [AgentBinding(Agent("b", steps=[MakeB()]), consumes=[Consume(A)])]
    )
    extra = AgentBinding(Agent("c", steps=[MakeC()]), consumes=[Consume(B)])
    runtime = Runtime(
        Context(resources=RuntimeResources()),
        agents=[*one.agents, *two.agents, extra],
        schedule=StagedSchedule([one, two]),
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
        [AgentBinding(Agent("a", steps=[MakeA()]), consumes=[Consume(Seed)])],
    )
    extra = AgentBinding(Agent("c", steps=[FromA()]), consumes=[Consume(A)])
    runtime = Runtime(
        Context(resources=RuntimeResources()),
        agents=[*stage.agents, extra],
        schedule=StagedSchedule([stage]),
    )
    runtime.context.create(Seed(text="x"))

    asyncio.run(runtime.arun())

    assert runtime.context.latest(C).data.text == "c:a:x"


def test_chat_memory_runs_in_a_staged_pipeline():
    pipeline = _pipeline(
        [
            Stage(
                "one",
                [AgentBinding(Agent("a", steps=[MakeA()]), consumes=[Consume(Seed)])],
            ),
            Stage(
                "two",
                [AgentBinding(Agent("b", steps=[MakeB()]), consumes=[Consume(A)])],
            ),
            Stage(
                "three",
                [AgentBinding(Agent("c", steps=[MakeC()]), consumes=[Consume(B)])],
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
    first = AgentBinding(Agent("a", steps=[MakeA()]), consumes=[Consume(Seed)])
    same_name = AgentBinding(Agent("a", steps=[MakeA()]), consumes=[Consume(Seed)])
    stage = Stage("one", [first])
    runtime = Runtime(
        Context(resources=RuntimeResources()),
        agents=[first, same_name],
        schedule=StagedSchedule([stage]),
    )
    runtime.context.create(Seed(text="x"))

    asyncio.run(runtime.arun())

    assert len(runtime.context.list_artifacts(A)) == 1
