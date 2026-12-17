"""`recipes.llm_step`: a typed structured-output agent as a real Step."""

from __future__ import annotations

import asyncio

from pydantic import BaseModel
from reactifact import Application, Context, RunConfig, RuntimeResources
from reactifact._pipeline import Pipeline
from reactifact.providers import LLMProvider, LLMRequest, LLMResponse, LLMResponseChunk
from reactifact.recipes import llm_step


class Question(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


class ScriptedLLM(LLMProvider):
    def __init__(self, responses: list[str]):
        self.responses = list(responses)
        self.calls: list[LLMRequest] = []

    async def complete(self, request: LLMRequest) -> LLMResponse:
        self.calls.append(request)
        text = self.responses.pop(0) if self.responses else "{}"
        return LLMResponse(text=text)

    async def stream(self, request: LLMRequest):
        yield LLMResponseChunk(text="")


def _app(llm: LLMProvider, *, prompt=None):
    pipeline = Pipeline(seed_type=Question, answer_type=Answer, name="qa")
    pipeline.on(
        Question,
        llm_step(
            "Answer in one short sentence.",
            consumes=Question,
            produces=Answer,
            prompt=prompt,
        ),
        name="answer",
    )
    return Application(
        pipeline,
        validate=False,
        config=RunConfig(resources=RuntimeResources(llm=llm)),
    )


def test_llm_step_is_a_real_pipeline_step_with_provenance_and_stable_id():
    llm = ScriptedLLM(['{"text":"HELLO"}'])
    app = _app(llm, prompt=lambda q: q.text)
    ctx = Context(resources=RuntimeResources(llm=llm))
    ctx.create(Question(text="hello"), id="question:1")

    result = asyncio.run(app.arun_context(ctx))
    assert result.outcome.value == "completed"
    answer = result.context.latest(Answer)
    assert answer is not None
    assert answer.data.text == "HELLO"
    assert answer.id == "answer:question:1"
    assert result.context.related(answer.id, "derived_from")
    assert llm.calls[0].messages[-1].content.endswith("hello")


def test_llm_step_default_prompt_reads_text_field():
    llm = ScriptedLLM(['{"text":"ok"}'])
    result = asyncio.run(_app(llm).arun(Question(text="hello")))
    answer = result.context.latest(Answer)
    assert answer is not None
    assert answer.data.text == "ok"
    assert llm.calls[0].messages[-1].content.endswith("hello")


def test_llm_step_returns_no_artifact_without_usable_reply():
    llm = ScriptedLLM(["not json", "still not json"])
    result = asyncio.run(_app(llm, prompt=lambda q: q.text).arun(Question(text="hi")))
    assert result.context.latest(Answer) is None


def test_llm_step_stable_id_is_single_artifact_on_reentry():
    llm = ScriptedLLM(['{"text":"first"}', '{"text":"second"}'])
    app = _app(llm, prompt=lambda q: q.text)
    ctx = Context(resources=RuntimeResources(llm=llm))
    ctx.create(Question(text="hello"), id="question:1")
    first = asyncio.run(app.arun_context(ctx))
    answer = first.context.latest(Answer)
    assert answer is not None
    assert answer.data.text == "first"
    assert answer.id == "answer:question:1"

    second = asyncio.run(app.arun_context(ctx))
    assert len(second.context.list_artifacts(Answer)) == 1
    assert second.context.latest(Answer).id == answer.id  # type: ignore[union-attr]
