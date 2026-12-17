"""Workspace tracing: one shared store, scoped dashboards, admin view."""

from __future__ import annotations

import asyncio

from pydantic import BaseModel
from reactifact import Application, RunConfig, SessionStore
from reactifact._pipeline import Pipeline
from reactifact._step import step
from reactifact.checkpoints import InMemoryKVBackend
from reactifact.tracing import TraceStore
from reactifact.web import AdminRoutes, Workspace, create_workspace_app


class Question(BaseModel):
    text: str
    session_id: str = ""


class Answer(BaseModel):
    text: str


@step
def answer(question: Question) -> Answer:
    return Answer(text=question.text.upper())


def _pipeline() -> Pipeline:
    pipeline = Pipeline(seed_type=Question, answer_type=Answer)
    pipeline.mount([answer])
    return pipeline


def _reply(ctx, msg_id):
    artifact = ctx.latest(Answer)
    return {
        "reply": artifact.data.text if artifact else "fallback",
        "waiting": False,
    }


def _app(workspace_id: str, traces: TraceStore) -> Application:
    return Application(
        _pipeline(),
        config=RunConfig(workspace_id=workspace_id, traces=traces),
    )


def _chat(app: Application):
    return app.chat(store=SessionStore(InMemoryKVBackend()), reply=_reply)


def _root(traces: TraceStore, *, admin: bool = False):
    a = _app("a", traces)
    b = _app("b", traces)
    return create_workspace_app(
        [
            Workspace("/a", a, chat=_chat(a)),
            Workspace("/b", b, chat=_chat(b)),
        ],
        traces=traces,
        admin=(
            AdminRoutes(
                prefix="/admin",
                dependencies=[__import__("fastapi").Depends(lambda: None)],
            )
            if admin
            else None
        ),
    )


def test_one_store_stamps_the_app_workspace_id():
    store = TraceStore(":memory:")
    app = _app("research", store)

    app.run(Question(text="hello"))

    listed = asyncio.run(store.query(limit=10))
    assert listed["items"]
    assert {item["scope"] for item in listed["items"]} == {"research"}
    store.close()


def test_trace_store_context_manager_and_idempotent_close(tmp_path):
    with TraceStore(str(tmp_path / "traces.db")) as store:
        assert asyncio.run(store.query(limit=1))["items"] == []
    store.close()  # idempotent: a composition root may close it twice


def test_borrowed_trace_store_is_not_closed_by_the_app():
    store = TraceStore(":memory:")
    app = _app("research", store)

    app.close()

    assert asyncio.run(store.query(limit=1))["items"] == []
    store.close()


def test_scoped_dashboards_and_foreign_trace_ids():
    from fastapi.testclient import TestClient

    store = TraceStore(":memory:")
    root = _root(store)

    with TestClient(root) as client:
        client.post(
            "/a/api/chat/stream",
            json={"message": "one", "session_id": "sa"},
        )
        client.post(
            "/b/api/chat/stream",
            json={"message": "two", "session_id": "sb"},
        )

        a_items = client.get("/a/api/traces").json()["items"]
        b_items = client.get("/b/api/traces").json()["items"]
        assert [item["scope"] for item in a_items] == ["a"]
        assert [item["scope"] for item in b_items] == ["b"]
        # A bound router ignores an explicit ?scope= trying to read elsewhere.
        assert [
            item["scope"]
            for item in client.get("/a/api/traces?scope=b").json()["items"]
        ] == ["a"]

        a_id = a_items[0]["id"]
        b_id = b_items[0]["id"]

        assert client.get(f"/b/api/traces/{a_id}").status_code == 404
        assert client.get(f"/b/api/traces/{a_id}/diagram").status_code == 404
        assert client.get(f"/a/api/traces/{b_id}").status_code == 404
        assert client.get(f"/a/traces/{b_id}").status_code == 404
        assert client.get("/a/traces").status_code == 200
        assert client.get("/b/traces").status_code == 200

        assert client.get("/a/api/sessions").json()["items"][0]["session_id"] == "sa"
        assert client.get("/b/api/sessions").json()["items"][0]["session_id"] == "sb"


def test_workspace_binds_a_shared_store_to_an_unconfigured_app():
    from fastapi.testclient import TestClient

    store = TraceStore(":memory:")
    app = Application(_pipeline(), config=RunConfig(workspace_id="solo"))
    chat = app.chat(store=SessionStore(InMemoryKVBackend()), reply=_reply)
    root = create_workspace_app(
        [Workspace("/solo", app, chat=chat)],
        traces=store,
    )

    with TestClient(root) as client:
        client.post("/solo/api/chat/stream", json={"message": "hi", "session_id": "s"})
        items = client.get("/solo/api/traces").json()["items"]
        assert [item["scope"] for item in items] == ["solo"]


def test_admin_dashboard_sees_every_workspace():
    from fastapi.testclient import TestClient

    store = TraceStore(":memory:")
    root = _root(store, admin=True)

    with TestClient(root) as client:
        client.post("/a/api/chat/stream", json={"message": "one", "session_id": "sa"})
        client.post("/b/api/chat/stream", json={"message": "two", "session_id": "sb"})

        items = client.get("/admin/api/traces").json()["items"]
        assert {item["scope"] for item in items} == {"a", "b"}
        assert client.get("/admin/traces").status_code == 200


def test_scopes_stats_and_scoped_prune():
    store = TraceStore(":memory:", max_runs=None)

    app_a = _app("a", store)
    app_b = _app("b", store)
    app_a.run(Question(text="one"))
    app_b.run(Question(text="two"))

    assert asyncio.run(store.scopes()) == ["a", "b"]
    stats = {item["scope"]: item for item in asyncio.run(store.scope_stats())}
    assert stats["a"]["runs"] == 1
    assert stats["b"]["runs"] == 1

    # Pruning one scope leaves the other one intact.
    asyncio.run(store.prune(keep=0, scope="a"))
    assert asyncio.run(store.query(limit=10))["items"]
    assert {item["scope"] for item in asyncio.run(store.query(limit=10))["items"]} == {
        "b"
    }

    store.close()
