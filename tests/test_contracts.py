"""Static contracts (`reactifact contracts`)."""

from __future__ import annotations

import json

from pydantic import BaseModel
from reactifact import RetryPolicy, tool
from reactifact._group import Group
from reactifact._step import Step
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
    select = (Question,)
    produces = (Answer,)
    tools = (search,)
    timeout = 5.0
    retry = RetryPolicy(max_attempts=2)

    async def run(self, question: Question) -> Answer:
        return Answer(text=question.text)


GROUPS = [Group("answer", steps=[Answerer()])]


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
    assert report.wiring is not None
    assert report.wiring.steps[0].step == "Answerer"
    assert report.wiring.artifacts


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
    assert payload["wiring"]["steps"][0]["step"] == "Answerer"
    assert "## Wiring" in markdown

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


def test_read_contract_exposes_required_inputs():
    from reactifact import Consume
    from reactifact._group import Group
    from reactifact._step import step

    @step(produces=Answer)
    def make(trigger: Question, doc: Answer) -> Answer:
        return Answer(text=f"{trigger.text}:{doc.text}")

    report = describe_contracts([Group(steps=[make], on=Consume(Question))])
    reads = report.to_dict()["agents"][0]["steps"][0]["reads"]
    selected = next(item for item in reads if item["artifact"] == "Answer")
    assert selected["required"] is True


def test_group_contract_exposes_its_wake_contract():
    from reactifact import Consume
    from reactifact._group import Group
    from reactifact._step import step

    @step(produces=Answer)
    def make(trigger: Question) -> Answer:
        return Answer(text=trigger.text)

    group = Group(steps=[make], on=Consume(Question), name="answer")
    report = describe_contracts([group])
    assert [item.artifact for item in report.agents[0].consumes] == ["Question"]
    payload = report.to_dict()["agents"][0]
    assert payload["consumes"][0]["artifact"] == "Question"
