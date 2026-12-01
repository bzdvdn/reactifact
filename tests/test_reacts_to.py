import asyncio

from pydantic import BaseModel
from reactifact import Binding, Consume, Context, Step, step
from reactifact.runtime import Runtime


class ResolvedDocuments(BaseModel):
    query_id: str
    text: str


class DecisionReply(BaseModel):
    query_id: str
    route_action: str
    text: str


class DraftAnswer(BaseModel):
    query_id: str
    source: str


class FinalizeWithDocuments(Step[DraftAnswer]):
    """Same output type as DirectFinalize below, but reacts only to
    ResolvedDocuments — the exact case that rules out reusing
    `artifact_type` for both directions."""

    artifact_type = DraftAnswer
    reads = (ResolvedDocuments,)

    async def run(self, call):
        call.effects.create(
            DraftAnswer(query_id=call.trigger.data.query_id, source="documents")
        )


class DirectFinalize(Step[DraftAnswer]):
    artifact_type = DraftAnswer
    reads = (DecisionReply,)

    async def run(self, call):
        call.effects.create(
            DraftAnswer(query_id=call.trigger.data.query_id, source="direct")
        )


class FinalAgent(Binding):
    steps = [FinalizeWithDocuments(), DirectFinalize()]


def test_each_produce_only_runs_for_its_own_reacts_to_type():
    ctx = Context()
    runtime = Runtime(
        ctx,
        agents=[
            Binding(
                FinalAgent(),
                consumes=[
                    Consume(ResolvedDocuments),
                    Consume.by_field(DecisionReply, "route_action", "final"),
                ],
            )
        ],
    )

    ctx.create(ResolvedDocuments(query_id="q1", text="doc"))
    asyncio.run(runtime.arun())

    drafts = ctx.list_artifacts(DraftAnswer)
    assert len(drafts) == 1
    assert drafts[0].data.source == "documents"


def test_the_other_reacts_to_type_runs_the_other_produce_only():
    ctx = Context()
    runtime = Runtime(
        ctx,
        agents=[
            Binding(
                FinalAgent(),
                consumes=[
                    Consume(ResolvedDocuments),
                    Consume.by_field(DecisionReply, "route_action", "final"),
                ],
            )
        ],
    )

    ctx.create(DecisionReply(query_id="q1", route_action="final", text="reply"))
    asyncio.run(runtime.arun())

    drafts = ctx.list_artifacts(DraftAnswer)
    assert len(drafts) == 1
    assert drafts[0].data.source == "direct"


class UnrestrictedRecorder(Step[DraftAnswer]):
    """No `reacts_to` at all — must run on every matching event, unchanged
    from pre-`reacts_to` behavior."""

    artifact_type = DraftAnswer

    async def run(self, call):
        call.effects.create(DraftAnswer(query_id="q1", source="unrestricted"))


class UnrestrictedAgent(Binding):
    steps = [UnrestrictedRecorder()]


def test_reacts_to_none_is_unrestricted_by_default():
    ctx = Context()
    runtime = Runtime(
        ctx,
        agents=[
            Binding(
                UnrestrictedAgent(),
                consumes=[Consume(ResolvedDocuments), Consume(DecisionReply)],
            )
        ],
    )

    ctx.create(ResolvedDocuments(query_id="q1", text="doc"))
    asyncio.run(runtime.arun())
    ctx.create(DecisionReply(query_id="q1", route_action="x", text="reply"))
    asyncio.run(runtime.arun())

    assert len(ctx.list_artifacts(DraftAnswer)) == 2


class SingleTypeReactor(Step[DraftAnswer]):
    """`consumes=` passed as a bare single type at the constructor call site."""

    artifact_type = DraftAnswer

    def __init__(self):
        super().__init__(reads=ResolvedDocuments)

    async def run(self, call):
        call.effects.create(DraftAnswer(query_id="q1", source="single-type"))


class SingleTypeAgent(Binding):
    steps = [SingleTypeReactor()]


def test_consumes_accepts_a_bare_single_type_at_the_constructor():
    ctx = Context()
    runtime = Runtime(
        ctx,
        agents=[
            Binding(
                SingleTypeAgent(),
                consumes=[Consume(ResolvedDocuments), Consume(DecisionReply)],
            )
        ],
    )

    ctx.create(DecisionReply(query_id="q1", route_action="x", text="reply"))
    asyncio.run(runtime.arun())
    assert ctx.list_artifacts(DraftAnswer) == []  # wrong type, didn't react

    ctx.create(ResolvedDocuments(query_id="q1", text="doc"))
    asyncio.run(runtime.arun())
    assert len(ctx.list_artifacts(DraftAnswer)) == 1


@step(DraftAnswer, reads=(ResolvedDocuments,))
def decorated_reactor(call):
    return DraftAnswer(query_id=call.trigger.data.query_id, source="decorated")


class DecoratedAgent(Binding):
    steps = [decorated_reactor]


def test_produce_decorator_accepts_reacts_to():
    ctx = Context()
    runtime = Runtime(
        ctx,
        agents=[
            Binding(
                DecoratedAgent(),
                consumes=[Consume(ResolvedDocuments), Consume(DecisionReply)],
            )
        ],
    )

    ctx.create(DecisionReply(query_id="q1", route_action="x", text="reply"))
    asyncio.run(runtime.arun())
    assert ctx.list_artifacts(DraftAnswer) == []  # wrong type, didn't react

    ctx.create(ResolvedDocuments(query_id="q1", text="doc"))
    asyncio.run(runtime.arun())
    drafts = ctx.list_artifacts(DraftAnswer)
    assert len(drafts) == 1
    assert drafts[0].data.source == "decorated"
