"""0.25 ergonomics: scope=, Unscoped, CurrentRequest, side-effect steps, TurnContext."""

from __future__ import annotations

import asyncio
from typing import Annotated

from pydantic import BaseModel
from reactifact import Artifact, Context, CurrentRequest, Effects
from reactifact._group import Group
from reactifact._step import Latest, Step, StepInvocation, Unscoped, step
from reactifact.recipes.conversation import TurnContext, add_turn_context
from reactifact.runtime import Runtime


class Question(BaseModel):
    query_id: str = ""
    text: str


class Doc(BaseModel):
    query_id: str = ""
    text: str


class Answer(BaseModel):
    query_id: str = ""
    text: str


class Recall(BaseModel):
    query_id: str
    texts: list[str]


class Digest(BaseModel):
    query_id: str = ""
    text: str


def test_function_step_accepts_scope_and_unscoped_history():
    seen: list[list[str]] = []

    @step(select=Question, produces=Answer, scope="query_id")
    async def compose(
        question: Question,
        docs: list[Doc],
        answers: Annotated[list[Artifact[Answer]], Unscoped()],
    ) -> Answer:
        seen.append([a.data.text for a in answers])
        return Answer(
            query_id=question.query_id,
            text="+".join(doc.text for doc in docs),
        )

    context = Context()
    context.create(Question(query_id="q1", text="one"))
    context.create(Question(query_id="q2", text="two"))
    context.create(Doc(query_id="q1", text="a"))
    context.create(Doc(query_id="q2", text="b"))
    context.create(Answer(query_id="q1", text="old-answer"))

    asyncio.run(Runtime(context, steps=[compose]).arun())

    answers = {a.data.query_id: a.data.text for a in context.list_artifacts(Answer)}
    assert answers["q1"] == "a"
    assert answers["q2"] == "b"
    # The unscoped history saw the old answer on both turns.
    assert seen and all("old-answer" in texts for texts in seen)


def test_step_constructor_accepts_scope():
    class Compose(Step):
        produces = (Answer,)
        select = (Question, Doc)
        deletes = ()

        async def run(
            self, question: Question, docs: list[Doc], effects: Effects
        ) -> None:
            effects.create(
                Answer(
                    query_id=question.query_id,
                    text="+".join(doc.text for doc in docs),
                )
            )

    compose = Compose(scope="query_id")
    context = Context()
    context.create(Question(query_id="q1", text="one"))
    context.create(Question(query_id="q2", text="two"))
    context.create(Doc(query_id="q1", text="a"))
    context.create(Doc(query_id="q2", text="b"))

    asyncio.run(Runtime(context, steps=[compose]).arun())

    answers = {a.data.query_id: a.data.text for a in context.list_artifacts(Answer)}
    assert answers == {"q1": "a", "q2": "b"}


def test_current_request_is_injected_by_type():
    @step(select=Question, produces=Answer)
    def answer(question: Question, request: CurrentRequest) -> Answer:
        return Answer(text=f"{request['tenant']}:{question.text}")

    context = Context()
    context.create(Question(text="hi"))
    asyncio.run(Runtime(context, steps=[answer]).arun(request={"tenant": "acme"}))
    assert context.latest(Answer).data.text == "acme:hi"


def test_side_effect_only_step_allows_empty_produces_and_reports_deletes():
    class Cleanup(Step):
        produces = ()
        deletes = (Answer,)
        select = (Question,)

        async def run(self, context: Context, effects: Effects) -> None:
            for artifact in context.list_artifacts(Answer):
                effects.delete(artifact)

    context = Context()
    context.create(Question(text="go"))
    context.create(Answer(text="old"))
    asyncio.run(Runtime(context, steps=[Cleanup()]).arun())
    assert context.latest(Answer) is None

    from reactifact.contracts import describe_contracts

    report = describe_contracts([Group(steps=[Cleanup()])]).to_dict()
    step_contract = report["agents"][0]["steps"][0]
    assert step_contract["produces"] == []
    assert step_contract["deletes"] == ["Answer"]


def test_decorated_side_effect_step_can_declare_empty_produces():
    @step(select=Question, produces=())
    async def cleanup(call: StepInvocation) -> None:
        for artifact in call.context.list_artifacts(Answer):
            call.effects.delete(artifact)

    context = Context()
    context.create(Question(text="go"))
    context.create(Answer(text="old"))
    asyncio.run(Runtime(context, steps=[cleanup]).arun())
    assert context.latest(Answer) is None


def test_step_progress_property_publishes_events():
    class ProgressStep(Step):
        produces = (Answer,)
        select = (Question,)

        async def run(self, question: Question) -> Answer:
            self.progress("working", count=1)
            return Answer(text=question.text)

    context = Context()
    context.create(Question(text="hi"))
    queue = context.subscribe()
    asyncio.run(Runtime(context, steps=[ProgressStep()]).arun())
    events = []
    while not queue.empty():
        events.append(queue.get_nowait())
    context.unsubscribe(queue)
    assert any(event.message == "working" for event in events)


def test_latest_unscoped_reads_across_turns():
    @step(select=Question, produces=Answer, scope="query_id")
    def read_latest(
        question: Question,
        digest: Annotated[Digest, Latest(), Unscoped()],
    ) -> Answer:
        return Answer(
            query_id=question.query_id,
            text=digest.text if digest is not None else "none",
        )

    context = Context()
    context.create(Question(query_id="q1", text="one"))
    context.create(Digest(query_id="q2", text="other turn"))
    asyncio.run(Runtime(context, steps=[read_latest]).arun())
    assert context.latest(Answer).data.text == "other turn"


def test_chat_reply_projects_the_latest_answer_and_metadata():
    from reactifact.chat import ChatReply

    context = Context()
    answer = context.create(Answer(query_id="q1", text="raw"))
    reply = ChatReply(
        Answer,
        render=lambda data: data.text.upper(),
        extra=lambda artifact: {
            "answer_id": artifact.id,
            "sources": artifact.data.query_id,
        },
        empty={"reply": "empty", "waiting": False},
    )
    payload = reply.build(context, "q1")
    assert payload == {
        "reply": "RAW",
        "waiting": False,
        "answer_id": answer.id,
        "sources": "q1",
    }
    assert reply.build(context, "missing") == {"reply": "empty", "waiting": False}


def test_transcript_state_supports_content_and_artifact_metadata():
    from reactifact.recipes.conversation import MessageSpec, Transcript

    transcript = Transcript(
        [
            MessageSpec(
                Question,
                "user",
                state_field="content",
                artifact_meta=lambda artifact: {
                    "id": artifact.id,
                    "type": "user",
                },
            ),
            MessageSpec(
                Answer,
                "assistant",
                state_field="content",
                artifact_meta=lambda artifact: {
                    "id": artifact.id,
                    "query_id": artifact.data.query_id,
                    "type": "assistant",
                },
            ),
        ]
    )
    context = Context()
    question = context.create(Question(text="hello"))
    answer = context.create(Answer(text="hi"))
    state = transcript.state(context)
    assert state["messages"][0] == {
        "role": "user",
        "content": "hello",
        "at": question.created_at.isoformat(),
        "id": question.id,
        "type": "user",
    }
    assert state["messages"][1]["content"] == "hi"
    assert state["messages"][1]["id"] == answer.id
    assert state["messages"][1]["query_id"] == ""


def test_add_turn_context_builds_window_previous_query_and_digest():
    from reactifact import Flow

    flow = Flow("turn")
    question = flow.input(Question)
    add_turn_context(
        flow,
        source=question,
        user_type=Question,
        assistant_type=Answer,
        window=None,
    )
    app = flow.compile(validate=False)

    context = Context()
    q1 = context.create(Question(text="first question"))
    runtime = app.runtime(context)
    asyncio.run(runtime.arun())
    assert context.get(f"turn:{q1.id}").data.previous_query is None
    context.create(Answer(text="first answer"))
    context.create(Digest(text="rolling summary"), id="digest")
    q2 = context.create(Question(text="and second?"))
    asyncio.run(runtime.arun())
    data = context.get(f"turn:{q2.id}").data
    assert isinstance(data, TurnContext)
    assert data.query == "and second?"
    assert data.previous_query == "first question"
    assert data.digest == "rolling summary"
    assert data.is_follow_up is True
    assert [m.text for m in data.history] == [
        "first question",
        "first answer",
        "and second?",
    ]


def test_add_turn_context_supports_typed_payload_and_custom_ids():
    from reactifact import Flow

    class CustomContext(TurnContext):
        prior_question: str = ""

    def build(facts):
        return CustomContext(
            turn_id=facts.trigger.id,
            query_id=facts.query_id,
            query=facts.query,
            prior_question=facts.previous_query or "",
        )

    flow = Flow("turn")
    question = flow.input(Question)
    add_turn_context(
        flow,
        source=question,
        user_type=Question,
        artifact_type=CustomContext,
        build=build,
        id_prefix="ctx",
        ensure=True,
        window=None,
    )
    app = flow.compile(validate=False)
    context = Context()
    context.create(Question(text="first"))
    second = context.create(Question(text="second"))
    asyncio.run(app.runtime(context).arun())
    current = context.get(f"ctx:{second.id}")
    assert current is not None
    assert isinstance(current.data, CustomContext)
    assert current.data.prior_question == "first"
