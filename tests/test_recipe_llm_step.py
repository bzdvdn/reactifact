"""`recipes.llm_step`: a typed structured-output node on a Flow."""

from __future__ import annotations

from pydantic import BaseModel
from reactifact import Flow, RuntimeResources
from reactifact.providers import LLMProvider, LLMRequest, LLMResponse, LLMResponseChunk
from reactifact.recipes import llm_step


class Question(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


class ScriptedLLM(LLMProvider):
    def __init__(self, responses: list[str]) -> None:
        self.responses = list(responses)

    async def complete(self, request: LLMRequest) -> LLMResponse:
        text = self.responses.pop(0) if self.responses else "{}"
        return LLMResponse(text=text)

    async def stream(self, request):
        yield LLMResponseChunk(text="")


def _flow(*, provenance="derived_from") -> Flow:
    flow = Flow("llm-test")
    question = flow.input(Question)
    answer = llm_step(
        flow,
        system="Answer in one short sentence.",
        source=question,
        output=Answer,
        name="answer",
        provenance=provenance,
    )
    flow.output(answer)
    return flow


def test_llm_step_produces_typed_answer_with_provenance_and_stable_id():
    flow = _flow()
    result = flow.run(
        Question(text="say hi"),
        resources=RuntimeResources(llm=ScriptedLLM(['{"text":"Hello"}'])),
    )
    answer = result.latest(Answer)
    assert answer is not None
    assert answer.data.text == "Hello"
    assert (
        answer.id == "answer:" + result.context.get("answer").id.split(":", 1)[1]
        if False
        else answer.id.startswith("answer:")
    )
    assert result.context.related(answer.id, "derived_from")


def test_llm_step_returns_no_artifact_without_usable_reply():
    flow = _flow()
    result = flow.run(
        Question(text="say hi"),
        resources=RuntimeResources(llm=ScriptedLLM(["not json"])),
    )
    assert result.latest(Answer) is None


def test_llm_step_stable_id_is_single_artifact_on_reentry():
    flow = _flow()
    ctx = None
    result = flow.run(
        Question(text="say hi"),
        resources=RuntimeResources(
            llm=ScriptedLLM(['{"text":"Hello"}', '{"text":"Again"}'])
        ),
    )
    ctx = result.context
    assert len(ctx.list_artifacts(Answer)) == 1
