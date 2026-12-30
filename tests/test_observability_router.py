"""Composed observability surfaces helper and opt-in trace/contracts links."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel
from reactifact import Flow
from reactifact.contracts.web import create_contracts_router
from reactifact.metrics import Metrics
from reactifact.tracing.models import AgentSpan, ArtifactRef, RunTrace
from reactifact.tracing.web import create_trace_router
from reactifact.web import create_observability_router, mount_observability


class Question(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


def _answer(question: Question) -> Answer:
    return Answer(text=question.text)


def _flow() -> Flow:
    flow = Flow("observability")
    question = flow.input(Question)
    answer = flow.node(_answer, inputs={"question": question}, name="answer")
    flow.output(answer)
    return flow


def _seed_trace(store) -> None:
    asyncio.run(
        store.export(
            RunTrace(
                id="r1",
                session_id="s1",
                scope="ws",
                outcome="completed",
                started_at=datetime(2026, 1, 1, tzinfo=UTC),
                spans=[
                    AgentSpan(
                        agent="answer",
                        reads=[
                            ArtifactRef(
                                artifact_id="q1",
                                version=1,
                                op_type="read",
                                data_type="Question",
                                data='{"text":"hi"}',
                            )
                        ],
                        writes=[
                            ArtifactRef(
                                artifact_id="a1",
                                version=1,
                                op_type="create",
                                data_type="Answer",
                                data='{"text":"hi"}',
                            )
                        ],
                    )
                ],
            )
        )
    )


def test_standalone_trace_and_contracts_routers_have_no_cross_links() -> None:
    from reactifact.tracing import TraceStore

    store = TraceStore(":memory:")
    _seed_trace(store)
    app = FastAPI()
    app.include_router(create_trace_router(store))
    app.include_router(create_contracts_router(_flow().describe()))
    client = TestClient(app)
    run_page = client.get("/traces/r1").text
    assert 'id="contracts-link"' in run_page
    assert 'const CONTRACTS_URL=""' in run_page
    contracts_page = client.get("/contracts").text
    assert "runs ↗" not in contracts_page
    assert "traces?agent=" not in contracts_page


def test_observability_router_composes_surfaces_with_links_and_prefix() -> None:
    from reactifact.tracing import TraceStore

    store = TraceStore(":memory:")
    _seed_trace(store)
    app = FastAPI()
    router = create_observability_router(
        traces=store,
        contracts=_flow(),
        metrics=Metrics(),
        online_eval=type("Eval", (), {"last_report": None})(),
        knowledge=type(
            "DocStore",
            (),
            {"snapshot": staticmethod(lambda: {"docs": 0})},
        )(),
        prefix="/ops",
        contracts_title="ops contracts",
    )
    app.include_router(router)
    client = TestClient(app)

    trace_page = client.get("/ops/traces/r1")
    assert trace_page.status_code == 200
    assert 'const CONTRACTS_URL="/ops/contracts"' in trace_page.text
    contracts_page = client.get("/ops/contracts")
    assert contracts_page.status_code == 200
    assert "ops contracts" in contracts_page.text
    assert 'href="/ops/traces?agent=answer"' in contracts_page.text
    assert "runs ↗" in contracts_page.text
    assert client.get("/traces").status_code == 404
    assert client.get("/ops/metrics").status_code == 200
    assert client.get("/ops/api/evals/report").status_code == 404
    assert client.get("/ops/knowledge").status_code == 200
    assert client.get("/ops/knowledge/api/knowledge/status").status_code == 200


def test_observability_router_one_sided_surfaces_omit_broken_links() -> None:
    from reactifact.tracing import TraceStore

    store = TraceStore(":memory:")
    _seed_trace(store)
    traces_only = FastAPI()
    mount_observability(traces_only, traces=store)
    client = TestClient(traces_only)
    page = client.get("/traces/r1").text
    assert 'const CONTRACTS_URL=""' in page
    assert "/contracts" not in page.split("const CONTRACTS_URL=", 1)[1].split(";", 1)[0]

    contracts_only = FastAPI()
    mount_observability(contracts_only, contracts=_flow())
    page = TestClient(contracts_only).get("/contracts").text
    assert "runs ↗" not in page
    assert "traces?agent=" not in page


def test_observability_router_shared_auth_and_validation() -> None:
    from reactifact.tracing import TraceStore

    store = TraceStore(":memory:")
    _seed_trace(store)
    app = FastAPI()
    app.include_router(
        create_observability_router(
            traces=store,
            contracts=_flow(),
            metrics=Metrics(),
            username="ops",
            password="pw",
        )
    )
    client = TestClient(app)
    for path in ("/traces", "/contracts", "/metrics", "/api/contracts"):
        assert client.get(path).status_code == 401, path
        assert client.get(path, auth=("ops", "pw")).status_code == 200, path

    empty = FastAPI()
    try:
        create_observability_router()
    except ValueError as exc:
        assert "at least one surface" in str(exc)
    else:
        raise AssertionError("expected ValueError for empty surfaces")
    try:
        create_observability_router(traces=store, username="ops")
    except ValueError as exc:
        assert "username and password" in str(exc)
    else:
        raise AssertionError("expected ValueError for partial auth")
    assert empty is not None
