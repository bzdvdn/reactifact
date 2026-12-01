"""viz rendering is deterministic and structurally sound."""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel
from reactifact import (
    Binding,
    Consume,
    Context,
    Patch,
    Pipeline,
    RuntimeResources,
    Select,
    Step,
    StepInvocation,
    step,
)
from reactifact.recipes import StatusMachine
from reactifact.tracing.models import (
    AgentSpan,
    ArtifactRef,
    LLMCall,
    RelationRef,
    RunTrace,
)
from reactifact.viz import (
    blueprint,
    context_to_mermaid,
    trace_provenance_to_mermaid,
    trace_to_mermaid,
)


class Question(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


class Turn(BaseModel):
    status: str = "new"


class Echo(Step[Answer]):
    artifact_type = Answer

    async def run(self, call: StepInvocation):
        return Patch().create(Answer(text="echo"))


class AdvanceTurn(StatusMachine[Turn]):
    terminal = frozenset()

    def next_status(self, state):
        return "done"


class DiagramAgent(Binding):
    name = "diagram"
    steps = [Echo(), AdvanceTurn()]


class FanOutStep(Step):
    reads = (Question,)
    produces = (Answer, Turn)

    async def run(self, question: Question) -> Answer:
        return Answer(text=question.text)


class StepDiagramAgent(Binding):
    name = "stepy"
    steps = [FanOutStep()]


def test_blueprint_renders_agents_consumes_and_produces():
    diagram = blueprint([Binding(DiagramAgent(), consumes=[Consume(Question)])])
    assert diagram.startswith("flowchart LR")
    assert "diagram" in diagram
    assert "Consume" in diagram
    assert diagram.count("Question") >= 1
    assert diagram.count("Answer") >= 1
    assert diagram.count("Turn") >= 1
    assert "lifecycle" in diagram  # StatusMachine-style edge, not "creates"


def test_blueprint_renders_all_types_of_a_step_style_group():
    """Declarative steps: every produced type and every step consume is drawn."""
    diagram = blueprint([StepDiagramAgent()])
    assert "stepy" in diagram
    assert "FanOutStep" in diagram
    assert "Question" in diagram  # consumed by the step, not by agent.consumes
    assert "Answer" in diagram
    assert "Turn" in diagram
    assert diagram.count("Consume") == 1
    assert diagram.count("creates") == 2


def test_blueprint_uses_a_function_step_name_not_the_internal_class():
    @step(reads=Question, produces=Answer)
    async def echo_step(question: Question) -> Answer:
        return Answer(text=question.text)

    diagram = blueprint(
        [Binding(Binding("fn", steps=[echo_step]), consumes=[Consume(Question)])]
    )

    assert "echo_step" in diagram
    assert "_FunctionStep" not in diagram


def test_context_to_mermaid_groups_artifacts_and_relations():
    ctx = Context(resources=RuntimeResources())
    q = ctx.create(Question(text="what is the answer?"))
    a = ctx.create(Answer(text="42"))
    ctx.link(a.id, "supported_by", q.id)
    diagram = context_to_mermaid(ctx)
    assert diagram.startswith("flowchart TD")
    assert 'subgraph T0["Question"]' in diagram
    assert 'subgraph T1["Answer"]' in diagram
    assert '-->|"supported_by"|' in diagram
    assert "Question" in diagram and "Answer" in diagram


def test_context_to_mermaid_limit_restricts_relations():
    ctx = Context(resources=RuntimeResources())
    q = ctx.create(Question(text="q"))
    a = ctx.create(Answer(text="a"))
    ctx.link(a.id, "supported_by", q.id)
    diagram = context_to_mermaid(ctx, limit=1)
    assert '-->|"supported_by"|' not in diagram  # the second artifact is hidden


def test_trace_to_mermaid_sequence_with_llm():
    trace = RunTrace(
        id="run-1",
        outcome="completed",
        duration_ms=123.0,
        spans=[
            AgentSpan(
                agent="searcher",
                event_type="SearchDone",
                reads=[],
                writes=[_ref("ref:1:q")],
                llm_calls=[],
                latency_ms=10.0,
            ),
            AgentSpan(
                agent="verifier",
                event_type="Evidence",
                reads=[_ref("ev:1")],
                writes=[_ref("claim:1")],
                llm_calls=[
                    LLMCall(
                        model="deepseek-chat",
                        prompt_tokens=12,
                        completion_tokens=31,
                        latency_ms=80.0,
                    )
                ],
                latency_ms=90.0,
            ),
        ],
    )
    diagram = trace_to_mermaid(trace)
    assert diagram.startswith("sequenceDiagram")
    assert "participant RT as Runtime" in diagram
    assert '"searcher"' in diagram
    assert "SearchDone" in diagram
    assert "RT->>A1: SearchDone" in diagram
    assert "LLM (recording)" in diagram
    assert "A2->>LL: deepseek-chat · 12 in → 31 out · 80 ms" in diagram
    assert "A2-->>RT: 1 write · 1 read · 90 ms" in diagram
    assert "outcome=completed" in diagram


def _ref(artifact_id: str) -> ArtifactRef:
    return ArtifactRef(
        artifact_id=artifact_id,
        op_type="create",
        data_type="dummy.Dummy",
        data="{}",
    )


def test_trace_provenance_renders_nodes_and_edges():
    trace = RunTrace(
        id="run-1",
        outcome="completed",
        spans=[
            AgentSpan(
                agent="answerer",
                event_type="Answer",
                writes=[
                    ArtifactRef(artifact_id="answer:q1", data_type="example.Answer"),
                    ArtifactRef(artifact_id="claim:1", data_type="example.Claim"),
                    ArtifactRef(artifact_id="ev:1", data_type="example.Evidence"),
                ],
                relations=[
                    RelationRef(
                        source_id="answer:q1",
                        relation="supported_by",
                        target_id="claim:1",
                        source_type="Answer",
                        target_type="Claim",
                    ),
                    RelationRef(
                        source_id="claim:1",
                        relation="derived_from",
                        target_id="ev:1",
                        source_type="Claim",
                        target_type="Evidence",
                    ),
                ],
            )
        ],
    )
    diagram = trace_provenance_to_mermaid(trace)
    assert diagram.startswith("flowchart TD")
    assert "Answer:answer:q1" in diagram
    assert "Evidence:ev:1" in diagram
    assert '-->|"supported_by"|' in diagram
    assert '-->|"derived_from"|' in diagram


def test_trace_provenance_empty_is_graceful():
    trace = RunTrace(id="run-empty", outcome="completed")
    diagram = trace_provenance_to_mermaid(trace)
    assert diagram.startswith("flowchart TD")
    assert "no provenance recorded" in diagram


class Trigger(BaseModel):
    text: str


class Doc(BaseModel):
    text: str


class Out(BaseModel):
    text: str


@step
def make(t: Trigger, doc: Annotated[Doc, Select.data_only()]) -> Out:
    return Out(text=f"{t.text}:{doc.text}")


def test_pipeline_mermaid_uses_binding_consumes_not_data_only_step_inputs():
    pipeline = Pipeline(seed_type=Trigger, answer_type=Out, name="viz")
    pipeline.mount(Binding(steps=[make], consumes=[Consume(Trigger)], name="make"))

    diagram = pipeline.mermaid()

    assert "Trigger" in diagram
    assert "Doc" not in diagram
