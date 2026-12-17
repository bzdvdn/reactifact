"""Subflow: a child agent on its own Context, with a trace link and provenance."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel
from reactifact import Artifact, Context, Flow, run_subflow
from reactifact.tracing import Tracer


class Question(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


class Final(BaseModel):
    text: str
    child_run_id: str
    parent_run_id: str
    child_outputs: int
    relations: int


async def child(question: Question) -> Answer:
    return Answer(text=question.text.upper())


CHILD_FLOW = Flow(name="child")
_child_question = CHILD_FLOW.input(Question)
_child_answer = CHILD_FLOW.node(
    child,
    inputs={"question": _child_question},
    name="child",
    provenance=None,
)
CHILD_FLOW.output(_child_answer)


async def parent(context: Context, question: Artifact[Question]) -> Final:
    result = await run_subflow(
        context,
        agents=CHILD_FLOW.groups,
        input=question,
        output_type=Answer,
        link="supported_by",
        source=question,
    )
    assert result.output is not None
    return Final(
        text=result.output.data.text,
        child_run_id=result.run_id,
        parent_run_id=result.parent_run_id,
        child_outputs=len(result.outputs),
        relations=len(result.context.relations()),
    )


PARENT_FLOW = Flow(name="parent")
_parent_question = PARENT_FLOW.input(Question)
_parent_final = PARENT_FLOW.node(
    parent,
    inputs={"question": _parent_question},
    name="parent",
    provenance=None,
)
PARENT_FLOW.output(_parent_final)


async def run_subflow_scene() -> dict[str, Any]:
    context = Context()
    context.create(Question(text="hello from subflow"), id="question:1")
    app = PARENT_FLOW.compile(tracer=Tracer(), validate=False)
    runtime = app.runtime(context)

    await runtime.arun()
    final = context.latest(Final)
    assert final is not None
    return {
        "final": final.data.text,
        "child_run_id": final.data.child_run_id,
        "parent_run_id": final.data.parent_run_id,
        "same_trace_link": final.data.parent_run_id == runtime.run_id,
        "child_outputs": final.data.child_outputs,
        "relations": final.data.relations,
    }
