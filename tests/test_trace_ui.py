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


def test_decisions_shows_an_empty_state_instead_of_disappearing():
    html = _ui_run_html()
    assert "decision-empty" in html
    assert "no decisions recorded" in html
