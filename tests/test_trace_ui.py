"""Trace UI template sanity checks (no browser in CI)."""

from __future__ import annotations

from pathlib import Path

import reactifact


def _ui_run_html() -> str:
    root = Path(reactifact.__file__).parent
    return (root / "tracing" / "templates" / "ui_run.html").read_text()


def test_span_renderer_defines_the_tool_count_it_uses():
    """Regression: `spanHtml` referenced `toolCount` without declaring it, which
    threw a ReferenceError and left the whole Work section empty."""
    html = _ui_run_html()
    start = html.index("function spanHtml(s){")
    end = html.index("function producesBlock", start)
    body = html[start:end]

    assert "const toolCount" in body
    assert body.index("const toolCount") < body.index("toolCount?")


def test_artifact_preview_opens_the_full_data_modal():
    html = _ui_run_html()
    assert "adata-preview" in html
    assert "data-art-key" in html
    assert "openDataModal" in html
    assert 'id="data-modal"' in html
    assert "const ARTIFACTS={}" in html


def test_work_ui_has_contract_flow_and_chip_filters():
    html = _ui_run_html()
    assert "contract-flow" in html
    assert "data-contract-agent" in html
    assert 'id="agents"' in html
    assert "AGENT_CONTRACTS" in html
    assert "data-filter-kind" in html
    assert "Reads / inputs" in html
    assert "Outputs / writes" in html
    assert "tl-row child" in html
    assert "function tlRow" in html
    assert "function tlStart" in html
    assert "step · " in html
    assert "llm · " in html
    assert "Causal chain" in html
    assert "renderCausal" in html
    assert "Mermaid source (export)" in html
    assert "data-cx-span" in html
    assert "data-span" in html
    assert "focusSpan" in html


def test_decision_detail_renders_as_a_wrapping_block():
    html = _ui_run_html()
    assert "annot decision" in html
    assert '<pre class="decision-detail">' in html
    assert "decision-detail" in html


def test_decisions_show_stage_context_and_timing():
    html = _ui_run_html()
    assert "function decisionTime" in html
    assert "function decisionKvs" in html
    assert "stage-decision" in html
    assert "decision-time" in html
    assert "decision-kv" in html
    assert "decision-note" in html
    assert "order" in html and "reopen" in html and "node_count" in html


def test_run_page_has_a_branch_tree_card():
    html = _ui_run_html()
    assert 'id="tree-card"' in html
    assert "async function loadTree" in html
    assert "/children?limit=" in html
    assert "parent_run_id" in html


def test_trace_contract_panel_uses_the_spans_contract():
    html = _ui_run_html()
    assert 'id="open-contracts"' in html
    assert 'id="data-modal-rich"' in html
    assert "function openContractModal" in html
    assert "function contractCardHtml" in html
    assert "openContractModal(a)" in html
    assert "contractSection('on'" in html
    assert "steps that ran" in html
    assert "contract-card" in html


def test_evidence_graph_uses_the_contracts_mermaid_theme():
    html = _ui_run_html()
    assert "theme:dark?'dark':'default'" in html


def test_work_summary_filters_and_compact_span_rows_are_wired():
    html = _ui_run_html()
    assert 'id="work-summary"' in html
    assert 'id="quick-filters"' in html
    assert "data-quick-filter" in html
    assert "renderWorkSummary" in html
    assert "QUICK_FILTERS" in html
    assert "ran-steps" in html
    assert "← " in html


def test_work_density_css_keeps_group_headers_visible():
    root = Path(reactifact.__file__).parent
    css = (root / "tracing" / "templates" / "app.css").read_text()
    assert "#work-card{overflow:visible;}" in css
    assert ".work-summary" in css
    assert "position:sticky" in css


def test_operations_are_filterable_coloured_and_on_the_timeline():
    html = _ui_run_html()
    assert "['rag','rag']" in html
    assert "['embedding','embedding']" in html
    assert "['index','index']" in html
    assert "function operationsBlock" in html
    assert "o.parent_id&&byId[o.parent_id]" in html
    assert "children[o.id]" in html
    assert "Number(depth)*16" in html
    assert "Knowledge operations" in html
    assert "knowledge ops" in html
    assert "OperationRun" in html
    assert "function opKind" in html
    assert "function opMeta" in html
    assert "cx-kind '+kind.cls" in html
    assert '<span class="cx-kind tool">TOOL</span>' in html
    assert '<span class="cx-kind llm">LLM</span>' in html
    assert "llm-call tool" in html
    assert "llm-call llm" in html
    assert "s.operations||[]).length+' knowledge ops'" in html
    assert "kind:o.kind==='retrieval'?'rag':o.kind" in html
    assert "sw-embedding" in html
    assert "if(a.query)" in html
    assert "filters: '+shown" in html
    assert "a.principals_count" in html
    assert "a.rerank" in html
    assert "a.model" in html
    assert "q.slice(0,60)" in html
    assert 'role-label">query' in html
    assert "if(k!=='query')" in html

    root = Path(reactifact.__file__).parent
    css = (root / "tracing" / "templates" / "app.css").read_text()
    for token in ("--embed:", "--index:", "--rag:"):
        assert token in css
    assert ".cx-kind.embedding" in css
    assert ".cx-kind.index" in css
    assert ".cx-kind.rag" in css
    assert ".tl-bar.embedding" in css
    assert ".tl-bar.index" in css
    assert ".tl-bar.rag" in css
    assert ".quick-filters .btn.llm{" in css
    assert "--artifact:" in css
    assert "--artifact:#0f766e" in css
    assert "--artifact:#5eead4" in css
    assert "--index:#0284c7" in css
    assert "--index:#38bdf8" in css
    assert "--span:" in css
    assert "html.dark .tl-bar{color:#0e0f14;}" in css
    assert "background:var(--artifact-soft);color:var(--artifact)" in css
    assert ".tl-bar.spanbar{background:var(--span);}" in css
    assert ".tl-bar.llm{background:var(--llm);}" in css
    assert ".art .tag.write" in css
    assert ".llm-call.llm" in css
    assert ".llm-call.tool" in css
    assert ".llm-call.op.rag" in css
    assert ".quick-filters .btn.tools{" in css
    assert ".quick-filters .btn.rag{" in css
    assert ".quick-filters .btn.llm.active" in css
    assert "outline:2px solid var(--accent)" in css


def test_decisions_shows_an_empty_state_instead_of_disappearing():
    html = _ui_run_html()
    assert "decision-empty" in html
    assert "no decisions recorded" in html


def test_trace_pages_guard_against_overlapping_loads():
    root = Path(reactifact.__file__).parent / "tracing" / "templates"

    traces = (root / "ui.html").read_text()
    assert "let loading=false;" in traces
    assert "if(loading)return;" in traces

    sessions = (root / "sessions.html").read_text()
    assert "let loading=false;" in sessions
    assert "if(loading)return;" in sessions

    run_page = (root / "ui_run.html").read_text()
    assert "let loadingMore=false;" in run_page
    assert "if(!TRACE||loadingMore)return;" in run_page


def test_trace_pages_default_to_the_dark_theme():
    root = Path(reactifact.__file__).parent / "tracing" / "templates"
    for name in (
        "ui.html",
        "ui_run.html",
        "sessions.html",
        "session.html",
        "hitl.html",
    ):
        html = (root / name).read_text()
        assert "var d=s?s==='dark':true;" in html
        assert "applyTheme(s?s==='dark':true);" in html


def test_trace_ui_shows_writes_and_groups_by_stage():
    html = _ui_run_html()
    assert "function writeTypes" in html
    assert "function outputChips" in html
    assert "no writes" in html
    assert "function renderTree" in html
    assert "s.stage" in html
    assert 'details class="stage"' in html
    assert "stage-body" in html
    assert "outBlock" in html
    assert "outputChips(s,3,true)" in html
    assert "limitedChips('write'" in html
    assert "writeTypes(s).includes(v)" in html
    assert "<b>'+writes+'</b> writes" in html
    root = Path(reactifact.__file__).parent
    css = (root / "tracing" / "templates" / "app.css").read_text()
    assert ".chip.write" in css
    assert "details.stage" in css
    assert ".stage-body" in css


def test_sandbox_operations_are_filterable_and_coloured():
    html = _ui_run_html()
    css = (
        Path(reactifact.__file__).parent / "tracing" / "templates" / "app.css"
    ).read_text()
    assert "['sandbox','sandbox']" in html
    assert "o.kind==='sandbox'" in html
    assert "k==='sandbox'" in html
    assert "a.command" in html
    assert "a.policy_type" in html
    assert ".cx-kind.sandbox" in css
    assert "--sandbox:" in css
    assert ".llm-call.op.sandbox" in css


def test_run_and_session_templates_render_hitl_chain_and_run_links():
    root = Path(reactifact.__file__).parent / "tracing" / "templates"
    run_page = (root / "ui_run.html").read_text()
    for token in (
        'id="hitl-card"',
        "function collectHitl",
        "function renderHitl",
        "function hitlCardHtml",
        "function hitlChainHtml",
        "hitl-step asked",
        "hitl-step answered",
        "hitl-run-link",
        "WAITING FOR HUMAN",
        "HUMAN ANSWER",
        "HITL bridge",
        "resumed_question_id",
        "asked_question_ids",
        "resumed_question_ids",
        "loadSessionInfo",
        "session timeline",
        'id="run-nav"',
    ):
        assert token in run_page
    assert "Session Turn" not in run_page
    assert "turn_index" not in run_page
    session_page = (root / "session.html").read_text()
    for token in (
        "let loading=false;",
        "if(loading)return;",
        "api/sessions/",
        "/timeline",
        "function questionCard",
        "function answerCard",
        "function renderHitlSummary",
        "hitl-pill",
        "data-scroll-run",
        "WAITING FOR HUMAN",
        "HUMAN ANSWER",
        "user_messages",
        "assistant_messages",
        "resumed_question_ids",
        "asked_in_run_id",
        "__SESSION_ID__",
    ):
        assert token in session_page
    assert "turn_index" not in session_page
    assert "data-scroll-turn" not in session_page
    sessions_page = (root / "sessions.html").read_text()
    assert "/sessions/'+encodeURIComponent(row.dataset.id)" in sessions_page
    css = (root / "app.css").read_text()
    for token in (
        ".hitl-card",
        ".hitl-badge",
        ".hitl-chain",
        ".hitl-step",
        ".hitl-pill",
        ".run-card",
        ".msg.user",
    ):
        assert token in css


def test_run_hitl_card_is_scoped_to_the_current_run():
    """Historical PendingQuestion reads must not render as this run's HITL."""
    html = _ui_run_html()
    for token in (
        "function uniqueStrings",
        "SESSION_TIMELINE.runs.find",
        "eventQuestionIds",
        "writtenQuestionIds",
        "humanAnswerQuestionIds",
        "if(!byId[g.id])continue;",
        "Historical PendingQuestion reads",
    ):
        assert token in html


def test_trace_ui_analytics_artifacts_compare_bulk_and_hitl_filters():
    root = Path(reactifact.__file__).parent / "tracing" / "templates"
    ui = (root / "ui.html").read_text()
    for token in (
        'id="f-errors"',
        "has_errors",
        "llm_calls",
        "tool_calls",
        'id="bulk-export"',
        'id="bulk-delete"',
        "/api/traces/delete",
        "error_count",
    ):
        assert token in ui
    run = (root / "ui_run.html").read_text()
    for token in (
        '<details class="card" id="artifacts-card"',
        'id="artifact-history-modal"',
        "modal xwide",
        'id="compare-card"',
        'id="compare-run"',
        "collectRunArtifacts",
        "openArtifactHistory",
        "/api/artifacts/",
        "/compare?with=",
        "renderCompare",
        "fields_diff",
    ):
        assert token in run
    hitl = (root / "hitl.html").read_text()
    for token in ('id="f-agent"', 'id="f-minwait"', "min_wait_ms", "agent"):
        assert token in hitl
    css = (root / "app.css").read_text()
    assert ".stats{display:flex" in css and "max-width:220px" in css
    assert ".modal.xwide" in css and "#runs table{min-width:0;}" in css
    assert "showScope" in ui and "showTags" in ui


def test_traces_table_groups_hitl_runs_into_a_ladder():
    root = Path(reactifact.__file__).parent / "tracing" / "templates"
    html = (root / "ui.html").read_text()
    for token in (
        "function groupRuns",
        "hitl-ask-row",
        "hitl-answer-row",
        "hitl-nested",
        "hitl-depth-",
        "hitl-connector",
        "hitl-ask-badge",
        "hitl-answer-badge",
        "hitl-state",
        "hitl-relation",
        "resolves",
        "HITL ask",
        "HITL answer",
        '<th class="col-hitl">hitl</th>',
        "col-hitl",
        "data-hitl-parent",
        "hitl-group",
        "hitl-group-waiting",
        "hitl-cell",
        "displayDepth",
    ):
        assert token in html
    assert "/api/hitl" not in html
    assert 'data-view="hitl"' not in html
    css = (root / "app.css").read_text()
    for token in (
        "tbody.hitl-group",
        ".hitl-ask-badge",
        ".hitl-answer-badge",
        ".hitl-state.waiting",
        ".hitl-relation",
        "tbody.hitl-group tr.hitl-nested>td.col-run",
        ".hitl-connector",
    ):
        assert token in css


def test_hitl_inbox_template_and_navigation():
    root = Path(reactifact.__file__).parent / "tracing" / "templates"
    html = (root / "hitl.html").read_text()
    for token in (
        "HITL inbox",
        'id="stats"',
        'id="rows"',
        'id="drawer"',
        "function openDrawer",
        "function renderStats",
        "/api/hitl?",
        "Human answer",
        "Answer schema",
        "wait_ms",
        "answered_by",
        "requested_by",
        "hitl-drawer",
        "hitl-detail-chain",
        "hitl-inbox-table",
        "statusBadge",
    ):
        assert token in html
    for name in ("ui.html", "ui_run.html", "sessions.html", "session.html"):
        assert "/hitl" in (root / name).read_text()
    css = (root / "app.css").read_text()
    for token in (
        ".hitl-inbox-stats",
        ".hitl-inbox-row",
        ".hitl-inbox-table",
        ".hitl-drawer.open",
        ".hitl-detail-chain",
    ):
        assert token in css


def test_hitl_inbox_has_quarantine_queue_tab_and_disposition_form():
    root = Path(reactifact.__file__).parent / "tracing" / "templates"
    hitl = (root / "hitl.html").read_text()
    assert "tab=quarantine" in hitl
    assert "Quarantine queue" in hitl
    quarantine = (root / "quarantine.html").read_text()
    for token in (
        "Quarantine queue",
        "/api/quarantine?",
        "/api/quarantine/disposition",
        "function submitDisposition",
        'id="disp-kind"',
        'id="disp-actor"',
        'id="disp-reason"',
        'id="disp-submit"',
        "ownerText",
        "fmtDur(q.age_ms)",
        "inbox-tabs",
        "var d=s?s==='dark':true;",
    ):
        assert token in quarantine
    css = (root / "app.css").read_text()
    for token in (".inbox-tabs", ".inbox-tab", ".quarantine-form"):
        assert token in css
