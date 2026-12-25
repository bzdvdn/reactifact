# Migrating to reactifact 0.46.0

0.46 is a broad tooling and reliability release: provider parity for Anthropic
and Gemini (native tools, reasoning, structured output), typed `ToolLoop`
events, the `ObservationStore` recipe, trace-to-test scenarios, a persistent
MCP client, declarative tool policies, extraction receipts/calibration,
join-ambiguity guards, audit hash-scope/canonicalization/dirty-version fields
and a safer PostgreSQL default schema. Two changes are breaking; everything
else is additive.

## 1. PostgreSQL tables default to the `reactifact` schema

`PostgresStore`, `PostgreSQLKVBackend`, `PostgresDocumentArchive`,
`PostgresJobLedger` and `PgVectorIndex` now create and query their tables in
the **`reactifact`** schema instead of the connection's current/search_path
schema (usually `public`). The schema is created on demand.

If you kept data in `public` (or another legacy schema), either:

- opt out for that object with `schema="public"` (or `schema=None` for
  unqualified search_path behavior), or
- move the tables once and keep the new default:

```sql
CREATE SCHEMA IF NOT EXISTS reactifact;
ALTER TABLE public.runs SET SCHEMA reactifact;
ALTER TABLE public.spans SET SCHEMA reactifact;
ALTER TABLE public.tags SET SCHEMA reactifact;
ALTER TABLE public.run_tags SET SCHEMA reactifact;
ALTER TABLE public.hitl_questions SET SCHEMA reactifact;
-- for PostgreSQLKVBackend:
ALTER TABLE public.kv_entries SET SCHEMA reactifact;
ALTER TABLE public.append_entries SET SCHEMA reactifact;
-- knowledge: move the postgres job ledger / document archive / pgvector tables
-- you created previously to `reactifact` as well.
```

A custom namespace must be a simple identifier:

```python
store = PostgresStore(dsn, schema="analytics")
legacy = PostgresStore(dsn, schema="public")
```

Legacy tables in the connection's current schema while the target `reactifact`
schema is empty no longer silently look like an empty store: initialization
raises an actionable `RuntimeError` explaining the move/`schema=` options. The
process also needs permission to create the schema (or the schema must be
pre-created and granted).

## 2. `ToolLoop.on_event` receives typed events

The subclass hook changed from `on_event(name: str, payload: dict)` to
`on_event(event: ToolLoopEvent)`. Import the event classes from
`reactifact.tools`:

```python
# before (<= 0.45)
from reactifact.tools import ToolLoop


class ResearchLoop(ToolLoop):
    async def on_event(self, name: str, payload: dict) -> None:
        if name == "llm_delta":
            print(payload["text"])
        elif name == "tool_result":
            print(payload["tool"], payload["ok"])


# after (0.46)
from reactifact.tools import TextDelta, ToolResultReady, ToolLoop, ToolLoopEvent


class ResearchLoop(ToolLoop):
    async def on_event(self, event: ToolLoopEvent) -> None:
        if isinstance(event, TextDelta):
            print(event.text)
        elif isinstance(event, ToolResultReady):
            print(event.tool, event.ok)
```

Each event has typed fields, `kind`, `to_payload()` (the old dictionary shape)
and `to_dict()`. `ToolCallsReady`, `ReasoningDelta`, `ObservationsFolded` and
`FinalAnswer` join the existing lifecycle events. If you need the old shape
temporarily, `event.kind, event.to_payload()` reproduces it.

The deprecated `recipes.run_tool_loop(on_event=...)` callback API is
**unchanged**; it still receives `(name, payload)`.

New conveniences:

- per-run listener: `await loop.run(context, user=..., on_event=callback)`;
- live iterator: `async for event in loop.iter_events(context, user=...): ...`;
- `ToolUse(..., on_typed_event=callback)` and
  `create_tool_agent(..., on_typed_event=callback)` add the typed callback
  alongside legacy `on_event`.

## 3. Anthropic/Gemini providers now map native tools and reasoning

Anthropic and Gemini providers now translate OpenAI-format tool history/tools
to `tool_use`/`tool_result` blocks and `functionCall`/`functionResponse` parts,
including streaming tool-call deltas. `parse_tool_calls` reads all three raw
shapes, so `ToolUse(mode="native")` and `ToolLoop` work with them; removing any
previous JSON-mode-only workaround is optional.

- Reasoning/thinking is no longer mixed into `LLMResponse.text`: Anthropic
  `thinking` blocks, Gemini `thought` parts and OpenAI-compatible
  `reasoning_content`/`reasoning` land in `LLMResponse.reasoning` (and
  `LLMResponseChunk.reasoning` when streaming). `RecordingLLM` stores it as
  `LLMCall.reasoning`, `MaskingLLM` restores placeholders in it, and
  `ScriptedLLM` accepts `reasoning_content`/`reasoning`.
- Structured output (`response_format` from `structured_llm` /
  `json_schema_llm`) maps natively: Anthropic adds a forced `tool_use` schema
  tool and parses its input JSON; Gemini sets
  `response_mime_type: application/json` plus `responseSchema`;
  OpenAI-compatible providers forward `response_format` as before.
- Usage and `finish_reason`/`stop_reason` are preserved consistently, including
  terminal stream chunks.

Custom `LLMProvider` implementations are unaffected: `LLMResponse.reasoning` and
`LLMResponseChunk.reasoning` default to `""`.

## 4. New additive tooling

- **`ToolPolicy`** — `reactifact.tools` exports `ToolPolicy`,
  `DefaultToolPolicy`, `ToolPolicyDecision`, `evaluate_tool_policy` and
  `policy_guard`. Pass `ToolLoop(tool_policy=DefaultToolPolicy())` (or
  `run_tool_loop(tool_policy=...)`) to evaluate declarative
  allow/deny/approve decisions before `guard_tool`; decisions are recorded as
  `tool_policy` trace decisions. In the blocking loop a denied/approval call is
  a `TOOL_BLOCKED` observation whose reason starts with `FORBIDDEN:` or
  `APPROVAL_REQUIRED:`. If you already gate destructive tools with HITL, pass
  `DefaultToolPolicy(allow_destructive=True)` or leave `tool_policy=None`.
- **`ObservationStore` recipe** — `reactifact.recipes` exports
  `ObservationStore`, `InMemoryObservationStore`, `ObservationStoreCompactor`
  and `make_observation_read_tool`; compose through `compact_history` to keep
  full tool outputs outside the prompt with paged `obs://` reads.
- **Trace-to-test** — `reactifact.testing` exports `TraceScenario` and
  `scenario_from_trace`; `ScenarioLab.from_trace(app, trace)` binds a lab, and
  `reactifact scenario --from-trace traces.db --run-id <id> --output scenario.json`
  exports a scenario (use `--dsn` for `PostgresStore`). Seeds are inferred from
  external trace reads; pass `seed=` explicitly when trace payloads were
  clipped.
- **Artifact expectations** — `reactifact` exports `Expectation`,
  `ExpectationOp`, `ExpectationAction`, `ExpectationManifest`,
  `ExpectationResult` and `ExpectationViolation`. Attach with
  `flow.node(..., expectations=[...], on_expectation_violation=ExpectationAction.BLOCK)`;
  checks run before commit (`BLOCK` raises, `FLAG` records a result artifact),
  the manifest hash is seeded into the Context and surfaced in `AuditReport`.
  `ApprovalState` is now a shared lifecycle enum exported by
  `reactifact.recipes`.
- **MCP lifecycle** — `reactifact.mcp` exports `MCPClient`,
  `mcp_stdio_client` and `mcp_http_client`: cached/refreshable tools, `prefix=`
  namespacing (`MCPTool.call_name` keeps the remote name), `refresh_tools()`,
  `attach(session)` after reconnect, and `list_resources`/`list_resource_templates`/
  `read_resource`/`list_prompts`/`get_prompt`. The existing `*_tools` helpers
  still work and accept `prefix=`.
- **MCP server tracing and multiple trace dashboards** — `reactifact.mcp`
  exports `MCPTraceConfig`, `MCPTraceContext`, `MCPRequestInfo`, `McpToolCall`
  and `mcp_columns`; pass `tracing=` to `create_mcp_server` to record one
  standalone `RunTrace` per `tools/call` with an `McpToolCall` write artifact
  and `ToolRun` (per-call scope/session/metadata, optional `MCPRequestInfo`
  callback argument with request id/transport/protocol/clientInfo, opt-in
  arguments, redaction/limits, optional `classify_error`). Multiple
  `create_trace_router` instances can share one store with different
  `prefix`/`scope`/`columns`; pass `dashboard_id=` to isolate browser
  column/views preferences.

## 5. What stays

- There is still no `Agent` façade: use `Flow` / `create_tool_agent` /
  `ToolLoop` / `ToolUse`.
- `run_tool_loop(...)` remains a deprecated compatibility wrapper with its
  legacy callback signature.
- Durable execution and a distributed runner are deferred to a later release.

## 6. Support example: approval hash tags and legacy pending questions

The example `PendingQuestion` now stores `decision_hash_algorithm` and
`decision_hash_canonicalization` with the decision binding. Untagged pre-0.46
bindings are verified with the frozen `reactifact.legacy.canonical_json_v1`
canonicalizer and resolve to `ApprovalState.LEGACY`; missing binding/hash
metadata or unsupported verifier tags resolve to `UNVERIFIABLE` and must be
drained or re-asked (never auto-approved). `Reply.approval_hash_canonicalization`
records the canonicalization tag that verified the hash.

Rolling deploy: write the tags in the same state commit as the decision/pending
question, and enable the legacy read path only after old workers are drained or
all writers emit tags. Otherwise an old worker can produce an untagged hash while
new code is reading; surface those rows for re-ask/reconciliation instead of
silently applying them.
