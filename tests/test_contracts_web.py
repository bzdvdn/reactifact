"""`create_contracts_router` serves the contracts page, JSON and Markdown."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel
from reactifact import Flow, RetryPolicy, tool
from reactifact.contracts import (
    CONTRACT_REPORT_SCHEMA_VERSION,
    parse_as_of,
    parse_review_within,
    review_view_from_payload,
)
from reactifact.contracts.web import create_contracts_router


class Question(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


class FlowTicket(BaseModel):
    text: str


class FlowCheck(BaseModel):
    ok: bool


class FlowReply(BaseModel):
    text: str


@tool
async def lookup_policy(query: str) -> str:
    """Look up a policy clause."""
    return query


def _flow_check(ticket: FlowTicket) -> FlowCheck:
    return FlowCheck(ok=bool(ticket.text))


def _flow_answer(check: FlowCheck, ticket: FlowTicket) -> FlowReply:
    return FlowReply(text=f"{check.ok}:{ticket.text}")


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


def test_contracts_page_shows_expectation_dashboard():
    from datetime import UTC, datetime, timedelta

    from reactifact import (
        Expectation,
        ExpectationAction,
        ExpectationOp,
        ExpectationWaiverPolicy,
    )

    past = datetime.now(UTC) - timedelta(minutes=1)
    future = datetime.now(UTC) + timedelta(days=1)
    flow = Flow(
        "expectations-contracts",
        waiver_policy=ExpectationWaiverPolicy(
            max_self_renewals=1, require_distinct_after=2
        ),
    )
    question = flow.input(Question)
    answered = flow.node(
        answer,
        inputs={"question": question},
        name="answer",
        expectations=[
            Expectation(
                id="non-empty-answer",
                artifact_type=Answer,
                field="text",
                op=ExpectationOp.MATCHES,
                value=r"\S",
                warn_until=past,
                owner="team:quality",
            )
        ],
        on_expectation_violation=ExpectationAction.FLAG,
    )
    flow.output(answered)
    first = flow.waive_expectation(
        "non-empty-answer",
        "answer",
        reason="initial migration waiver",
        actor="alice",
        expires_at=future,
    )
    second = flow.waive_expectation(
        "non-empty-answer",
        "answer",
        reason="renewed migration waiver",
        actor="alice",
        expires_at=future,
        renewed_from=first.id,
    )
    ack = flow.acknowledge_stage_promotion(
        "non-empty-answer",
        actor="alice",
        reason="promotion reviewed",
        expires_at=future,
    )

    report = flow.describe()
    assert (
        report.expectation_manifest_sha256
        == flow.expectation_manifest().manifest_sha256
    )
    app = FastAPI()
    app.include_router(create_contracts_router(report))
    client = TestClient(app)
    page = client.get("/contracts").text
    assert 'id="expectations"' in page
    assert 'href="#expectations"' in page
    assert "Expectations" in page
    assert "non-empty-answer" in page
    assert "team:quality" in page
    assert "promotion acknowledged" in page
    assert "initial migration waiver" in page
    assert "renewed migration waiver" in page
    assert "repeated self-renewal" in page
    assert "waiver policy: max_self_renewals" in page
    assert "require_distinct_after" in page
    assert ack.id in page
    assert report.expectation_manifest_sha256 in page

    payload = client.get("/api/contracts").json()
    assert payload["expectation_manifest_sha256"] == report.expectation_manifest_sha256
    assert payload["waiver_policy"] == {
        "max_self_renewals": 1,
        "require_distinct_after": 2,
    }
    assert payload["expectations"][0]["id"] == "non-empty-answer"
    assert payload["expectations"][0]["promoted"] is True
    assert payload["expectations"][0]["acknowledged"] is True
    statuses = payload["expectation_waiver_statuses"]
    assert [item["self_renewal_streak"] for item in statuses] == [0, 1]
    assert statuses[-1]["repeated"] is True
    assert second.id == payload["expectation_waivers"][-1]["id"]

    markdown = client.get("/contracts.md").text
    assert "## Expectations" in markdown
    assert "non-empty-answer" in markdown


def test_contract_review_view_schema_is_live_and_legacy_is_unknown():
    payload = _flow.describe().to_dict(generated_at=datetime_fixed())
    assert payload["schema_version"] == CONTRACT_REPORT_SCHEMA_VERSION
    view = payload["review_view"]
    assert view == {
        "mode": "live",
        "clock": "server",
        "historical": False,
        "legacy": False,
        "as_of": "2026-12-29T12:00:00+00:00",
        "generated_at": "2026-12-29T12:00:00+00:00",
        "review_within_seconds": None,
    }
    assert "expiring_soon" not in payload
    assert review_view_from_payload(payload, strict=True) == view

    legacy = {"schema_version": 1, "agents": []}
    legacy_view = review_view_from_payload(legacy)
    assert legacy_view["mode"] == "unknown"
    assert legacy_view["clock"] == "unknown"
    assert legacy_view["historical"] is True
    assert legacy_view["legacy"] is True
    with pytest.raises(ValueError, match="schema_version"):
        review_view_from_payload(legacy, strict=True)
    with pytest.raises(ValueError, match="review_view"):
        review_view_from_payload(
            {"schema_version": CONTRACT_REPORT_SCHEMA_VERSION}, strict=True
        )
    assert parse_as_of("2026-12-29T13:00:00+01:00").isoformat() == (
        "2026-12-29T12:00:00+00:00"
    )
    assert parse_review_within("7d") == 604800
    assert parse_review_within("90m") == 5400
    with pytest.raises(ValueError, match="timezone"):
        parse_as_of("2026-12-29T12:00:00")
    with pytest.raises(ValueError, match="review_within"):
        parse_review_within("0")


def test_review_view_as_of_and_expiring_soon_shared_by_routes():
    from datetime import UTC, datetime, timedelta

    from reactifact import Expectation, ExpectationAction, ExpectationOp

    now = datetime.now(UTC).replace(microsecond=0)
    as_of = now
    generated_at = now + timedelta(seconds=5)
    flow = Flow("review-view")
    question = flow.input(Question)
    answered = flow.node(
        answer,
        inputs={"question": question},
        name="answer",
        expectations=[
            Expectation(
                id="non-empty-answer",
                artifact_type=Answer,
                field="text",
                op=ExpectationOp.MATCHES,
                value=r"\S",
                warn_until=as_of - timedelta(days=1),
            )
        ],
        on_expectation_violation=ExpectationAction.FLAG,
    )
    flow.output(answered)
    flow.acknowledge_stage_promotion(
        "non-empty-answer",
        actor="alice",
        reason="expires soon",
        expires_at=as_of + timedelta(days=1),
        acknowledged_at=as_of,
        id="ack-soon",
    )
    flow.acknowledge_stage_promotion(
        "non-empty-answer",
        actor="alice",
        reason="later",
        expires_at=as_of + timedelta(days=30),
        acknowledged_at=as_of,
        id="ack-later",
    )
    flow.acknowledge_stage_promotion(
        "non-empty-answer",
        actor="alice",
        reason="expired",
        expires_at=as_of - timedelta(hours=1),
        acknowledged_at=as_of - timedelta(days=2),
        id="ack-expired",
    )
    flow.acknowledge_stage_promotion(
        "non-empty-answer",
        actor="alice",
        reason="permanent",
        acknowledged_at=as_of,
        indefinite=True,
        id="ack-indefinite",
    )

    report = flow.describe()
    app = FastAPI()
    app.include_router(create_contracts_router(report))
    client = TestClient(app)
    params = {"as_of": as_of.isoformat(), "review_within": "7d"}

    payload = client.get("/api/contracts", params=params).json()
    assert payload["review_view"]["mode"] == "as_of"
    assert payload["review_view"]["clock"] == "explicit"
    assert payload["review_view"]["historical"] is True
    assert payload["review_view"]["legacy"] is False
    assert payload["review_view"]["as_of"] == as_of.isoformat()
    assert payload["review_view"]["generated_at"] != as_of.isoformat()
    assert payload["review_view"]["review_within_seconds"] == 604800
    assert payload["expectation_stage_ack_summary"] == {
        "total": 4,
        "active": 3,
        "expired": 1,
        "indefinite": 1,
        "active_expiring": 2,
    }
    assert payload["expiring_soon"] == {
        "ack_ids": ["ack-soon"],
        "count": 1,
        "expires_before": (as_of + timedelta(days=7)).isoformat(),
    }

    default_payload = client.get("/api/contracts").json()
    assert default_payload["review_view"]["mode"] == "live"
    assert "expiring_soon" not in default_payload

    page = client.get("/contracts", params=params).text
    assert "historical as-of view" in page
    assert as_of.isoformat() in page
    assert "1</b> expiring soon" in page
    assert "expiring soon" in page

    markdown = client.get("/contracts.md", params=params).text
    assert "Historical as-of view." in markdown
    assert as_of.isoformat() in markdown
    assert "1 expiring soon by" in markdown

    assert client.get("/api/contracts").status_code == 200
    assert (
        client.get(
            "/api/contracts", params={"as_of": "2026-12-29T12:00:00"}
        ).status_code
        == 422
    )
    assert (
        client.get("/api/contracts", params={"review_within": "0"}).status_code == 422
    )
    assert client.get("/contracts", params={"review_within": "bad"}).status_code == 422

    # The contract payloads are deterministic when generated_at is pinned.
    pinned = report.to_dict(
        as_of=as_of, review_within=timedelta(days=7), generated_at=generated_at
    )
    assert pinned["review_view"]["generated_at"] == generated_at.isoformat()
    assert pinned["review_view"]["as_of"] == as_of.isoformat()


def datetime_fixed():
    from datetime import UTC, datetime

    return datetime(2026, 12, 29, 12, 0, tzinfo=UTC)


def test_staged_flow_contracts_show_typed_ports_stages_and_parity():
    flow = Flow("staged-contracts")
    ticket = flow.input(FlowTicket)
    with flow.stage("collect", wake="turn") as collect:
        checked = collect.node(_flow_check, inputs={"ticket": ticket}, name="check")
    with flow.stage("answer", reopen=True) as answer_stage:
        reply = answer_stage.node(
            _flow_answer,
            inputs={"check": checked, "ticket": ticket.readonly()},
            name="answer",
        )
        reply.fn._reactifact_tools = {"lookup": lookup_policy}  # type: ignore[attr-defined]
    flow.output(reply)

    report = flow.describe()
    payload = report.to_dict()
    assert payload["stages"] == [
        {
            "name": "collect",
            "order": 0,
            "reopen": False,
            "wake": "turn",
            "nodes": ["check"],
        },
        {
            "name": "answer",
            "order": 1,
            "reopen": True,
            "wake": "turn",
            "nodes": ["answer"],
        },
    ]
    answer_step = payload["agents"][1]["steps"][0]
    assert answer_step["inputs"][0] == {
        "artifact": "FlowCheck",
        "events": ["created"],
        "required": True,
        "collection": False,
        "unscoped": False,
        "read_only": False,
        "debounce": False,
        "condition": "",
        "include_subclasses": False,
        "join": False,
    }
    assert answer_step["inputs"][1]["artifact"] == "FlowTicket"
    assert answer_step["inputs"][1]["read_only"] is True
    assert answer_step["outputs"][0]["artifact"] == "FlowReply"
    assert answer_step["outputs"][0]["events"] == ["created"]
    assert payload["wiring"]["steps"][0]["stage"] == "collect"

    wiring_payload = payload["wiring"]
    assert wiring_payload["steps"][1]["stage"] == "answer"
    restored = report.wiring.from_dict(wiring_payload) if report.wiring else None
    assert restored is not None and restored.steps[1].stage == "answer"

    markdown = report.to_markdown()
    assert "## Stage `collect`" in markdown
    assert "## Stage `answer`" in markdown
    assert "- reopen: `True`" in markdown
    assert "- inputs: `FlowCheck.created`, `FlowTicket.created (read)`" in markdown
    assert "- outputs: `FlowReply.created`" in markdown
    assert "### `answer`" in markdown

    mermaid = report.to_mermaid(view="flow")
    assert 'subgraph ST0["stage collect · wake turn"]' in mermaid
    assert 'subgraph ST1["stage answer · wake turn · reopen"]' in mermaid
    assert "A0 -.->|created|" in mermaid
    assert "artifact_created" not in mermaid
    assert report.to_mermaid(view="artifacts") != mermaid

    html = report.to_html()
    assert 'id="flow-overview"' in html
    assert "Flow contract" in html
    assert "Validation ok · 0 errors · 0 warnings" in html
    assert 'id="stage-collect"' in html and 'id="stage-answer"' in html
    assert 'data-graph-view="flow"' in html
    assert 'data-graph-view="artifacts"' in html
    assert "Connection graph" not in html
    assert "Artifact flow" not in html
    assert "wake turn" in html
    assert "reopen" in html
    assert "FlowCheck.created" in html
    assert "FlowTicket.created (read)" in html
    assert 'class="node-sig"' in html
    assert "CompiledGroup" not in html
    assert "1 step(s)" not in html
    assert html.count("<code>check</code>") == 1
    assert html.count("<code>answer</code>") == 1
    assert "lookup_policy" in html
    assert "created|updated" not in html


def test_contracts_snapshot_diff_api_and_ui():
    app = FastAPI()
    app.include_router(create_contracts_router(GROUPS))
    client = TestClient(app)

    snapshot = client.get("/api/contracts/snapshot")
    assert snapshot.status_code == 200
    snap = snapshot.json()
    assert "steps" in snap and "artifacts" in snap

    # Current matches snapshot -> empty diff.
    same = client.post("/api/contracts/diff", json={"snapshot": snap})
    assert same.status_code == 200
    assert same.json() == {"changes": [], "empty": True}

    # Removing a step from the saved snapshot means the live page adds it back.
    smaller = {**snap, "steps": snap["steps"][:-1]}
    diff = client.post("/api/contracts/diff", json={"snapshot": smaller})
    assert diff.status_code == 200
    body = diff.json()
    assert body["empty"] is False
    assert any(
        item["action"] == "added" and item["target"] == "step"
        for item in body["changes"]
    )
    legacy = client.post("/api/contracts/diff", json={"snapshot": {"steps": []}})
    assert legacy.status_code == 200 and legacy.json()["empty"] is False
    assert (
        client.post(
            "/api/contracts/diff", json={"snapshot": {"schema_version": 99}}
        ).status_code
        == 422
    )

    page = client.get("/contracts").text
    for token in (
        'id="copy-link"',
        'id="download-snapshot"',
        'id="diff-snapshot"',
        'id="snapshot-modal"',
        "api/contracts/snapshot",
        "api/contracts/diff",
        "syncContractsURL",
        "snapshot-compare",
        "data-graph-view",
    ):
        assert token in page
    # Standalone contracts router has no traces endpoint promise.
    assert "runs ↗" not in page
    assert "traces?agent=" not in page


def test_contracts_expectations_toolbar_filters_and_review_controls():
    import json
    from datetime import UTC, datetime, timedelta

    from reactifact import Expectation, ExpectationAction, ExpectationOp

    past = datetime.now(UTC) - timedelta(minutes=1)
    future = datetime.now(UTC) + timedelta(days=1)
    flow = Flow("expectations-ui")
    question = flow.input(Question)
    answered = flow.node(
        answer,
        inputs={"question": question},
        name="answer",
        expectations=[
            Expectation(
                id="non-empty-answer",
                artifact_type=Answer,
                field="text",
                op=ExpectationOp.MATCHES,
                value=r"\S",
                warn_until=past,
                owner="team:quality",
            )
        ],
        on_expectation_violation=ExpectationAction.FLAG,
    )
    flow.output(answered)
    flow.waive_expectation(
        "non-empty-answer",
        "answer",
        reason="temporary waiver",
        actor="alice",
        expires_at=future,
    )
    flow.acknowledge_stage_promotion(
        "non-empty-answer",
        actor="alice",
        reason="reviewed",
        expires_at=future,
    )
    app = FastAPI()
    app.include_router(create_contracts_router(flow.describe()))
    client = TestClient(app)
    page = client.get("/contracts").text
    for token in (
        'id="exp-toolbar"',
        'data-exp-filter="attention"',
        'data-exp-filter="errors"',
        'data-exp-filter="promoted"',
        'data-exp-filter="expiring"',
        'id="exp-owner"',
        'id="exp-sort"',
        'data-exp-id="non-empty-answer"',
        'data-exp-attention="1"',
        'data-exp-owner="team:quality"',
        'id="review-as-of"',
        'id="review-within"',
        'id="review-apply"',
        'id="review-live"',
        "applyExpFilters",
    ):
        assert token in page
    payload = client.get("/api/contracts").json()
    assert json.dumps(payload["expectations"])
