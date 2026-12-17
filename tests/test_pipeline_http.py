"""`Pipeline.describe()` / `.validate()` and the FastAPI HTTP adapter."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel
from reactifact import Application, RunConfig
from reactifact._pipeline import Pipeline
from reactifact._step import step
from reactifact.web import PipelineRoutes


class Question(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


@step(select=Question)
def answer(question: Question) -> Answer:
    return Answer(text=question.text.upper())


def _pipeline(**kwargs):
    pipeline = Pipeline(seed_type=Question, answer_type=Answer, **kwargs)
    pipeline.mount([answer])
    return pipeline


def test_describe_includes_contracts_and_type_schemas():
    pipeline = _pipeline()

    report = pipeline.describe()
    payload = report.to_dict()

    assert payload["agents"][0]["name"] == "answer"
    assert payload["seed"]["title"] == "Question"
    assert payload["answer"]["title"] == "Answer"
    assert payload["wiring"]["steps"][0]["step"] == "answer"
    assert pipeline.validate().ok


def test_http_run_and_openapi_are_generated_from_the_types():
    client = TestClient(Application(_pipeline()).http())

    response = client.post("/run", json={"text": "hello"})

    assert response.status_code == 200
    assert response.json() == {"text": "HELLO"}
    assert response.headers["x-reactifact-run-id"]
    assert response.headers["x-request-id"]

    schema = client.get("/openapi.json").json()
    run = schema["paths"]["/run"]["post"]
    assert run["requestBody"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/Question"
    }
    assert run["responses"]["200"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/Answer"
    }
    assert client.get("/health").json() == {"ok": True}


def test_http_rejects_a_seed_of_the_wrong_shape():
    client = TestClient(Application(_pipeline()).http())

    response = client.post("/run", json={"wrong": 1})

    assert response.status_code == 422


def test_http_streams_progress_and_done_events():
    client = TestClient(Application(_pipeline()).http())

    response = client.post("/stream", json={"text": "hi"})

    assert response.status_code == 200
    assert "event: progress" in response.text
    assert "event: done" in response.text


def test_http_mounts_contracts_and_traces():
    runner = Application(_pipeline(), config=RunConfig(traces=True))
    client = TestClient(runner.http())

    page = client.get("/contracts")
    assert page.status_code == 200
    assert "Wiring" in page.text
    assert "Artifact flow" in page.text
    assert 'class="wiring-table"' in page.text
    contracts = client.get("/api/contracts").json()
    assert contracts["seed"]["title"] == "Question"
    assert contracts["answer"]["title"] == "Answer"
    assert contracts["wiring"]["steps"][0]["step"] == "answer"
    markdown = client.get("/contracts.md")
    assert markdown.status_code == 200
    assert "## Wiring" in markdown.text
    assert client.get("/traces").status_code == 200
    assert client.get("/api/traces").status_code == 200

    runner.close()


def test_http_route_paths_can_be_overridden():
    app = Application(_pipeline()).http(
        prefix="/api",
        routes=PipelineRoutes(run="/chat", stream="/chat/stream"),
    )
    client = TestClient(app)

    assert client.post("/api/chat", json={"text": "hi"}).json() == {"text": "HI"}
    assert "event: done" in client.post("/api/chat/stream", json={"text": "hi"}).text
    assert client.post("/api/run", json={"text": "hi"}).status_code == 404


def test_http_needs_a_typed_pipeline():
    pipeline = Pipeline()
    pipeline.mount([answer])

    with pytest.raises(ValueError):
        Application(pipeline, validate=False).http()


def test_http_fails_fast_on_a_broken_contract():
    @step(select=Answer)
    def broken(answer: Answer) -> Question:
        return Question(text=answer.text)

    pipeline = Pipeline(seed_type=Question, answer_type=Question)
    pipeline.mount([broken])

    with pytest.raises(RuntimeError, match="contracts are invalid"):
        Application(pipeline, validate=False).http()


def test_http_mounts_the_knowledge_jobs_page(tmp_path):
    from reactifact.knowledge import IngestSpec, JsonDocStore, SqliteJobLedger

    docstore = JsonDocStore(tmp_path / "state.json")
    ledger = SqliteJobLedger(tmp_path / "jobs.sqlite3")
    job = __import__("asyncio").run(ledger.enqueue(IngestSpec("docs")))
    assert job is not None

    app = Application(_pipeline()).http(knowledge=(docstore, None, ledger))
    client = TestClient(app)

    page = client.get("/knowledge")
    assert page.status_code == 200
    assert "reactifact knowledge" in page.text

    jobs = client.get("/knowledge/api/knowledge/jobs")
    assert jobs.status_code == 200
    assert jobs.json()[0]["source_id"] == "docs"
