"""`create_contracts_router` serves the contracts page, JSON and Markdown."""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel
from reactifact import Flow, RetryPolicy, tool
from reactifact.contracts.web import create_contracts_router


class Question(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


@tool
async def search(query: str) -> str:
    """Search the knowledge base."""
    return query


async def answer(question: Question) -> Answer:
    return Answer(text=question.text)


answer._reactifact_tools = {"search": search}  # type: ignore[attr-defined]
_flow = Flow("contracts")
_question = _flow.input(Question)
_answer = _flow.node(
    answer,
    inputs={"question": _question},
    name="answer",
    retry=RetryPolicy(max_attempts=2),
    timeout=5.0,
)
_flow.output(_answer)
GROUPS = _flow.groups


def test_contracts_router_serves_html_json_and_markdown():
    app = FastAPI()
    app.include_router(create_contracts_router(GROUPS))
    client = TestClient(app)

    page = client.get("/contracts")
    assert page.status_code == 200
    assert "reactifact contracts" in page.text
    assert "`answer`" not in page.text  # HTML, not Markdown
    assert "search" in page.text
    assert "pointerdown" in page.text  # drag-to-pan
    assert "tree-group" in page.text and "tree-step" in page.text
    assert "contracts-theme" in page.text
    assert "data:image/svg+xml;base64," in page.text
    assert 'id="group-answer"' in page.text
    assert 'class="anchor"' in page.text
    assert "copy-json" in page.text and "collapse-all" in page.text

    payload = client.get("/api/contracts").json()
    assert payload["agents"][0]["name"] == "answer"

    markdown = client.get("/contracts.md")
    assert markdown.status_code == 200
    assert "## `answer`" in markdown.text


def test_contracts_router_honours_prefix_and_basic_auth():
    app = FastAPI()
    app.include_router(
        create_contracts_router(GROUPS, prefix="/ai", username="obs", password="pw")
    )
    client = TestClient(app)

    assert client.get("/ai/contracts").status_code == 401
    assert client.get("/ai/api/contracts").status_code == 401

    auth = ("obs", "pw")
    assert client.get("/ai/contracts", auth=auth).status_code == 200
    assert client.get("/ai/api/contracts", auth=auth).json()["agents"]
    assert client.get("/ai/contracts.md", auth=auth).text.startswith("# reactifact")


def test_contracts_router_accepts_the_agents_keyword():
    app = FastAPI()
    app.include_router(create_contracts_router(agents=GROUPS))
    client = TestClient(app)

    payload = client.get("/api/contracts").json()
    assert payload["agents"][0]["name"] == "answer"
    assert payload["agents"] == payload["agents"]
