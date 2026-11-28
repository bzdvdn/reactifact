import asyncio

import pytest
from pydantic import BaseModel
from reactifact import Agent, AgentBinding, Consume, Context, Patch, Runtime, Step


class Input(BaseModel):
    text: str


class Output(BaseModel):
    text: str


# --- Imperative agent (as before, run is overridden) ---
class SimpleAgent(Agent):
    steps = [Step(Output)]

    async def run(self, event, context):
        data = context.get(event.artifact_id)
        if data is None:
            return None
        return Patch().create(Output(text=data.data.text.upper()))


def test_auto_triggers_from_consumes():
    ctx = Context()
    runtime = Runtime(
        ctx, agents=[AgentBinding(SimpleAgent(), consumes=[Consume(Input)])]
    )

    agent = runtime.agents[0]
    assert len(agent.triggers) == 2  # created and updated

    ctx.create(Input(text="hello"))
    asyncio.run(runtime.arun())

    outputs = ctx.list_artifacts(Output)
    assert len(outputs) == 1
    assert outputs[0].data.text == "HELLO"


# --- Declarative agent (automatic run based on Step) ---
async def make_upper(context, inputs):
    if not inputs:
        return []
    return [Output(text=inputs[0].data.text.upper())]


def test_produce_factory_kwarg_was_removed():
    """`Step(..., factory=...)` (deprecated since 0.5) is gone entirely as
    of the 1.0 API freeze — use the `@step` decorator instead."""
    with pytest.raises(TypeError):
        Step(Output, factory=make_upper)  # type: ignore[call-arg]


class Extra(BaseModel):
    text: str


class MultiCreateProduce(Step[Output]):
    """A single produce whose body legitimately writes two artifact types —
    the case `also_creates` exists for."""

    produces = (Output, Extra)

    async def run(self, call):
        if not call.inputs:
            return None
        call.effects.create(Output(text=call.inputs[0].data.text.upper()))
        call.effects.create(Extra(text=call.inputs[0].data.text.lower()))


class UndeclaredMultiCreateProduce(Step[Output]):
    """Same body, but `Extra` is never declared — must be rejected."""

    artifact_type = Output

    async def run(self, call):
        if not call.inputs:
            return None
        call.effects.create(Output(text=call.inputs[0].data.text.upper()))
        call.effects.create(Extra(text=call.inputs[0].data.text.lower()))


def test_also_creates_widens_the_agents_allowed_create_types():
    class MultiAgent(Agent):
        steps = [MultiCreateProduce()]

    ctx = Context()
    runtime = Runtime(
        ctx, agents=[AgentBinding(MultiAgent(), consumes=[Consume(Input)])]
    )
    ctx.create(Input(text="hello"))
    asyncio.run(runtime.arun())

    assert [o.data.text for o in ctx.list_artifacts(Output)] == ["HELLO"]
    assert [e.data.text for e in ctx.list_artifacts(Extra)] == ["hello"]


def test_create_of_an_undeclared_type_is_rejected_even_without_also_creates():
    class UndeclaredMultiAgent(Agent):
        steps = [UndeclaredMultiCreateProduce()]

    ctx = Context()
    runtime = Runtime(
        ctx, agents=[AgentBinding(UndeclaredMultiAgent(), consumes=[Consume(Input)])]
    )
    ctx.create(Input(text="hello"))
    with pytest.raises(ValueError, match="not declared in produces"):
        asyncio.run(runtime.arun())


class Passive(BaseModel):
    """Read as an input but should never wake the agent on its own —
    `Consume(wakes=False)`."""

    text: str


class RecordMixed(Step[Output]):
    artifact_type = Output

    async def run(self, call):
        call.effects.create(
            Output(text=",".join(sorted(i.data.text for i in call.inputs)))
        )


class MixedAgent(Agent):
    steps = [RecordMixed()]


def test_consume_wakes_false_feeds_inputs_without_triggering():
    """For the declarative style (`consumes`/`produces`), `Consume(wakes=False)`
    decouples "what wakes me" from "what I read" without reaching for
    `Agent`'s separate `triggers=` override (still there, but meant for the
    imperative `run()`-override style with no `consumes` at all)."""
    ctx = Context()
    runtime = Runtime(
        ctx,
        agents=[
            AgentBinding(
                MixedAgent(), consumes=[Consume(Input), Consume(Passive, wakes=False)]
            )
        ],
    )
    agent = runtime.agents[0]

    assert len(agent.triggers) == 2  # created+updated, from Input only
    assert all(t.artifact_type is Input for t in agent.triggers)

    ctx.create(Passive(text="p"))
    asyncio.run(runtime.arun())
    assert ctx.list_artifacts(Output) == []  # Passive alone never wakes the agent

    ctx.create(Input(text="i"))
    asyncio.run(runtime.arun())
    outputs = ctx.list_artifacts(Output)
    assert len(outputs) == 1
    assert (
        outputs[0].data.text == "i,p"
    )  # Passive was still read once Input woke the agent


def test_debounce_without_wakes_is_rejected():
    """`debounce=True` only means anything for a `Consume` that also wakes
    the agent — the combination with `wakes=False` is meaningless, not a
    valid "quiet debounce" mode, so it's rejected at construction time
    rather than silently doing nothing."""
    with pytest.raises(ValueError, match="meaningless"):
        Consume(Input, wakes=False, debounce=True)


class MarkerBase(BaseModel):
    text: str


class MarkerChildA(MarkerBase):
    pass


class MarkerChildB(MarkerBase):
    pass


class BaseRecorder(Agent):
    steps = [Step(Output)]

    async def run(self, event, context):
        artifact = context.get(event.artifact_id)
        if artifact is None:
            return None
        return Patch().create(Output(text=type(artifact.data).__name__))


def test_consume_by_base_wakes_on_subclasses():
    ctx = Context()
    runtime = Runtime(
        ctx,
        agents=[AgentBinding(BaseRecorder(), consumes=[Consume.by_base(MarkerBase)])],
    )

    ctx.create(MarkerChildA(text="a"))
    asyncio.run(runtime.arun())

    outputs = ctx.list_artifacts(Output)
    assert [o.data.text for o in outputs] == ["MarkerChildA"]


def test_exact_consume_does_not_wake_on_subclasses():
    class ExactRecorder(BaseRecorder):
        consumes = [Consume(MarkerBase)]

    ctx = Context()
    runtime = Runtime(ctx, agents=[ExactRecorder()])

    ctx.create(MarkerChildA(text="a"))
    asyncio.run(runtime.arun())

    assert ctx.list_artifacts(Output) == []


def test_consume_by_base_reads_all_subclass_artifacts():
    class Collector(Agent):
        steps = [Step(Output)]

        async def run(self, event, context):
            texts = ",".join(a.data.text for a in context.list_artifacts(MarkerBase))
            return Patch().create(Output(text=texts))

    ctx = Context()
    runtime = Runtime(
        ctx, agents=[AgentBinding(Collector(), consumes=[Consume.by_base(MarkerBase)])]
    )
    ctx.create(MarkerChildA(text="a"))
    ctx.create(MarkerChildB(text="b"))
    asyncio.run(runtime.arun())

    assert ctx.list_artifacts(Output)[-1].data.text == "a,b"


@pytest.mark.parametrize("attr", ["consumes", "reacts_to", "also_creates"])
def test_removed_step_attributes_fail_loudly(attr):
    """0.30 removed these step-level declarations; a stale class attr must not
    be silently ignored (it would drop conditions/lifecycle semantics)."""
    old_step = type("OldStep", (Step,), {attr: (Input,), "produces": (Output,)})
    with pytest.raises(TypeError, match=attr):
        old_step()
