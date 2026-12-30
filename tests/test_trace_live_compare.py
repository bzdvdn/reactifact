"""Live trace SSE events, multi-run compare API/page and trace UX wiring."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
from reactifact.tracing import (
    AgentSpan,
    ArtifactRef,
    LLMCall,
    RunTrace,
    TraceStore,
)
from reactifact.tracing.events import TraceEvent
from reactifact.tracing.web import _sse_event_stream, create_trace_router


def _trace(
    trace_id: str,
    *,
    session: str = "s",
    scope: str = "ws",
    started: datetime | None = None,
    outcome: str = "completed",
    duration: float = 10.0,
    agent: str = "a",
    tokens: int = 2,
    response: str = "ok",
) -> RunTrace:
    return RunTrace(
        id=trace_id,
        session_id=session,
        scope=scope,
        outcome=outcome,
        started_at=started or datetime(2026, 1, 1, tzinfo=UTC),
        duration_ms=duration,
        spans=[
            AgentSpan(
                agent=agent,
                latency_ms=duration / 2,
                reads=[
                    ArtifactRef(
                        artifact_id="q1",
                        version=1,
                        op_type="read",
                        data_type="Question",
                        data=json.dumps({"text": "hello"}),
                    )
                ],
                llm_calls=[
                    LLMCall(
                        agent=agent,
                        model="m1",
                        prompt_tokens=tokens,
                        completion_tokens=1,
                        response=response,
                        prompt_hash="p1",
                    )
                ],
                writes=[
                    ArtifactRef(
                        artifact_id="art-1",
                        version=1,
                        op_type="create",
                        data_type="Answer",
                        data=json.dumps({"text": response}),
                    )
                ],
            )
        ],
    )


def _client(store: Any) -> TestClient:
    app = FastAPI()
    app.include_router(create_trace_router(store))
    return TestClient(app)


def test_store_publishes_events_and_sse_stream_filters() -> None:
    store = TraceStore(":memory:")
    trace = _trace("r1", scope="ws", session="s1")

    async def scenario() -> None:
        events = store.subscribe()
        task = asyncio.create_task(events.__anext__())
        await asyncio.sleep(0)
        await store.export(trace)
        event = await asyncio.wait_for(task, 1.0)
        assert event.kind == "run" and event.run_id == "r1"
        assert event.session_id == "s1" and event.scope == "ws"

        tag_task = asyncio.create_task(events.__anext__())
        await asyncio.sleep(0)
        await store.tag_runs(["r1"], "review")
        tagged = await asyncio.wait_for(tag_task, 1.0)
        assert tagged.kind == "tag" and tagged.tag == "review"
        assert tagged.run_ids == ("r1",)

        delete_task = asyncio.create_task(events.__anext__())
        await asyncio.sleep(0)
        assert await store.delete_run("r1") is True
        deleted = await asyncio.wait_for(delete_task, 1.0)
        assert deleted.kind == "delete" and deleted.run_id == "r1"
        await events.aclose()

        # SSE frames include cursor/id and JSON payload; scope filter drops others.
        frames = _sse_event_stream(
            store,
            scope="other",
            last_event_id=4,
            heartbeat=0.02,
        )
        connected = await frames.__anext__()
        assert connected.startswith(": connected")
        wait_frame = asyncio.create_task(frames.__anext__())
        await asyncio.sleep(0)
        store._events.publish("run", scope="other", run_id="r2")  # skipped by cursor
        await asyncio.sleep(0.01)
        store._events.publish("run", scope="other", run_id="r3")
        frame = await asyncio.wait_for(wait_frame, 1.0)
        assert "data: " in frame and '"run_id": "r3"' in frame
        assert "id: " in frame
        await frames.aclose()
        store.close()

    asyncio.run(scenario())


def test_sse_endpoint_returns_event_stream_with_headers() -> None:
    class _FiniteStore:
        def subscribe(self):
            async def gen():
                yield TraceEvent(kind="run", cursor=1, run_id="r1", scope="ws")

            return gen()

        async def get(self, *args, **kwargs):  # pragma: no cover - unused
            return None

    client = _client(_FiniteStore())
    response = client.get("/api/events")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert "no-cache" in response.headers["cache-control"]
    assert ": connected" in response.text
    assert "id: 1" in response.text
    assert '"kind": "run"' in response.text
    assert client.get("/traces/assets/live.js").status_code == 200


def test_multi_run_compare_api_and_page() -> None:
    store = TraceStore(":memory:")
    start = datetime(2026, 1, 1, tzinfo=UTC)
    asyncio.run(store.export(_trace("base", started=start, duration=10.0, tokens=2)))
    asyncio.run(
        store.export(
            _trace(
                "slow",
                started=start + timedelta(seconds=1),
                duration=50.0,
                tokens=8,
                response="changed",
            )
        )
    )
    asyncio.run(
        store.export(
            _trace(
                "failed",
                started=start + timedelta(seconds=2),
                outcome="failed",
                agent="other",
                duration=5.0,
            )
        )
    )
    client = _client(store)
    data = client.get(
        "/api/traces/compare",
        params=[("ids", "base"), ("ids", "slow"), ("ids", "failed")],
    ).json()
    assert data["baseline"] == "base"
    assert data["ids"] == ["base", "slow", "failed"]
    assert data["metrics"]["duration_ms"][1]["delta"] == 40.0
    assert data["metrics"]["total_tokens"][1]["delta"] == 6
    agents = {item["agent"]: item for item in data["agents"]}
    assert "other" in agents and agents["other"]["counts"]["failed"] == 1
    assert len(data["pairwise"]) == 2
    divergence = data["first_divergence"]
    assert divergence is not None and divergence["run_id"] in {"slow", "failed"}
    assert divergence["kind"] in {"metrics", "outcome", "agent"}

    baseline = client.get(
        "/api/traces/compare",
        params=[("ids", "base"), ("ids", "slow"), ("baseline", "slow")],
    ).json()
    assert baseline["baseline"] == "slow"
    assert (
        client.get(
            "/api/traces/compare", params={"ids": ["base"], "baseline": "base"}
        ).status_code
        == 422
    )
    assert (
        client.get(
            "/api/traces/compare",
            params=[("ids", "base"), ("ids", "missing")],
        ).status_code
        == 404
    )
    page = client.get("/traces/compare", params=[("ids", "base"), ("ids", "slow")])
    assert page.status_code == 200
    assert 'id="compare-page"' in page.text
    assert "ReactifactLive" in page.text
    assert 'id="baseline-sel"' in page.text or "baseline-sel" in page.text


def test_trace_templates_expose_live_grouping_and_deep_links() -> None:
    root = Path(__file__).resolve().parents[1] / "reactifact" / "tracing" / "templates"
    ui = (root / "ui.html").read_text()
    for token in (
        'id="f-group"',
        'value="session"',
        'value="branch"',
        'id="bulk-compare"',
        "/traces/compare?",
        "group-head",
        "ReactifactLive.connect",
        "live.js",
    ):
        assert token in ui
    hitl = (root / "hitl.html").read_text()
    quarantine = (root / "quarantine.html").read_text()
    assert "ReactifactLive.connect" in hitl and "live.js" in hitl
    assert "ReactifactLive.connect" in quarantine and "live.js" in quarantine
    session = (root / "session.html").read_text()
    sessions = (root / "sessions.html").read_text()
    assert "ReactifactLive.connect" in session and "session_id=" in session
    assert "ReactifactLive.connect" in sessions
    run = (root / "ui_run.html").read_text()
    for token in (
        "live.js",
        "live-status",
        "ReactifactLive.connect",
        "syncWorkURL",
        "initWorkControls",
        "compare-prev",
        "loadCompare",
    ):
        assert token in run
    css = (root / "app.css").read_text()
    assert ".group-head" in css


def test_tracing_template_assets_are_declared_in_package_data() -> None:
    import fnmatch
    import tomllib

    repo = Path(__file__).resolve().parents[1]
    data = tomllib.loads((repo / "pyproject.toml").read_text())
    patterns = data["tool"]["setuptools"]["package-data"]["reactifact.tracing"]
    root = repo / "reactifact" / "tracing" / "templates"
    missing = [
        f"templates/{path.name}"
        for path in root.iterdir()
        if path.is_file()
        and not any(
            fnmatch.fnmatch(f"templates/{path.name}", pattern) for pattern in patterns
        )
    ]
    assert missing == []


def test_trace_scenario_endpoint_exports_filtered_redacted_fixture() -> None:
    store = TraceStore(":memory:")
    trace = _trace("r1", response="secret answer")
    asyncio.run(store.export(trace))
    client = _client(store)
    payload = client.get(
        "/api/traces/r1/scenario",
        params={
            "seed_type": "Question",
            "redact_field": "text",
            "max_string_chars": 3,
        },
    )
    assert payload.status_code == 200
    data = payload.json()
    assert data["trace_id"] == "r1"
    assert data["seeds"] == [
        {
            "data_type": "Question",
            "artifact_id": "q1",
            "data": {"text": "[redacted]"},
        }
    ]
    assert data["written_types"] == ["Answer"]
    # Missing/invalid trace and impossible seed filters are explicit errors.
    assert client.get("/api/traces/missing/scenario").status_code == 404
    assert (
        client.get(
            "/api/traces/r1/scenario",
            params={"exclude_seed_type": "Question"},
        ).status_code
        == 422
    )


def test_run_detail_has_scenario_export_and_waterfall_controls() -> None:
    root = Path(__file__).resolve().parents[1] / "reactifact" / "tracing" / "templates"
    run = (root / "ui_run.html").read_text()
    for token in (
        'id="save-scenario"',
        'id="scenario-modal"',
        "/scenario?",
        "scenarioSeedTypes",
        "fetchScenario",
        'id="tl-controls"',
        'data-tl-action="first-error"',
        'data-tl-action="slowest"',
        'data-tl-action="critical"',
        "TL_ZOOM",
        "TL_HIGHLIGHT",
        "firstErrorIdx",
        "criticalIdx",
        "tl-scroll",
        'class="btn sm" data-tl-action',
        "captureUiState",
        "restoreUiState",
    ):
        assert token in run
    ui = (root / "ui.html").read_text()
    for token in (
        'id="live-banner"',
        "pendingLive",
        "showLiveBanner",
        "live-refresh",
        "savedScroll",
    ):
        assert token in ui
