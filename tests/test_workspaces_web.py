"""The workspaces example: two LLM domains, one shared store, scoped views."""

from __future__ import annotations

from examples.workspaces.web import create_app
from fastapi.testclient import TestClient
from reactifact.providers import LLMProvider, LLMRequest, LLMResponse


class EmptyLLM(LLMProvider):
    """No network: structured callers get `{}`, plain callers get no text."""

    async def complete(self, request: LLMRequest) -> LLMResponse:
        return LLMResponse(text="{}")

    async def stream(self, request):
        yield LLMResponse(text="")


def test_example_runs_both_workspaces_with_scoped_traces(tmp_path, monkeypatch):
    monkeypatch.delenv("TRACES_DSN", raising=False)
    app = create_app(llm=EmptyLLM(), store_dir=tmp_path)

    with TestClient(app) as client:
        assert client.get("/").status_code == 200
        research_page = client.get("/research/")
        assert research_page.status_code == 200
        assert "__CONFIG__" not in research_page.text
        assert "Research workspace" in research_page.text
        assert client.get("/ops/").status_code == 200

        research = client.post(
            "/research/api/chat/stream",
            json={"message": "what changed?", "session_id": "r1"},
        )
        ops = client.post(
            "/ops/api/chat/stream",
            json={"message": "why is a pod down?", "session_id": "o1"},
        )
        assert research.status_code == 200
        assert ops.status_code == 200
        assert "No model is configured" in research.text

        research_items = client.get("/research/api/traces").json()["items"]
        ops_items = client.get("/ops/api/traces").json()["items"]
        assert research_items
        assert ops_items
        assert {item["scope"] for item in research_items} == {"research"}
        assert {item["scope"] for item in ops_items} == {"ops"}

        assert (
            client.get(f"/research/api/traces/{ops_items[0]['id']}").status_code == 404
        )
        assert client.get("/research/traces").status_code == 200
        assert client.get("/ops/traces").status_code == 200

        # Admin is opt-in: no credentials in the environment -> no route.
        assert client.get("/admin/traces").status_code == 404
