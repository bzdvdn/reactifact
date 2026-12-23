"""Trace models (§54).

`RunTrace` is a run: metadata + agent spans. Each `AgentSpan` carries
`reads`/`writes` as `ArtifactRef` (with type and truncated content) and a list
of `LLMCall` (prompt/response/tokens). `RunTrace.llm_calls` is a flat projection
of all run model calls.
"""

from __future__ import annotations

import html
import uuid
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, Field

from ..decisions import Decision
from ..observe import OperationKind as OperationKind
from ..tools import ToolRun


class ArtifactRef(BaseModel):
    """Reference to an artifact with data for inspection (§54).

    `data` is truncated JSON (string), so as not to drag the entire content into the trace.
    """

    artifact_id: str
    version: int = 0
    op_type: str = ""
    data_type: str = ""
    data: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return self.model_dump()


class LLMCall(BaseModel):
    """One model call: request, response, tokens, latency (§54)."""

    agent: str = ""
    #: The step (`Step.name`) that made the call, when it happened inside one.
    step: str = ""
    provider: str = ""
    model: str = ""
    messages: list[dict[str, Any]] = Field(default_factory=list)
    response: str = ""
    #: Provider reasoning/thinking text, kept separate from `response`.
    reasoning: str = ""
    #: Tool names offered in the request (from `LLMRequest.extra["tools"]`).
    #: Empty means the model had no tools to call.
    available_tools: list[str] = Field(default_factory=list)
    #: Raw `message.tool_calls` entries the model returned (native wire shape).
    tool_calls: list[dict[str, Any]] = Field(default_factory=list)
    #: How the call was parsed by the caller: `native`, `textual`, or empty.
    parse_mode: str = ""
    temperature: float | None = None
    max_tokens: int | None = None
    response_format: dict[str, Any] | None = None
    #: Fingerprint of the prompt template behind this call, if the caller set
    #: `LLMRequest.prompt_hash` (`PromptTemplate.hash`). Empty when unset.
    prompt_hash: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    latency_ms: float = 0.0
    #: Wall-clock start, so exporters/UI can place concurrent calls on a timeline.
    started_at: datetime | None = None
    error: str | None = None


class RelationRef(BaseModel):
    """A provenance edge recorded for a span (`source —relation→ target`, §34)."""

    source_id: str
    relation: str
    target_id: str
    source_type: str = ""
    target_type: str = ""


class Tag(BaseModel):
    """A vocabulary entry: a named label humans use to mark runs for review.

    Tags are **annotations**, not runtime data: the runtime never produces them,
    a reviewer adds them from the dashboard after inspecting a trace (e.g.
    `bad-prompt`, `hallucination`, `needs-review`). `count` is filled in by
    `list_tags` (how many runs carry the tag) and left at 0 elsewhere.
    """

    name: str
    color: str = ""
    count: int = 0
    created_at: datetime | None = None


class TagAssignment(BaseModel):
    """One tag attached to one run, with an optional reviewer note.

    The note is free text describing *what is wrong* / *what to change* — the
    payload a reviewer leaves so the run can be found again by tag and acted on
    (prompt/behaviour fix). `color` is copied from the vocabulary for rendering.
    """

    tag: str
    note: str = ""
    color: str = ""
    created_at: datetime | None = None
    updated_at: datetime | None = None


class AgentContract(BaseModel):
    """The agent's declared contract, recorded on each span for the UI.

    `consumes`/`produces`/`tools` are the *declared* names (not only what ran),
    so the dashboard can show a consume/produce that never fired as a muted
    chip instead of hiding it.
    """

    consumes: list[str] = Field(default_factory=list)
    produces: list[str] = Field(default_factory=list)
    tools: list[str] = Field(default_factory=list)
    priority: int = 0


class StepRun(BaseModel):
    """One step execution within an agent span (§54).

    An agent runs one or more steps per event; the span records which ones
    actually ran and how much each contributed (``operations`` = authored effect
    operations, so the step that did the work is distinguishable from one that
    merely matched the event).
    """

    name: str
    operations: int = 0
    latency_ms: float = 0.0
    #: Wall-clock start, so the UI can place steps without assuming serial order.
    started_at: datetime | None = None


class OperationRun(BaseModel):
    """A traced non-LLM call made inside a step (embedding, index, retrieval).

    Knowledge collaborators use this for `embed`/`embed_batch`,
    `index.search`/`upsert` and the higher-level retrieval call. Text payloads
    and vectors are never stored; attributes carry counts, sizes and result
    counts only.
    """

    agent: str = ""
    step: str = ""
    kind: OperationKind | str = ""
    name: str = ""
    #: Stable id within the span; children reference it via `parent_id`.
    id: str = ""
    #: Enclosing operation (empty for a root operation).
    parent_id: str = ""
    #: Nesting level: 0 for a root operation, 1 for embedding/index inside
    #: `knowledge.query`, and so on.
    depth: int = 0
    latency_ms: float = 0.0
    ok: bool = True
    error: str | None = None
    attributes: dict[str, Any] = Field(default_factory=dict)
    started_at: datetime | None = None


class TraceLimits(BaseModel):
    """Write-time limits for one recorded run.

    Configure on the tracer (`Tracer(store=..., limits=TraceLimits(...))`),
    not on `RuntimeResources`: these are recording policy, independent of the
    app's providers/sources. When a cap is hit, extra data is dropped and the
    trace is marked `trace_truncated` instead of growing without bound.
    """

    max_spans: int | None = 5000
    max_refs_per_span: int | None = 50
    max_llm_calls_per_span: int | None = 20
    max_operations_per_span: int | None = 50
    #: Per-artifact/response text cap. `None` disables the clip.
    max_data_chars: int | None = 1500
    #: Cap on explainability decisions per run.
    max_decisions: int | None = 1000


class AgentSpan(BaseModel):
    """A single agent execution within a run (§54)."""

    agent: str
    #: Declared Flow stage name, when the run uses staged execution.
    stage: str = ""
    event_type: str = ""
    #: The artifact type whose change triggered this agent (its matched
    #: ``Consume``) — e.g. ``DraftAnswer`` vs ``FinalResponse`` for an agent that
    #: consumes both. ``event_type`` alone (created/updated) can't tell them apart.
    event_artifact_type: str = ""
    #: The concrete artifact whose change triggered this span.
    event_artifact_id: str = ""
    #: The agent's declared consumes/produces/tools (for the UI contract view).
    contract: AgentContract = Field(default_factory=AgentContract)
    #: The produces that ran for this event, in execution order.
    produces: list[StepRun] = Field(default_factory=list)
    #: Tool executions that happened during this agent run (name/latency/status).
    tools: list[ToolRun] = Field(default_factory=list)
    #: Non-LLM calls (embedding/index/retrieval) made inside the step.
    operations: list[OperationRun] = Field(default_factory=list)
    reads: list[ArtifactRef] = Field(default_factory=list)
    writes: list[ArtifactRef] = Field(default_factory=list)
    relations: list[RelationRef] = Field(default_factory=list)
    llm_calls: list[LLMCall] = Field(default_factory=list)
    latency_ms: float = 0.0
    error: str | None = None
    started_at: datetime | None = None


#: Canonical aliases for the unified group's trace schema.
AgentSpan = AgentSpan
AgentContract = AgentContract


class RunTrace(BaseModel):
    """Trace of a single run (turn): agent executions + outcome."""

    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    session_id: str = ""
    #: Workspace/tenant scope of the run (empty when the app does not set one).
    #: Stored and filterable, so a self-hosted dashboard can show one
    #: workspace's traces without leaking another's.
    scope: str = ""
    #: Run that spawned this one (subflow/branch). Empty for a root run.
    parent_run_id: str = ""
    #: PendingQuestion resumed by this turn (compat scalar; first of the list).
    resumed_question_id: str = ""
    #: All PendingQuestions resumed by this turn (HITL answers entering it).
    resumed_question_ids: list[str] = Field(default_factory=list)
    #: PendingQuestions asked/created during this run (HITL ask-run link).
    asked_question_ids: list[str] = Field(default_factory=list)
    #: Logical branch/lane label (e.g. "k8s", "depth", "merge").
    branch: str = ""
    #: Free-form, app-provided run metadata (e.g. user, agent version). Kept
    #: small and string-valued so it serializes identically in SQLite/Postgres.
    metadata: dict[str, str] = Field(default_factory=dict)
    #: Invocation that produced this run (empty when none was supplied).
    invocation_id: str = ""
    #: The invocation's workspace/tenant/session scope.
    invocation_scope: str = ""
    #: Client idempotency key, when the run carried one.
    idempotency_key: str = ""
    started_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    duration_ms: float = 0.0
    outcome: str = ""
    spans: list[AgentSpan] = Field(default_factory=list)
    #: Total spans stored for this run (even when `spans` is a page).
    span_total: int = 0
    #: Offset of `spans` within the stored run (for pagination).
    span_offset: int = 0
    #: Whether the store has more spans beyond this page.
    has_more_spans: bool = False
    #: Whether the run was truncated while it was recorded (write-time cap).
    trace_truncated: bool = False
    #: Reviewer annotations attached *after* the run (UI review workflow, §54).
    #: The runtime always leaves this empty; `TraceStore.get` populates it.
    annotations: list[TagAssignment] = Field(default_factory=list)
    #: Explainability records: guard/missing-input/stage decisions.
    decisions: list[Decision] = Field(default_factory=list)

    @property
    def llm_calls(self) -> list[LLMCall]:
        calls: list[LLMCall] = []
        for span in self.spans:
            calls.extend(span.llm_calls)
        return calls

    @property
    def operations(self) -> list[OperationRun]:
        operations: list[OperationRun] = []
        for span in self.spans:
            operations.extend(span.operations)
        return operations

    def add_span(self, span: AgentSpan) -> None:
        self.spans.append(span)

    def to_dict(self) -> dict[str, Any]:
        return self.model_dump(mode="json")

    def _summary(self) -> list[tuple[str, str]]:
        calls = self.llm_calls
        tokens = sum(call.prompt_tokens + call.completion_tokens for call in calls)
        rows = [
            ("run", self.id),
            ("outcome", self.outcome or "-"),
            ("duration", f"{self.duration_ms:.1f} ms"),
            ("spans", str(len(self.spans))),
            ("llm calls", str(len(calls))),
            ("tokens", str(tokens)),
        ]
        for key, value in (
            ("session", self.session_id),
            ("scope", self.scope),
            ("branch", self.branch),
            ("parent", self.parent_run_id),
            ("resumed question", self.resumed_question_id),
        ):
            if value:
                rows.append((key, value))
        if self.asked_question_ids:
            rows.append(("asked questions", ", ".join(self.asked_question_ids)))
        if len(self.resumed_question_ids) > 1:
            rows.append(("resumed questions", ", ".join(self.resumed_question_ids)))
        return rows

    def why(self, query: str | None = None) -> list[Decision]:
        """Decisions for this run, optionally filtered by a substring.

        The filter is case-insensitive across code/agent/step/reason/event and
        detail keys/values, so `why("evidence")` finds a missing-input decision
        as well as a guard reason mentioning it.
        """
        if not query:
            return list(self.decisions)
        needle = query.lower()

        def haystack(decision: Decision) -> str:
            detail = " ".join(
                f"{key} {value}" for key, value in decision.detail.items()
            )
            return " ".join(
                [
                    decision.code,
                    decision.agent,
                    decision.step,
                    decision.reason,
                    decision.event_type,
                    decision.event_artifact_type,
                    decision.event_artifact_id,
                    detail,
                ]
            ).lower()

        return [decision for decision in self.decisions if needle in haystack(decision)]

    def why_text(self, query: str | None = None) -> str:
        """A compact human report for `reactifact trace --why`."""
        decisions = self.why(query)
        if not decisions:
            suffix = f" matching {query!r}" if query else ""
            return f"no decisions recorded for trace {self.id}{suffix}"
        invocation = f" invocation={self.invocation_id}" if self.invocation_id else ""
        lines = [f"trace {self.id}{invocation}: {len(decisions)} decision(s)"]
        for decision in decisions:
            event = "/".join(
                part
                for part in (
                    decision.event_type,
                    decision.event_artifact_type,
                    (
                        decision.event_artifact_id[:8]
                        if decision.event_artifact_id
                        else ""
                    ),
                )
                if part
            )
            line = (
                f"  {decision.code:<24}"
                f" {decision.agent or '-':<18}"
                f" {decision.step or '-':<18}"
            )
            if event:
                line += f" event={event}"
            if decision.reason:
                line += f" reason={decision.reason}"
            if decision.detail:
                line += " " + ", ".join(
                    f"{key}={value}" for key, value in sorted(decision.detail.items())
                )
            lines.append(line)
        return "\n".join(lines)

    def to_text(self) -> str:
        """A plain terminal report: summary + spans + steps + LLM calls."""
        lines = [f"trace {self.id}"]
        for key, value in self._summary():
            if key != "run":
                lines.append(f"  {key:<10} {value}")
        for span in self.spans:
            lines.append(
                f"  span {span.agent} on {span.event_artifact_type or '-'}"
                f" ({span.latency_ms:.1f} ms)"
            )
            for step in span.produces:
                lines.append(
                    f"    step {step.name}  ops={step.operations}"
                    f"  {step.latency_ms:.1f} ms"
                )
            for call in span.llm_calls:
                lines.append(
                    f"    llm  {call.model or call.provider or '-'}"
                    f"  {call.prompt_tokens}+{call.completion_tokens} tok"
                    f"  {call.latency_ms:.1f} ms"
                )
            for write in span.writes:
                lines.append(f"    write {write.data_type} {write.artifact_id}")
        if self.decisions:
            lines.append("  decisions")
            for decision in self.decisions:
                line = (
                    f"    {decision.code} {decision.agent or '-'}"
                    f"/{decision.step or '-'}"
                    + (f" — {decision.reason}" if decision.reason else "")
                )
                if decision.detail:
                    line += " " + ", ".join(
                        f"{key}={value}"
                        for key, value in sorted(decision.detail.items())
                    )
                lines.append(line)
        return "\n".join(lines)

    def to_markdown(self) -> str:
        """Markdown report for a PR comment or CI summary."""
        lines = [f"## Trace `{self.id}`", ""]
        lines.append("| field | value |")
        lines.append("| --- | --- |")
        for key, value in self._summary():
            lines.append(f"| {key} | `{value}` |")
        if not self.spans:
            lines.extend(["", "_No spans._"])
            self._append_decisions_markdown(lines)
            return "\n".join(lines) + "\n"
        lines.extend(["", "### Spans", ""])
        for span in self.spans:
            lines.append(
                f"- **{span.agent}** on `{span.event_artifact_type or '-'}`"
                f" — {span.latency_ms:.1f} ms"
            )
            for step in span.produces:
                lines.append(
                    f"  - step `{step.name}` ({step.operations} ops,"
                    f" {step.latency_ms:.1f} ms)"
                )
            for call in span.llm_calls:
                lines.append(
                    f"  - LLM `{call.model or call.provider or '-'}`"
                    f" ({call.prompt_tokens}+{call.completion_tokens} tok,"
                    f" {call.latency_ms:.1f} ms)"
                )
            for write in span.writes:
                lines.append(f"  - write `{write.data_type}` `{write.artifact_id}`")
        self._append_decisions_markdown(lines)
        return "\n".join(lines) + "\n"

    def _append_decisions_markdown(self, lines: list[str]) -> None:
        if not self.decisions:
            return
        lines.extend(["", "### Decisions", ""])
        for decision in self.decisions:
            event = decision.event_artifact_type or decision.event_type or "-"
            reason = f" — {decision.reason}" if decision.reason else ""
            detail = (
                " ("
                + ", ".join(
                    f"`{key}={value}`" for key, value in sorted(decision.detail.items())
                )
                + ")"
                if decision.detail
                else ""
            )
            lines.append(
                f"- `{decision.code}` **{decision.agent or '-'}**"
                f"/`{decision.step or '-'}` on `{event}`{reason}{detail}"
            )

    def to_html(self) -> str:
        """A self-contained HTML report (no server, no external assets)."""
        rows = "".join(
            f"<tr><th>{html.escape(key)}</th><td>{html.escape(value)}</td></tr>"
            for key, value in self._summary()
        )
        spans: list[str] = []
        for span in self.spans:
            steps = "".join(
                f"<li><code>{html.escape(step.name)}</code>"
                f" — {step.operations} ops, {step.latency_ms:.1f} ms</li>"
                for step in span.produces
            )
            calls = "".join(
                f"<li><code>{html.escape(call.model or call.provider or '-')}</code>"
                f" — {call.prompt_tokens}+{call.completion_tokens} tok,"
                f" {call.latency_ms:.1f} ms</li>"
                for call in span.llm_calls
            )
            writes = "".join(
                f"<li><code>{html.escape(write.data_type)}</code>"
                f" <code>{html.escape(write.artifact_id)}</code></li>"
                for write in span.writes
            )
            body = ""
            if steps:
                body += f"<h4>Steps</h4><ul>{steps}</ul>"
            if calls:
                body += f"<h4>LLM calls</h4><ul>{calls}</ul>"
            if writes:
                body += f"<h4>Writes</h4><ul>{writes}</ul>"
            spans.append(
                f"<details open><summary><b>{html.escape(span.agent)}</b>"
                f" on <code>{html.escape(span.event_artifact_type or '-')}</code>"
                f" — {span.latency_ms:.1f} ms</summary>{body}</details>"
            )
        return (
            '<!doctype html><html><head><meta charset="utf-8">'
            f"<title>Trace {html.escape(self.id)}</title>"
            "<style>body{font:14px system-ui,sans-serif;max-width:900px;"
            "margin:2rem auto;padding:0 1rem;color:#111}"
            "table{border-collapse:collapse}th,td{text-align:left;padding:.25rem .75rem;"
            "border-bottom:1px solid #ddd}code{background:#f3f3f3;padding:.1rem .25rem}"
            "details{margin:.5rem 0;padding:.5rem;border:1px solid #ddd;border-radius:6px}"
            "summary{cursor:pointer}h4{margin:.5rem 0 .25rem}</style></head><body>"
            f"<h1>Trace <code>{html.escape(self.id)}</code></h1>"
            f"<table>{rows}</table>{''.join(spans)}"
            "<details><summary><h2>Decisions</h2></summary>"
            + (
                "<ul>"
                + "".join(
                    "<li><code>"
                    + html.escape(decision.code)
                    + "</code> <b>"
                    + html.escape(decision.agent or "-")
                    + "</b>/<code>"
                    + html.escape(decision.step or "-")
                    + "</code>"
                    + (" — " + html.escape(decision.reason) if decision.reason else "")
                    + (
                        " <small>"
                        + html.escape(
                            ", ".join(
                                f"{key}={value}"
                                for key, value in sorted(decision.detail.items())
                            )
                        )
                        + "</small>"
                        if decision.detail
                        else ""
                    )
                    + "</li>"
                    for decision in self.decisions
                )
                + "</ul>"
                if self.decisions
                else "<p><i>No decisions recorded.</i></p>"
            )
            + "</details></body></html>"
        )
