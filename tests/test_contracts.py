"""Static contracts (`reactifact contracts`)."""

from __future__ import annotations

import json

from pydantic import BaseModel
from reactifact import RetryPolicy, Select, Step, tool
from reactifact.agent import Agent
from reactifact.cli import main
from reactifact.contracts import describe_contracts


class Question(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


@tool
async def search(query: str) -> str:
    """Search the knowledge base."""
    return query


class Answerer(Step):
    reads = (Question,)
    produces = (Answer,)
    tools = (search,)
    timeout = 5.0
    retry = RetryPolicy(max_attempts=2)

    async def run(self, question: Question) -> Answer:
        return Answer(text=question.text)


GROUPS = [Agent("answer", steps=[Answerer()])]


def test_contract_report_has_steps_consumes_and_tools():
    report = describe_contracts(GROUPS)
    group = report.agents[0]
    assert group.name == "answer"
    assert group.steps[0].consumes[0].artifact == "Question"
    assert group.steps[0].produces == ("Answer",)
    assert group.steps[0].tools[0].name == "search"
    assert group.steps[0].tools[0].description.startswith("Search")
    assert group.steps[0].timeout == 5.0
    assert group.steps[0].retry == {
        "max_attempts": 2,
        "backoff": 0.5,
        "max_backoff": None,
    }


def test_contract_markdown_and_json_render():
    report = describe_contracts(GROUPS)
    markdown = report.to_markdown()
    assert "reactifact contracts" in markdown
    assert "`Question`" in markdown
    assert "`Answer`" in markdown
    assert "`search`" in markdown
    assert "timeout: 5s" in markdown

    payload = json.loads(report.to_json())
    assert payload["agents"][0]["steps"][0]["produces"] == ["Answer"]
    assert payload["agents"][0]["produces"] == ["Answer"]

    graph = report.to_mermaid()
    assert graph.startswith("flowchart LR")
    assert 'G0["answer"]' in graph
    assert 'A0["Question"]' in graph
    assert "consumes" in graph and "produces" in graph
    assert "TRUNC" in report.to_mermaid(max_nodes=1, max_edges=0)


def test_contracts_cli(capsys):
    assert main(["contracts", "tests.test_contracts:GROUPS"]) == 0
    out = capsys.readouterr().out
    assert "## `answer`" in out
    assert "`search`" in out


def test_read_contract_exposes_gate_and_read_only():
    from reactifact import Agent, Consume, step

    @step(produces=Answer, on=Question)
    def make(trigger: Question, doc: Answer) -> Answer:
        return Answer(text=f"{trigger.text}:{doc.text}")

    report = describe_contracts([Agent(steps=[make], consumes=[Consume(Question)])])
    reads = report.to_dict()["agents"][0]["steps"][0]["reads"]
    selected = next(item for item in reads if item["artifact"] == "Answer")
    assert selected["gate"] is False
    assert selected["read_only"] is True


def test_step_contract_exposes_its_own_reaction():
    from reactifact import Agent, step

    @step(produces=Answer, on=Select[Question].by_field("text", "hello"))
    def make(trigger: Question) -> Answer:
        return Answer(text=trigger.text)

    report = describe_contracts([Agent(steps=[make])])
    step = report.agents[0].steps[0]
    assert [item.artifact for item in step.on] == ["Question"]
    assert step.on[0].condition == "text == 'hello'"
    payload = report.to_dict()["agents"][0]["steps"][0]
    assert payload["on"][0]["artifact"] == "Question"
    assert "- on: `Question` when text == 'hello'" in report.to_markdown()
