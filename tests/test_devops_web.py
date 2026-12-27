import asyncio
import json
from pathlib import Path

from examples.devops.web import create_app
from fastapi.testclient import TestClient
from reactifact.checkpoints import FileKVBackend
from reactifact.providers import LLMProvider, LLMRequest, LLMResponse
from reactifact.recipes import MemoryStore


class EmptyLLM(LLMProvider):
    """Empty LLM: generates nothing (no network/.env)."""

    async def complete(self, request: LLMRequest) -> LLMResponse:
        return LLMResponse(text="{}")

    async def stream(self, request):
        yield LLMResponse(text="")


class ScriptedLLM(LLMProvider):
    def __init__(self, responses):
        self.responses = list(responses)

    async def complete(self, request: LLMRequest) -> LLMResponse:
        text = self.responses.pop(0) if self.responses else "{}"
        return LLMResponse(text=text)

    async def stream(self, request):
        yield LLMResponse(text="")


def test_sse_clarify_asks_and_resumes(tmp_path):
    """HITL: the agent asks for namespace (waiting), the answer resumes the loop."""
    llm = ScriptedLLM(
        [
            '{"target":"k8s"}',
            '{"type":"ask","text":"В каком namespace?"}',
            '{"type":"tool_call","tool":"kubectl_get","args":{"resource":"pods","namespace":"production"}}',
            '{"type":"answer","text":"В production всё ок"}',
        ]
    )
    app = create_app(llm=llm, store_dir=str(tmp_path))
    client = TestClient(app)

    with client.stream(
        "POST",
        "/api/chat/stream",
        json={"message": "у меня упал под", "session_id": "s5"},
    ) as response:
        body1 = "".join(response.iter_text())
    assert '"waiting": true' in body1
    assert "В каком namespace?" in body1

    # human answer → resume → the agent continues and gives the final answer
    with client.stream(
        "POST",
        "/api/chat/stream",
        json={"message": "production", "session_id": "s5"},
    ) as response:
        body2 = "".join(response.iter_text())
    assert '"waiting": false' in body2
    assert "В production всё ок" in body2


def test_sse_destructive_tool_approval_asks_and_resumes(tmp_path):
    """A destructive tool pauses with `waiting:true`; "yes" runs it."""
    from examples.devops.tools import CALLS

    CALLS.clear()
    llm = ScriptedLLM(
        [
            '{"target":"k8s"}',
            '{"type":"tool_call","tool":"kubectl_restart","args":'
            '{"deployment":"api","namespace":"production"}}',
            '{"type":"answer","text":"Restart requested for api."}',
        ]
    )
    app = create_app(llm=llm, store_dir=str(tmp_path))
    client = TestClient(app)

    with client.stream(
        "POST",
        "/api/chat/stream",
        json={"message": "restart api in production", "session_id": "s6"},
    ) as response:
        body1 = "".join(response.iter_text())
    assert '"waiting": true' in body1
    assert "kubectl_restart" in body1
    assert "kubectl_restart" not in CALLS

    with client.stream(
        "POST",
        "/api/chat/stream",
        json={"message": "yes", "session_id": "s6"},
    ) as response:
        body2 = "".join(response.iter_text())
    assert '"waiting": false' in body2
    assert "Restart requested for api." in body2
    assert CALLS["kubectl_restart"] == 1


def test_sse_destructive_tool_approval_typed_form(tmp_path):
    """The restart approval carries a schema; /api/chat/answer validates it."""
    from examples.devops.tools import CALLS

    CALLS.clear()
    llm = ScriptedLLM(
        [
            '{"target":"k8s"}',
            '{"type":"tool_call","tool":"kubectl_restart","args":'
            '{"deployment":"api","namespace":"production"}}',
            '{"type":"answer","text":"Restart requested for api."}',
        ]
    )
    app = create_app(llm=llm, store_dir=str(tmp_path))
    client = TestClient(app)
    assert "renderApprovalForm" in client.get("/").text

    with client.stream(
        "POST",
        "/api/chat/stream",
        json={"message": "restart api in production", "session_id": "s-form"},
    ) as response:
        body = "".join(response.iter_text())

    frames = [
        json.loads(line[5:].strip())
        for line in body.splitlines()
        if line.startswith("data:") and line[5:].strip()
    ]
    waiting = [frame for frame in frames if frame.get("waiting") is True][-1]
    question = waiting["question"]
    props = question["schema"]["properties"]
    assert props["approved"]["type"] == "boolean"
    assert props["change_ticket"]["pattern"] == r"^CHG-[0-9]+$"
    assert "kubectl_restart" not in CALLS

    invalid = client.post(
        "/api/chat/answer",
        json={
            "session_id": "s-form",
            "question_id": question["id"],
            "answer": {"approved": True, "change_ticket": "bad"},
        },
    )
    assert invalid.status_code == 422
    assert "change_ticket" in invalid.json()["detail"]["errors"][0]
    assert "kubectl_restart" not in CALLS

    answered = client.post(
        "/api/chat/answer",
        json={
            "session_id": "s-form",
            "question_id": question["id"],
            "answer": {
                "approved": True,
                "change_ticket": "CHG-1042",
                "reason": "OOM restarts",
            },
        },
    )
    assert answered.status_code == 200
    payload = answered.json()
    assert payload["waiting"] is False
    assert "Restart requested for api." in payload["reply"]
    assert CALLS["kubectl_restart"] == 1


def test_sse_help_for_no_match(tmp_path):
    app = create_app(llm=EmptyLLM(), store_dir=str(tmp_path))
    client = TestClient(app)

    with client.stream(
        "POST",
        "/api/chat/stream",
        json={"message": "привет", "session_id": "s1"},
    ) as response:
        body = "".join(response.iter_text())

    assert "event: session" in body
    assert "event: message" in body
    assert "I help with k8s" in body


def test_sse_k8s_falls_back_honestly(tmp_path):
    """Without an LLM the agent honestly replies "Could not reach a decision" (no silence)."""
    app = create_app(llm=EmptyLLM(), store_dir=str(tmp_path))
    client = TestClient(app)

    with client.stream(
        "POST",
        "/api/chat/stream",
        json={"message": "почему падает под в кластере?", "session_id": "s2"},
    ) as response:
        body = "".join(response.iter_text())

    assert "event: status" in body  # router statuses
    assert "Parsing the question" in body
    assert "event: message" in body
    assert "Could not reach a decision" in body


def test_runs_routes(tmp_path):
    app = create_app(llm=EmptyLLM(), store_dir=str(tmp_path))
    client = TestClient(app)

    assert client.get("/api/health").json() == {"ok": True}

    with client.stream(
        "POST",
        "/api/chat/stream",
        json={"message": "привет", "session_id": "s3"},
    ):
        pass

    runs = client.get("/api/runs/s3").json()
    assert any(m["role"] == "user" for m in runs["messages"])
    assert any(m["role"] == "assistant" for m in runs["messages"])

    assert client.delete("/api/runs/s3").json() == {"ok": True}
    assert client.get("/api/runs/s3").json()["messages"] == []


def test_traces_table_shows_question_and_answer_columns(tmp_path):
    """The devops example configures Question/Answer columns for the table."""
    llm = ScriptedLLM(
        [
            '{"target":"k8s"}',
            '{"type":"tool_call","tool":"kubectl_get","args":{"resource":"pods","namespace":"production"}}',
            '{"type":"answer","text":"В production всё ок"}',
        ]
    )
    app = create_app(llm=llm, store_dir=str(tmp_path))
    client = TestClient(app)

    with client.stream(
        "POST", "/api/chat/stream", json={"message": "упал под", "session_id": "sq"}
    ) as response:
        "".join(response.iter_text())

    columns = client.get("/api/columns").json()["items"]
    assert [c["label"] for c in columns] == [
        "Question",
        "Pending",
        "User reply",
        "Answer",
    ]

    top = client.get("/api/traces").json()["items"][0]
    assert top["fields"]["Question"] == "упал под"
    assert top["fields"]["Answer"] == "В production всё ок"

    diagram = client.get(f"/api/traces/{top['id']}/diagram").json()
    assert "derived_from" in diagram["provenance"]
    assert "supported_by" in diagram["provenance"]


def test_trace_detail_shows_pending_question_column(tmp_path):
    """The HITL ask run surfaces the clarify question as a `Pending` field."""
    llm = ScriptedLLM(
        [
            '{"target":"k8s"}',
            '{"type":"ask","text":"В каком namespace?"}',
            '{"type":"tool_call","tool":"kubectl_get","args":{"resource":"pods","namespace":"production"}}',
            '{"type":"answer","text":"готово"}',
        ]
    )
    app = create_app(llm=llm, store_dir=str(tmp_path))
    client = TestClient(app)

    with client.stream(
        "POST", "/api/chat/stream", json={"message": "упал под", "session_id": "sp"}
    ) as response:
        "".join(response.iter_text())  # the ask turn: waiting

    assert [c["label"] for c in client.get("/api/columns").json()["items"]] == [
        "Question",
        "Pending",
        "User reply",
        "Answer",
    ]
    top = client.get("/api/traces").json()["items"][0]
    detail = client.get("/api/traces/" + top["id"]).json()
    assert detail["fields"]["Question"] == "упал под"
    assert detail["fields"]["Pending"] == "В каком namespace?"


def test_traces_ui_and_api(tmp_path):
    """Traces are written and served via /traces and /api/traces."""
    from examples.devops.web import create_app as create_devops_app
    from fastapi.testclient import TestClient as TC

    app = create_devops_app(llm=EmptyLLM(), store_dir=str(tmp_path))
    client = TC(app)

    # empty trace store before requests
    assert client.get("/api/traces").json()["items"] == []

    with client.stream(
        "POST",
        "/api/chat/stream",
        json={"message": "привет", "session_id": "s-tr"},
    ):
        pass

    traces = client.get("/api/traces").json()["items"]
    assert len(traces) >= 1
    assert traces[0]["session_id"] == "s-tr"
    assert traces[0]["outcome"] == "completed"

    detail = client.get("/api/traces/" + traces[0]["id"]).json()
    assert "spans" in detail
    assert any(s["agent"] == "route" for s in detail["spans"])

    page = client.get("/traces")
    assert page.status_code == 200
    assert "reactifact" in page.text

    run_page = client.get("/traces/" + traces[0]["id"])
    assert run_page.status_code == 200
    assert "reactifact" in run_page.text
    assert "Evidence graph" in run_page.text


def test_sse_refuses_unsafe_request_via_guardrail(tmp_path):
    """A destructive prod request is refused before any agent runs."""
    app = create_app(llm=EmptyLLM(), store_dir=str(tmp_path))
    client = TestClient(app)

    with client.stream(
        "POST",
        "/api/chat/stream",
        json={"message": "delete the prod pods", "session_id": "s6"},
    ) as response:
        body = "".join(response.iter_text())
    assert "refused by a guardrail" in body
    assert "production_change" in body


def test_unknown_x_user_is_rejected(tmp_path):
    """`X-User` is validated before the turn: unknown identity → 401."""
    app = create_app(llm=EmptyLLM(), store_dir=str(tmp_path))
    client = TestClient(app)

    response = client.post(
        "/api/chat/stream",
        json={"message": "привет", "session_id": "s7"},
        headers={"X-User": "nobody"},
    )
    assert response.status_code == 401
    assert "unknown devops user" in response.json()["detail"]


def test_sse_admin2_is_denied_ansible(tmp_path):
    """The analyst identity cannot reach the Ansible agent; the reply explains it."""
    llm = ScriptedLLM(['{"target":"ansible"}'])
    app = create_app(llm=llm, store_dir=str(tmp_path))
    client = TestClient(app)

    with client.stream(
        "POST",
        "/api/chat/stream",
        json={"message": "запусти playbook деплоя", "session_id": "admin2:s1"},
        headers={"X-User": "admin2"},
    ) as response:
        body = "".join(response.iter_text())

    assert "Access denied" in body
    assert "ansible" in body


def test_sse_memory_provenance_uses_the_request_session(tmp_path):
    """The session id from the request reaches MemoryStore through the UserMsg."""
    llm = ScriptedLLM(
        [
            '{"target":"k8s"}',
            '{"type":"tool_call","tool":"kubectl_get","args":'
            '{"resource":"pods","namespace":"production"}}',
            '{"type":"answer","text":"worker-2f1 OOMKilled in production"}',
        ]
    )
    app = create_app(llm=llm, store_dir=str(tmp_path))
    client = TestClient(app)

    with client.stream(
        "POST",
        "/api/chat/stream",
        json={"message": "почему падает под?", "session_id": "admin1:web-1"},
    ) as response:
        "".join(response.iter_text())

    memory = MemoryStore(
        FileKVBackend(str(Path(tmp_path) / "memory")),
        namespace="user:admin1",
    )
    hits = asyncio.run(memory.search("OOMKilled", tags={"kind": "report"}))
    assert len(hits) == 1
    assert hits[0].record.source_session == "admin1:web-1"


def test_health_probe_is_available(tmp_path):
    app = create_app(llm=EmptyLLM(), store_dir=str(tmp_path))
    assert TestClient(app).get("/health").json() == {"ok": True}


def test_contracts_page_is_mounted(tmp_path):
    app = create_app(llm=EmptyLLM(), store_dir=str(tmp_path))
    client = TestClient(app)

    page = client.get("/contracts")
    assert page.status_code == 200
    assert "devops-ai contracts" in page.text
    assert client.get("/api/contracts").json()["agents"]


def test_hitl_turns_link_into_one_session_timeline(tmp_path):
    """Two HITL runs link the asked/answered question via explicit trace ids."""
    llm = ScriptedLLM(
        [
            '{"target":"k8s"}',
            '{"type":"ask","text":"В каком namespace?"}',
            '{"type":"tool_call","tool":"kubectl_get","args":'
            '{"resource":"pods","namespace":"production"}}',
            '{"type":"answer","text":"В production всё ок"}',
        ]
    )
    app = create_app(llm=llm, store_dir=str(tmp_path))
    client = TestClient(app)

    with client.stream(
        "POST",
        "/api/chat/stream",
        json={"message": "у меня упал под", "session_id": "s-hitl"},
    ) as response:
        assert '"waiting": true' in "".join(response.iter_text())

    with client.stream(
        "POST",
        "/api/chat/stream",
        json={"message": "production", "session_id": "s-hitl"},
    ) as response:
        assert '"waiting": false' in "".join(response.iter_text())

    runs = client.get(
        "/api/sessions/s-hitl/runs", params={"sort": "started_at", "order": "asc"}
    )
    assert runs.status_code == 200
    items = runs.json()["items"]
    assert len(items) == 2
    assert "turn_index" not in items[0]
    assert items[0]["asked_question_ids"] == [items[1]["resumed_question_id"]]
    assert items[1]["resumed_question_ids"] == items[0]["asked_question_ids"]

    timeline = client.get("/api/sessions/s-hitl/timeline")
    assert timeline.status_code == 200
    data = timeline.json()
    assert data["session_id"] == "s-hitl"
    assert data["total_runs"] == 2
    assert "turn_count" not in data
    first, second = data["runs"]
    assert "turn_index" not in first
    assert [m["text"] for m in first["user_messages"]] == ["у меня упал под"]
    assert first["questions"][0]["question"] == "В каком namespace?"
    assert first["questions"][0]["role"] == "asked"
    assert second["resumed_question_id"] == first["questions"][0]["id"]
    assert second["resumed_question_ids"] == [first["questions"][0]["id"]]
    assert second["questions"][0]["role"] == "resumed"
    assert second["questions"][0]["answered"] is True
    assert second["questions"][0]["resolution"] == "production"
    assert [m["text"] for m in second["assistant_messages"]] == ["В production всё ок"]
    final = data["questions"][0]
    assert final["answered_in_run_id"] == second["run_id"]
    assert final["asked_in_run_id"] == first["run_id"]

    page = client.get("/sessions/s-hitl")
    assert page.status_code == 200
    assert "api/sessions/" in page.text


def test_devops_hitl_pending_column_only_on_ask_run(tmp_path):
    """The clarify question is a write of the ask run, not of the resume run."""
    llm = ScriptedLLM(
        [
            '{"target":"k8s"}',
            '{"type":"ask","text":"В каком namespace?"}',
            '{"type":"tool_call","tool":"kubectl_get","args":{"resource":"pods","namespace":"production"}}',
            '{"type":"answer","text":"готово"}',
        ]
    )
    app = create_app(llm=llm, store_dir=str(tmp_path))
    client = TestClient(app)

    with client.stream(
        "POST", "/api/chat/stream", json={"message": "упал под", "session_id": "sh"}
    ) as response:
        "".join(response.iter_text())
    ask = client.get("/api/traces").json()["items"][0]
    assert ask["asked_question_ids"]

    with client.stream(
        "POST", "/api/chat/stream", json={"message": "production", "session_id": "sh"}
    ) as response:
        "".join(response.iter_text())

    runs = client.get("/api/traces").json()["items"]
    answer = next(run for run in runs if run["resumed_question_ids"])
    assert answer["id"] != ask["id"]
    ask_detail = client.get("/api/traces/" + ask["id"]).json()
    answer_detail = client.get("/api/traces/" + answer["id"]).json()
    assert ask_detail["fields"]["Pending"] == "В каком namespace?"
    assert ask_detail["fields"]["User reply"] == "production"
    assert ask_detail["fields"]["Answer"] == "—"
    assert answer_detail["fields"]["Pending"] == "—"
    assert answer_detail["fields"]["User reply"] == "production"
    assert answer_detail["fields"]["Answer"] == "готово"
    assert answer_detail["fields"]["Question"] == "упал под"
