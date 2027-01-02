# Recipes

`reactifact.recipes` contains reusable building blocks that encode patterns which
recur in every demo. Importing `reactifact.recipes` does not pull in additional
dependencies — everything is built on the core.

## `llm_step` — a typed single-call agent

`llm_step` mounts a typed Flow node: input port → `structured_llm` → output
port. It owns no context and no `.ask()` method; contracts, traces, budgets,
replay and provenance come from the normal runtime:

```python
from pydantic import BaseModel
from reactifact import Flow, RunConfig, RuntimeResources
from reactifact.recipes import llm_step

class Question(BaseModel):
    text: str

class Answer(BaseModel):
    text: str

flow = Flow("qa")
question = flow.input(Question)
answer = llm_step(
    flow,
    source=question,
    output=Answer,
    system="Answer in one short sentence.",
    prompt=lambda q: q.text,      # omitted -> data.text
    name="answer",
)
flow.output(answer)
app = flow.compile(
    config=RunConfig(resources=RuntimeResources.from_env()),
)
result = app.run(Question(text="What are the three states of water?"))
print(result.latest(Answer).data.text)
```

The output gets a stable id (`answer:<source-id>` lowered from the model name),
links to its input with `derived_from` provenance (disable with `provenance=None`),
and returns `None` on no provider/unparseable reply. For tools use
`create_tool_agent(flow, source=..., output=..., tools=..., finish=...)`;
`llm_step` is the small structured-call recipe, not a separate facade. With
`hitl=True`, pass `approval_schema=Model` to attach a typed form schema to
destructive-tool approval questions (the typed answer needs a boolean
`approved` field). Pass `tool_policy=DefaultToolPolicy()` (or a custom
`ToolPolicy`) with `hitl=True` to bridge policy decisions into the HITL gate:
`"approve"` becomes an approval question with policy metadata in `notes`,
`"deny"` becomes a blocked observation, and `"allow"` runs the call.

## `find` / `find_all` — locate typed artifacts in `inputs`

A step whose agent declares more than one `Consume` type receives a flat
`list[Artifact[Any]]`; picking out "the one Question" or "all the Evidence"
is the same `next((a for a in inputs if isinstance(a.data, X)), None)` in
nearly every step. `find`/`find_all` are a typed one-liner for it:

```python
from reactifact.recipes import find, find_all

question = find(inputs, Question)          # Artifact[Question] | None
evidence = find_all(inputs, Evidence)       # list[Artifact[Evidence]]
```

## `add_search_sources` / `search_sources` — typed search

`search_sources` is the pure part: it fans out and returns ranked, scoped refs
without touching a context effect slot. `add_search_sources` mounts the typed
Flow node: it wakes on a source artifact, runs the pure search, and creates each
ref as an **idempotent** `SourceRef` artifact (`id=f"ref:{stable_id}:{owner}"`):

```python
from reactifact import Flow
from reactifact.recipes import add_search_sources

flow = Flow("rag")
question = flow.input(Question)
refs = add_search_sources(
    flow,
    source=question,             # query defaults to data.text; owner to artifact.id
    query=lambda artifact: artifact.data.text,
    owner_id=lambda artifact: artifact.id,
    limit=5,
    name="search",
)  # Port[SourceRef]: one ref artifact per ranked hit
```

`query`, `owner_id`, `query_id` and `extra_metadata` may be values or callables
receiving the source `Artifact`. The node polls every configured source in
`context.resources.sources`, ranks by score, keeps the top `limit`, and tags
each ref with `owner_id`/`query_id`. `on_start`/`on_count` hooks receive progress
events.

The pure helper remains available when you want to build artifacts yourself
inside a custom Flow node:

```python
from reactifact.recipes import search_sources, source_ref_id

refs = await search_sources(context, query, owner_id=query_id, limit=5)
return [Artifact(ref, id=source_ref_id(ref, query_id)) for ref in refs]
```

Idempotency matters: the caller runs a search once per turn (guarded by its own
marker) but may *re-run* on retries; the same ids are re-created, never
duplicated.

## `add_materialize_doc` — lazy reference resolution

```python
from reactifact import Flow
from reactifact.recipes import add_materialize_doc

flow = Flow("rag")
ref = flow.input(SourceRef)
docs = add_materialize_doc(
    flow,
    source=ref,
    doc_type=TypedDoc,
    text_field="content",
    field_map={"path": "locator"},
)  # Port[TypedDoc]
```

The short form builds the document from `doc_type=`, filling `text_field` with
the resolved content and matching fields from the ref (`locator`, `source_id`,
`title`, `query_id`, `score`, `metadata`). For anything custom, keep the
factory form:

```python
docs = add_materialize_doc(
    flow,
    source=ref,
    doc_type=TypedDoc,
    doc_factory=lambda _ctx, ref, content: TypedDoc(
        query_id=ref.data.query_id,
        path=ref.data.locator,
        content=content,
    ),
    relation="resolved_from",
)
```

`add_materialize_doc` wakes on an `Artifact[SourceRef]` port, creates the
document under a stable `resolved:{ref_id}` id, and links it back with the
configured relation. An already-resolved document is reused with
`refresh=False` (the default re-fetches); a missing source or resolve failure
does not crash — it calls `on_error(ref, exc)` and returns `None`.

Because sources return *references*, not payloads, documents are fetched
**lazily, only when needed** — the rule in the research demo is "resolve a page
only after the model ranks it relevant".

The produced document is linked back:
`TypedDoc ──resolved_from──► SourceRef` (§34), so the provenance walk
`Answer → Claim → Evidence → Doc → SourceRef` stays complete.

Pass `capture=True` (and optionally `extractor=ExtractorIdentity(...)`) to pin
the extraction layer too: the node also creates a `SourceCapture` artifact
(`capture:resolved:{ref_id}`) with the raw-source digest, extractor identity and
status, linked `doc --extracted_from--> capture --materialized_from--> SourceRef`.
A failure emits a `failed` capture instead of only calling `on_error`. See
[Sources](sources.md#captured-resolution-extraction-receipts).

## `add_status_transition` — deterministic lifecycles

Status machines model "an artifact that moves through states" (a research turn:
`researching → answerable → answered`). The transition is a **pure function of
current state**:

```python
from reactifact import Flow
from reactifact.recipes import StatusState, add_status_transition

flow = Flow("research")
turn = flow.input(ResearchTurn)


def next_status(state: StatusState[ResearchTurn]) -> str | None:
    if state.any(Answer):
        return "answered"
    return None


add_status_transition(
    flow,
    source=turn.changed,
    next_status=next_status,
    terminal={"answered", "insufficient"},
    on_transition=lambda context, key, old, new: context.announce(
        f"Research status: {old} → {new}", kind="status", query_id=key
    ),
    name="status",
)
```

`add_status_transition` mounts one typed Flow node and returns the target port.
Mechanics:

- `next_status(state)` receives a typed `StatusState[StatusT]`: the target plus
  inputs restricted to the owner key. `state.status`, `state.all(T)`,
  `state.any(T)` and `state.latest(T)` replace manual
  `list_artifacts(T)` + `query_id == key` filtering.
- The owner key defaults to `query_id_field` (`"query_id"`) or the artifact id;
  picks the latest target artifact by `updated_at`; terminal statuses stop the
  machine.
- `None` or unchanged status is a no-op; otherwise the node returns an
  `Updated` optimistic update of the target.
- `on_transition(context, key, old_status, new_status)` runs before the update.

Put verify logic into another node reacting to status changes — the machine and
verifier stay separate, deterministic and unit-testable.

## `add_turn_context` — one conversation context per turn

`Transcript` renders a window but takes `Context`; `add_turn_context` turns the
common chat shape into a typed Flow node: current query, previous query, bounded
history, rolling digest and a follow-up flag. Downstream nodes consume
`TurnContext` and never reconstruct the conversation themselves.

```python
from reactifact import Flow
from reactifact.recipes.conversation import TurnContext, TurnFacts, add_turn_context

flow = Flow("chat")
user = flow.input(UserQuery)


def build_dialogue(facts: TurnFacts) -> DialogueContext:
    return DialogueContext(
        query_id=facts.trigger.id,
        history="\n".join(m.text for m in facts.history),
        prior_question=facts.previous_query or "",
        prior_answer=(
            facts.previous_answer.data.text
            if facts.previous_answer is not None
            else ""
        ),
    )


turn_context = add_turn_context(
    flow,
    source=user,
    user_type=UserQuery,
    assistant_type=Answer,
    digest_type=Digest,             # optional; reads digest_id="digest"
    artifact_type=DialogueContext,  # custom build target
    window=12,
    ensure=True,                    # idempotent per turn
    follow_up=my_follow_up,         # optional deterministic default
    build=build_dialogue,           # TurnFacts -> your artifact
    name="turn_context",
)
```

The node emits `TurnContext` (or `artifact_type=`) with id `turn:{trigger.id}`;
`history` is bounded to the current trigger and keeps `turn`/`session_id`.
`TurnFacts` includes trigger, current/previous query, previous artifact/answer,
history, digest and follow-up flag. `ensure=True` makes a re-run a no-op.

## `add_window_summarizer` — periodic conversation checkpoints (§27, §37)

Long-running chat memory is just state: message artifacts accumulate, and a
summarizer condenses the recent window every N messages into a checkpoint
artifact. The builder mounts a typed Flow node that owns the window size,
cadence, and idempotency; the domain owns *how* to summarize and *what* the
summary artifact looks like:

```python
from reactifact import Flow
from reactifact.recipes import add_window_summarizer, llm_summarizer


class Summary(BaseModel):
    round: int
    text: str


def build_summary(round_no: int, text: str) -> Summary:
    return Summary(round=round_no, text=text)


flow = Flow("chat")
message = flow.input(Msg)
summary = add_window_summarizer(
    flow,
    source=message,
    artifact_type=Summary,
    summarize=llm_summarizer("Condense the recent conversation into a short memory note."),
    build=build_summary,
    window=8,   # messages fed into one summary
    every=4,    # produce a new checkpoint every N messages
    name="chat",
)
```

- `summarize(resources, history) -> str | None` — your callback (or
  `llm_summarizer(system=...)`, a thin wrapper over `llm_reply`); `None`
  triggers the recipe's `fallback` (default: a truncated-history string, never
  a crash).
- `build(round_no, text) -> Summary` — you own the summary artifact's shape;
  the recipe never guesses field names.
- The summary id is derived from the message count (`summary:{round}` by
  default), so re-running the same generation never duplicates a summary.
  Batched creation is handled: the latest completed round is produced even when
  several messages arrive in one generation.
- `render`/`order_key`/`id_of` are all overridable if the defaults (role/text
  rendering, `created_at` ordering) don't fit your artifact.
- Pass several source ports (`source=[question, answer]`) so one checkpoint
  covers a heterogeneous thread.

**Do not pair it with `add_window_pruner`.** The checkpoint cadence is based on
the message count, and pruning stops that count from growing, so the next
checkpoint never arrives. Use `add_rolling_digest_summarizer` when the raw
window must be bounded (and summarized), or `add_window_pruner` alone when you
only need a bounded raw transcript:

```python
from reactifact.recipes import add_window_pruner

flow = Flow("prune")
message = flow.input(Msg)
add_window_pruner(flow, source=message, keep=8)
```

`add_window_pruner` is also standalone-useful and accepts one source port or a
sequence of ports.

`provenance=` is forwarded to the Flow node; with `provenance=DERIVED_FROM` the
created summary is linked to the message that woke the node.

See `tests/test_recipes_memory.py` for the runnable cases.

## `add_rolling_digest_summarizer` — one growing memory instead of per-round checkpoints (§27, §37)

`add_window_summarizer` keeps every round's snapshot around; some apps instead
want a single memory note that keeps accumulating, with only a small raw
tail kept verbatim. `add_rolling_digest_summarizer` is that other shape: once
the conversation passes `trigger` messages, it folds everything older than
`window` into one digest artifact — each fold rewrites the digest from the
*previous* digest text plus the newly stale messages — and deletes the
folded messages itself:

```python
from reactifact import Flow
from reactifact.recipes import add_rolling_digest_summarizer, llm_digest_summarizer


class Digest(BaseModel):
    text: str


def build_digest(text: str) -> Digest:
    return Digest(text=text)


flow = Flow("chat")
message = flow.input(Msg)
digest = add_rolling_digest_summarizer(
    flow,
    source=message,
    artifact_type=Digest,
    summarize=llm_digest_summarizer("Fold the new messages into the running memory note."),
    build=build_digest,
    window=8,    # messages kept raw
    trigger=12,  # fold once the conversation passes this length
    name="chat",
)
```

- Pass one source port or a sequence (`source=[question, answer]`) — e.g.
  `[Question, FinalResponse]` when a conversation is two artifact types
  interleaved rather than one `Msg` model. They're merged and ordered by
  `order_key` before the window/trigger math runs.
- `summarize(resources, previous_digest_text, stale_artifacts) -> str | None`
  gets the stale artifacts as a raw list, *not* a pre-rendered string — the
  recipe never flattens messages into text for you. That matters when you
  already have a role/content prompt builder, or the message types don't
  reduce to one `role`/`text` shape: write your own rendering inside
  `summarize` and there's no round-trip through this recipe's string format
  to worry about. `llm_digest_summarizer(system=...)` is the opt-in default
  for callers who *do* want a plain text-in/text-out prompt — it renders with
  `role: text` lines (override via its own `render=`) and labels the previous
  digest and the new history as two sections of one user turn. `None` from
  either path triggers `fallback`, which defaults to appending a
  truncated-history line to the previous digest rather than dropping it.
- `build(text) -> Digest` — you own the digest artifact's shape; `digest_text`
  is the matching reader (default: `artifact.data.text`) if your shape
  doesn't use a `text` field.
- The digest lives at one stable id (`digest` by default, via `digest_id`) —
  each fold refreshes it in place rather than creating a new artifact.
- Don't pair this with `add_window_pruner`: pruning deletes without folding
  first, which loses the content this recipe means to condense. It manages its
  own raw window and needs nothing else.
- `provenance=` is forwarded to the Flow node; with `provenance=DERIVED_FROM`
  the refreshed digest is linked (`derived_from`) to the message that triggered
  the fold.

### `llm_digest_summarizer` and `ChatMemory.from_transcript`

`llm_digest_summarizer` covers the whole "fold stale turns into a digest"
callback, including the fallback policy:

```python
from reactifact.recipes.conversation import MessageSpec, Transcript
from reactifact.recipes.memory import llm_digest_summarizer

transcript = Transcript([
    MessageSpec(UserQuery, "user"),
    MessageSpec(Answer, "assistant"),
])

summarize = llm_digest_summarizer(
    SUMMARY_SYSTEM,
    user=SUMMARY_USER,             # PromptTemplate with {previous}/{history}
    render=transcript.render,      # typed role lines
    schema=AnswerBody,             # structured call; omit for plain text
    max_fallback_chars=4000,
    attempts=1,
    temperature=0.2,
    max_tokens=800,
)
memory = ChatMemory.from_transcript(
    transcript,
    keep=settings.chat_memory_keep,
    summarize=summarize,
    summary_type=ConversationDigest,
    compact_commits=settings.chat_memory_commits,
)
```

The callback returns the previous digest when there is no new history, skips
the LLM when `resources.llm is None`, and falls back to
`previous + "\n" + history` (truncated) when the provider raises, returns
`None`, or returns blank text. `fallback=` overrides that policy.

### Token-aware compaction

Token budgets complement the count-based memory recipes when a conversation
must fit a provider context window. `add_token_budget_compactor` measures the
previous digest plus all collected messages with a `TokenCounter` (default
`HeuristicTokenCounter`, ~3.5 chars/token) and folds the oldest messages into
the digest only once the combined estimate exceeds `max_tokens`; the newest
`keep_recent` messages stay raw (at least one is always kept — `max_tokens` is
a soft cap):

```python
from reactifact.flow import Flow
from reactifact.recipes import add_token_budget_compactor

flow = Flow("chat")
message = flow.input(Msg)
add_token_budget_compactor(
    flow,
    source=message,
    artifact_type=Digest,
    max_tokens=2_000,
    keep_recent=2,
    summarize=summarize,     # (resources, previous, stale) -> str | None
    build=Digest,            # or build=lambda text: Digest(text=text)
    name="memory",
)
```

- `ChatMemory(max_tokens=2_000, summarize=..., summary_type=Digest)` uses this
  compactor instead of count-based rolling digests; `keep` becomes the minimum
  recent raw messages (default 1); `token_counter=` plugs a real tokenizer.
- `TokenBudgetHistoryCompactor(max_tokens=..., token_counter=..., summarize=,
  keep_recent=1)` is the `ToolLoop` transcript counterpart: it keeps the newest
  message groups (an assistant tool-call message stays grouped with its tool
  responses) and replaces older ones with one bounded summary message. Pass
  `ToolLoop(history_max_tokens=2_500, history_token_counter=...,
  history_keep_recent=1, history_summarize=...)` to wire it into the base
  `compact_history` hook without a subclass; helpers `history_tokens`,
  `message_tokens` and `truncate_to_tokens` inspect the estimate.
- `ObservationStoreCompactor(store, keep_recent=..., max_tokens=...)` adds a
  token cap to the inline recent tool observations (the newest still stays
  inline; older ones fold to `obs://<id>`).
- `reactifact.token_counters` provides provider-aware `TokenCounter`
  implementations for `token_counter=`: `TiktokenTokenCounter` (optional
  `pip install tiktoken`; lazy encoder + cache), `AnthropicTokenCounter`
  (`/v1/messages/count_tokens`), `GeminiTokenCounter`
  (`models/{model}:countTokens`), generic `HttpTokenCounter`, and
  `CachingTokenCounter` to memoize any counter by sha256. Endpoint adapters are
  synchronous, cached by default (`cache_entries=`) and raise `TokenCountError`
  unless an explicit `fallback=` counter is supplied.

## Branching with union returns

The typed Flow branch shape is a node returning a union; each variant becomes a
case port with `node.case(Model)`:

```python
from reactifact import Flow

flow = Flow("research")
turn = flow.input(ResearchTurn)


def route(turn: ResearchTurn) -> MetaAnswer | RagAnswer:
    return RagAnswer(query_id=turn.query_id) if turn.domain == "rag" else MetaAnswer()


routed = flow.node(route, inputs={"turn": turn}, name="route")
meta = flow.node(meta_handler, inputs={"answer": routed.case(MetaAnswer)}, name="meta")
rag = flow.node(rag_handler, inputs={"answer": routed.case(RagAnswer)}, name="rag")
flow.output(meta).output(rag)
```

Only the produced variant wakes its case port. For string/field routing with a
deterministic fallback use `add_router(flow, Router(), source=...)`; for
correlated fan-in use `flow.join(...)` or `flow.any_of(...)`.

Multiple producers of one artifact type are normal in a reactive graph.

## `add_seed_request` — turn the current request into an artifact

The web layer passes per-request data through `Runtime.arun(request=...)`; this
recipe writes the typed value as an ordinary artifact with a stable id:

```python
from reactifact import Flow
from reactifact.recipes import add_seed_request

flow = Flow("seed")
query = flow.input(UserQuery)
seed = add_seed_request(
    flow,
    source=query,
    identity_type=UserContext,
    request_key="user",       # request["user"] when it is already UserContext
    id="user_context",        # or ArtifactKey / callable
    name="seed",
)
```

For more control pass `build=build_user_context` (`(query, request) ->
UserContext | None`) instead of `request_key`; `build` and `request_key` are
mutually exclusive. `id` accepts a fixed string, an `ArtifactKey` (called with
`query.id`) or a callable `(query) -> str`.

## `add_scoped_cleanup` — drop a turn's scratch by scope

`add_scoped_cleanup` reacts to a terminal artifact port and deletes scratch
artifacts sharing its correlation value (`query_id` by default), leaving other
turns untouched.

```python
from reactifact import Flow
from reactifact.recipes import add_scoped_cleanup

flow = Flow("cleanup")
terminal = flow.input(Answer)
add_scoped_cleanup(
    flow,
    source=terminal.created,
    scratch_types=(DialogueContext, TurnIntent, ResearchTurn, Evidence),
    scope="query_id",          # field name, Scope(...) or callable
    name="cleanup",
)
```

It returns `Deleted(...)` results, so contracts declare real `deletes=(...)`
without pretending the cleanup creates an `Answer`. `scope` is required; pass
`None` explicitly for a deliberate global cleanup. `add_ephemeral_cleanup` and
`add_prefixed_cleanup` cover id-derived scratch artifacts.

## `add_keyed_cleanup` — drop a turn's scratch by `ArtifactKey` ids

When artifacts use stable `ArtifactKey` ids, cleanup can address them directly
instead of scanning by type:

```python
from reactifact import ArtifactKey, Flow
from reactifact.recipes.cleanup import add_keyed_cleanup

AnswerKey = ArtifactKey(Answer, prefix="answer", field="query_id")
IntentKey = ArtifactKey(TurnIntent, prefix="intent", field="query_id")
ContextKey = ArtifactKey(DialogueContext, prefix="context", field="query_id")

flow = Flow("cleanup")
terminal = flow.input(Answer)
add_keyed_cleanup(
    flow,
    source=terminal.created,
    scratch_keys=[IntentKey, ContextKey],
    name="cleanup",
)
```

Keys should share the terminal's correlation field (`query_id`) or be singleton
keys. Cleanup returns `Deleted(...)`, so contracts stay honest about deletes.

## `add_cleanup_plan` — scoped and keyed cleanup in one node

When a turn has both arbitrary-id scratch artifacts and stable-key artifacts,
`add_cleanup_plan` combines the two without two competing cleanup nodes:

```python
from reactifact import ArtifactKey, Flow
from reactifact.recipes import add_cleanup_plan
from reactifact.tools.use import ToolAnswer

AnswerKey = ArtifactKey(Answer, prefix="answer", field="query_id")
ToolAnswerKey = ArtifactKey(ToolAnswer, prefix="tool_answer", field="query_id")

flow = Flow("cleanup")
terminal = flow.input(Answer)
add_cleanup_plan(
    flow,
    source=terminal.created,
    scoped=(Evidence, ResearchTurn),
    keyed=(ToolAnswerKey,),
    scope="query_id",
    name="cleanup",
)
```

It returns `Deleted(...)` for both lists in one cleanup pass per terminal
artifact. Use the scoped/keyed builders separately only when you need one kind.

## `ToolLoop` — a bounded native tool-calling loop (§46, §47)

`reactifact.tools.native` deliberately ships one-turn helpers, not a loop.
When you do want the loop — bounded rounds, parallel calls, a forced final
answer, streaming deltas, hooks and policies — `ToolLoop` is the canonical
core loop (`reactifact.tools.ToolLoop`, also used by native `ToolUse`), not a
reactive agent. Subclass it to override hooks, or use `ToolLoop(...)` directly
with the default no-op hooks. The old `run_tool_loop(...)` function remains in
`reactifact.recipes` as a deprecated compatibility wrapper.

```python
from reactifact.tools import ToolLoop


class ResearchLoop(ToolLoop):
    async def on_tool_result(self, observation):
        await store.save(observation)

    async def guard_tool(self, tool, call):
        return "approval required" if tool.destructive else None

    def summarize_observation(self, observation):
        return f"{observation.name}: {observation.model_output[:500]}"


# inside a step with `context: Context` and `effects: Effects`
loop = ResearchLoop(
    system="You are a research assistant.",
    tools=[search_knowledge, read_source],
    mandatory="read_source",
    max_rounds=6,
    max_observation_chars=4_000,   # cap what goes back into the prompt
    redact_tool_outputs=True,      # apply resources.redactor to tool output
)
result = await loop.run(context, user=question)
effects.create(Answer(text=result.text))
```

`source` is `Context | RuntimeResources | LLMProvider | None` (the same sources
`native_complete` accepts); pass it to the constructor or to `run(source, ...)`,
and `resources=` when the source is a provider or `None`. Per-run `user=`,
`messages=` and `resources=` override the configured defaults; per-run state is
local, so one configured loop can be reused or shared across concurrent runs.

- Overridable behavior hooks (all have safe defaults): `on_event`,
  `on_tool_result`, `guard_tool`, `compact_history`, `summarize_observation`,
  `fallback`, `redact_output`. Native `tool_calls` and DSML/XML textual
  fallback are parsed by default; malformed JSON is rejected early with
  `BAD_ARGS` (`ToolCall.parse_error`).
- `stream=True` uses `native_stream` + `NativeStreamAccumulator`; text and
  tool-call deltas are emitted as typed `TextDelta` / `ToolCallDeltaEvent`
  objects through `on_event`, while each round still receives a complete
  response.
- `guard_tool(tool, call)` returns a reason string to block a call before
  execution (`TOOL_BLOCKED`).
- `tool_policy=` evaluates a declarative `ToolPolicy` before `guard_tool`.
  `DefaultToolPolicy(...)` uses `Tool` metadata (`destructive`,
  `requires_approval`, `mutating`) and the `Context` authorizer; it returns a
  `ToolPolicyDecision(action="allow"|"deny"|"approve", reason=, code=,
  policy=)`. Blocked calls surface as `TOOL_BLOCKED` observations (the reason
  includes the code, e.g. `APPROVAL_REQUIRED: ...` or `FORBIDDEN: ...`) and
  every decision is recorded as a `tool_policy` trace decision with action,
  code, tool, call id and round. `policy_guard(policy)` adapts the same object
  to `guard_tool`; custom policies implement `evaluate(tool, call, context)`
  sync or async. In HITL flows pass the policy to `ToolUseHITL(tool_policy=...)`
  or `create_tool_agent(..., hitl=True, tool_policy=...)` to route `approve`
  into a `PendingQuestion(kind=approve)` and `deny` into a blocked observation.
- `compact_history(history, observations, round_no)` runs after each round's
  tool messages/folding and may rewrite or prune the mutable history (for
  token-aware pruning or external observation-store substitutions).
  `history_max_tokens=` (with optional `history_token_counter=`,
  `history_keep_recent=`, `history_summarize=`) enables the built-in
  `TokenBudgetHistoryCompactor` on the base hook.
- `tool_pacing=ToolPacing(max_concurrent=..., rate_limit=ToolRateLimit(...),
  per_tool_rate_limits={...}, circuit_breaker=CircuitBreakerPolicy(...))` bounds
  parallel tool calls, rate-limits attempts and opens a per-tool circuit
  breaker; while open a call returns a typed `CIRCUIT_OPEN` observation
  (`ToolError(code="CIRCUIT_OPEN")`) instead of executing, then allows one
  half-open trial after `cooldown_seconds`.
- `on_tool_result(observation)` receives the sanitized full `ToolObservation`
  (including `result`/`data`) before prompt truncation.
- `on_event(event: ToolLoopEvent)` receives typed lifecycle events:
  `RoundStarted`, `RoundEnded`, `ToolCallsReady`, `TextDelta`,
  `ToolCallDeltaEvent`, `ReasoningDelta`, `ToolCallStarted`,
  `ToolResultReady`, `ObservationsFolded` and `FinalAnswer`; each exposes
  `kind`, typed fields, `to_payload()` (the legacy dict shape) and `to_dict()`.
  Tool events carry `round`, `call_id` and `target_tool` (the real target for
  `invoke_tool`); `RoundEnded` carries `finish_reason`, raw text and parsed
  tool names; `ReasoningDelta` carries provider thinking text separately from
  `TextDelta`; `FinalAnswer` carries `stop_reason`/`budget_source`. Lifecycle
  events also emit `Context.announce` progress when the source is a `Context`.
  Pass `on_event=` to `run()` for a per-run listener (sync or async) or consume
  `async for event in loop.iter_events(...)`; the subclass hook still runs
  first. `ToolUse(..., on_typed_event=...)` and
  `create_tool_agent(..., on_typed_event=...)` add a typed callback alongside
  the legacy `(name, payload)` `on_event`.
- `fallback(context, history, text)` handles textual tool markup when no calls
  were parsed or in the forced final answer after `max_rounds`. A non-empty,
  markup-free return becomes the final text (`stop_reason="fallback"`);
  otherwise markup is filtered and `result.text=""`, never raw DSML/XML.
- The turn's `Budget` is honoured between rounds: `max_tool_calls` caps
  executions (extra calls come back as tool errors), `max_seconds` and
  token/cost limits stop new rounds. An explicit `ToolLoop(max_tool_calls=...)`
  overrides `budget.max_tool_calls`; `0` executes no calls.
  `final_answer_on_budget=False` returns `stop_reason="budget"` without
  spending one more provider call, while `"last_text"` returns
  `last_assistant_text` as `text` (default `True` forces a plain-text answer).
  `ToolLoopResult.budget_source` reports which limit fired (`tool_calls`,
  `seconds`, `tokens`, `cost`).
- `ToolLoopResult.stop_reason` is `completed`, `max_rounds`, `budget`,
  `provider_error` or `fallback`; `error` carries the failure detail. Tool
  failures are typed: `ToolOutput.failed(ToolError(code=, message=,
  retryable=))` surfaces as `ToolObservation.error_info`, and
  `retry_tool_errors=True` retries only `retryable=True` ones
  (`tool_retry_attempts`/`tool_retry_delay` control backoff; retries count as
  tool executions for the effective `max_tool_calls` limit).
- Model-facing observations can be compacted without touching the full result:
  set `ToolOutput(llm_text=...)` or `llm_data=...`, or override
  `Tool.compact_for_model(data)` (also `@tool(compact_for_model=...)`).
  `ToolObservation.output`/`.data`/`.result` keep the full value;
  `ToolObservation.model_output` is what the transcript gets (then redacted and
  capped). A tool's own `max_observation_chars` overrides the loop value.
- `keep_recent_observations=N` keeps the last N full tool messages and folds
  older ones into short summaries (`summarize_observation` customizes the
  summary), emitting an `observations_folded` event and trace decision while
  `result.observations` retains all full observations.
- `deferred_tool_groups=[DeferredToolGroup(...)]` adds a built-in `load_tools`
  tool: group names stay visible in its description while schemas load on
  demand. `load_tools(group_id, tool_names=[...])` activates only requested
  tools (loaded-but-unrequested stay cached); omit `tool_names` to load the
  whole group or pass `[]` to activate none. The same groups work through
  native `ToolUse`.
- `ToolCatalog(tools=..., groups=..., ranker=..., resolver=...)` adds a full
  lazy catalog with `search_tools` and `invoke_tool` built-ins.
  `invoke_tool(name, arguments)` resolves active/loaded/lazy/`resolver` tools,
  validates arguments against the target schema and runs the target through
  the normal trace/budget/retry/compaction path; observations and events use
  the real target name. `tool_selector=ctx -> ToolFilter(...)` chooses visible
  groups/tags/names per round while domain routing rules stay in the app.
- `Tool` metadata controls the model surface and scheduling:
  `llm_visible=False`/`internal=True` hides an executor; `parallel_safe=False`
  makes a call an exclusive sequential barrier; `concurrency_key` serializes
  calls sharing a key; `parallel=False` makes the whole loop sequential.
- `run_tool_loop(...)` (in `reactifact.recipes`) is deprecated and emits
  `DeprecationWarning`; it still accepts the old callback kwargs and maps them
  to `ToolLoop` hooks. Prefer `ToolLoop(...).run(...)` from
  `reactifact.tools`.

A runnable domain subclass — `guard_tool`, `summarize_observation`,
`on_tool_result`, streaming events and explicit `max_tool_calls` — lives in
[`examples/tool_loop_policy.py`](https://github.com/bzdvdn/reactifact/blob/master/examples/tool_loop_policy.py).
MCP tools from `reactifact.mcp` plug into the same `tools=` list as ordinary
`Tool`s.

```python
from reactifact.tools import DeferredToolGroup, ToolCatalog, ToolFilter, ToolLoop

catalog = ToolCatalog(
    tools=[doc_describe],
    groups=[
        DeferredToolGroup(
            group_id="edit",
            display_name="Edit",
            description="Model editing tools",
            tool_names=["paint_elements"],
            loader=load_edit_tools,
            tags=("revit",),
        )
    ],
    ranker=my_ranker,
)

loop = ToolLoop(
    system="Use search_tools/invoke_tool or load_tools as needed.",
    tools=[],
    catalog=catalog,
    tool_selector=lambda ctx: ToolFilter(groups={"edit"}) if ctx.round == 1 else None,
)
result = await loop.run(context, user=question)
```

### Resuming a loop

`ToolLoopResult.messages` is the full OpenAI-format transcript: assistant
`tool_calls` plus matching `tool` messages. Continue from it instead of
replaying completed calls:

```python
loop = ToolLoop(tools=tools)
first = await loop.run(context, messages=messages)

if first.stop_reason == "max_rounds":
    second = await loop.run(
        context,
        messages=[
            *first.messages,
            {"role": "user", "content": "You must check Confluence before answering."},
        ],
    )
```

The model sees the prior tool results, so it does not repeat completed calls.
Ids are normalised per loop (and seeded from a prepared transcript), so a
provider that omits `tool_call.id` or repeats textual markers cannot corrupt
the history.

### ObservationStore: keep full tool results out of the prompt

Large tool/MCP outputs are useful for audit and follow-up reads but expensive
to feed back into every model round. `reactifact.recipes` ships a small opt-in
recipe over the `ToolLoop` hooks above:

```python
from reactifact.recipes import (
    InMemoryObservationStore,
    ObservationStoreCompactor,
    make_observation_read_tool,
)

store = InMemoryObservationStore()
compactor = ObservationStoreCompactor(store, keep_recent=1)

class StoredLoop(ToolLoop):
    async def compact_history(self, history, observations, round_no):
        await compactor(history, observations, round_no)

loop = StoredLoop(
    system="Research carefully, then answer.",
    tools=[*tools, make_observation_read_tool(store)],
)
```

- `ObservationStore` is a tiny structural protocol with `put(observation) ->
  id` and `get(id) -> ToolObservation | None`; both methods may be sync or
  async, so an in-memory dict, JSON file, Redis or SQL table all fit.
- `InMemoryObservationStore` is the zero-config reference (not persistent
  across restarts).
- `ObservationStoreCompactor(store, keep_recent=N, max_tokens=None)` stores
  observations and folds older tool messages into `obs://<id> — <summary>`
  while the latest `N` tool messages stay inline; with `max_tokens=` the inline
  window is additionally capped by estimated tokens (`token_counter=`). The
  newest inline tool message always stays. `save_all=True` (default) stores
  every observation eagerly; `save_all=False` stores only folded ones.
  Customize the summary with `summarize_observation` or `summary=`.
- `make_observation_read_tool(store)` returns a paged `read_observation` tool
  (`observation_id`, `offset`, `limit`) with `next_offset` pagination metadata
  and a structured `NOT_FOUND` error for unknown ids.

Nothing here is hard-coded into core `ToolLoop`; compose the pieces through
hooks (or use your own store/catalog).

## `keyword_score` / `stem_words` — deterministic text scoring (§67)

Where embeddings are optional, keyword coverage is the neutral fallback (the
English `knowledge` chat and the Russian `repair` catalog use it):

```python
from reactifact.recipes import EN_STOPWORDS, keyword_score, stem_words

keyword_score("How to set up authentication", "authentication")          # 1.0
keyword_score("Установка аутентификации", "аутентификацию", use_stems=True)  # 1.0
stem_words("Ремонт комнаты и kitchen")  # {"ремонт", "комнат", "kitchen"}
```

- English stop words are removed from both sides by default (`EN_STOPWORDS`).
- `use_stems=True` applies a small Russian inflectional stemmer, so
  «аутентификацию» matches «аутентификация» without a model.

## Skills — keyword-triggered instruction snippets (§67)

A **skill** is the same shape popularized by Claude's Skills: a markdown file
with a `name`/`description` frontmatter and a body of procedural
instructions. It is not a `Source` — a `Source` is retrieved to answer a
question with facts; a skill is loaded to change *how* an LLM call for the
current turn is made (a rule to follow, a format to use) once its description
matches the situation:

```python
from reactifact.recipes import load_skills, match_skills

# --- once, at startup ---
skills = load_skills("skills/")   # every *.md file, parsed by frontmatter

# --- per turn, only where it applies ---
situation = "reporting an answer backed by a number computed from structured storage"
for skill in match_skills(skills, situation):
    prompt += f"\n\nInstruction ({skill.name}): {skill.body}"
```

A skill file:

```markdown
---
name: cost-reporting
description: How to report a number computed from structured storage. Use when the answer is backed by a deterministic calculation.
---
State the exact computed value explicitly, and say plainly it was computed,
not estimated — name the source and column it came from.
```

- `situation` is a short, **code-written** description of what is currently
  happening, not necessarily the user's raw question — the caller
  characterizes the moment, the same way the skill's own `description`
  characterizes when to use it. This keeps triggering reactive (§8): a skill
  fires because of what state exists (e.g. a `Calculation` artifact), not
  because the code parses the user's phrasing.
- Matching is `keyword_score` (deterministic, no embeddings) over
  `name + description`; only matches at or above `threshold` (default
  `0.34`) are returned, capped at `limit` (default `1`) — a skill should be a
  precise trigger, not a fallback that fires on every turn.
- This is deliberately **not** a new core primitive (§61): a matched skill's
  `body` is just a string you prepend to a `structured_llm`/`llm_reply`
  prompt. The `knowledge` demo's `cost-reporting` skill
  (`examples/knowledge/skills/`) is the canonical instance — see its
  [README](https://github.com/bzdvdn/reactifact/blob/master/examples/knowledge/README.md#skills--instructions-loaded-by-the-situation-not-the-graph).
- **Scope**: this covers the instructions half of Claude's Skills format —
  frontmatter + procedural markdown. It does not cover the other half —
  bundled executable scripts a skill can ship and have the model run. That's
  a deliberate line, not a gap to close: executing a skill's own code is a
  sandboxing and permissions problem, and reactifact's determinism story
  (§67) is about *not* handing the runtime code to execute unreviewed. If you
  need that, wire the script as a `Tool` yourself (§46) — reachable from a
  matched skill's `body` (name it in the instructions) or independent of it.

## `add_plan_execute` — sequential plan → execute → finish (§24, §42, §69)

Plan-and-Execute: a plan is drafted once, its steps run **one at a time** — each
gated on its predecessor's result — and a final answer is synthesized once every
step has one. The recipe owns ordering, gating, idempotent re-entry and
completion detection; domain hooks own the three decisions.

```python
from reactifact import Flow
from reactifact.recipes import PlanExecute, add_plan_execute


class MyPlan(PlanExecute[Goal, PlanStep, StepResult, FinalAnswer]):
    goal_type = Goal
    step_type = PlanStep
    result_type = StepResult
    final_type = FinalAnswer

    async def plan(self, context, goal) -> list[PlanStep]:
        ...  # ordered steps — index/goal are stamped by the recipe

    async def execute_step(self, context, step, history) -> StepResult:
        ...  # history: every prior step's result, in order

    async def finish(self, context, goal, results) -> FinalAnswer:
        ...  # combine every step's result, in order


flow = Flow("plan-execute")
goal = flow.input(Goal)
final = add_plan_execute(flow, MyPlan(), source=goal, name="plan-execute")
flow.output(final)
```

Function-first works the same:

```python
runner = PlanExecute.from_funcs(
    goal_type=Goal,
    step_type=PlanStep,
    result_type=StepResult,
    final_type=FinalAnswer,
    plan=plan,                    # sync or async
    execute_step=execute_step,
    finish=finish,
)
final = add_plan_execute(flow, runner, source=goal, name="plan-execute")
```

- `step_type`/`result_type` need `goal_field`/`index_field` (defaults:
  `"goal"`/`"index"`) with defaults on the fields; the recipe stamps the real
  values on every create.
- Supports several goals concurrently in one `Context` — steps/results are
  scoped by `goal_field`.
- Provenance: the final artifact is linked `supported_by` → every step result.

See `tests/test_recipe_plan_execute.py` for runnable cases.

## `add_router` / `add_approval_gate` — classify, then ask before finalizing (§60, §67)

Two independent builders with typed domain configs:

- `add_router(flow, Router(), source=...)` — classify a request into one of a
  fixed set of routes, idempotently, with a deterministic fallback when the
  classifier is unavailable or returns outside `routes` (§67).
- `add_approval_gate(flow, ApprovalGate(), source=...)` — ask a human to sign
  off on a report before finalizing it (§60). Tracks a thread's whole history of
  approval questions so a rejection does not spawn a duplicate chain. Uses
  `kind=QuestionKind.APPROVE`, shared by destructive-tool approval and `Verify`.

```python
from reactifact import Flow
from reactifact.recipes import ApprovalGate, Router, add_approval_gate, add_router


class MyRouter(Router[Request, Task]):
    request_type = Request
    task_type = Task
    routes = ("budget", "timeline", "quality")

    async def classify(self, context, request) -> str | None:
        ...  # structured LLM decision, or None to fall back

    def fallback_route(self, context, request) -> str:
        ...  # deterministic keyword match, etc.


class MyGate(ApprovalGate[SpecialistReport, FinalReply]):
    report_type = SpecialistReport
    final_type = FinalReply

    def approval_question(self, context, report) -> str: ...
    async def on_approve(self, context, report) -> FinalReply: ...
    async def on_reject(self, context, report, answer) -> FinalReply: ...


flow = Flow("supervisor")
request = flow.input(Request)
task = add_router(flow, MyRouter(), source=request, name="router")
report = flow.node(specialist, inputs={"task": task}, name="specialist")
final = add_approval_gate(flow, MyGate(), source=report, name="gate")
flow.output(final)
```

`Specialist` — actually doing the routed work — stays your own typed Flow node;
there is nothing generic about "what a route does".

See `tests/test_recipe_supervisor.py` for runnable cases.

## `add_reflection_loop` — generate → critique → regenerate (§24, §42, §69)

The Reflection pattern: draft, critique, rewrite until accepted or out of rounds,
then finalize. Unlike `PlanExecute` (immutable indexed steps), the working state
is *one mutable draft artifact per topic*, updated in place each round.

```python
from reactifact import Flow
from reactifact.recipes import ReflectionLoop, add_reflection_loop


class MyLoop(ReflectionLoop[Topic, Draft, Review, Final]):
    topic_type = Topic
    draft_type = Draft
    review_type = Review
    final_type = Final
    accept_at = 0.8
    max_rounds = 2

    async def draft(self, context, topic) -> Draft: ...
    async def critique(self, context, draft) -> tuple[float, str]: ...  # (score, feedback)
    async def rewrite(self, context, draft, feedback) -> Draft: ...
    async def finish(self, context, draft) -> Final: ...


flow = Flow("reflection")
topic = flow.input(Topic)
final = add_reflection_loop(flow, MyLoop(), source=topic, name="flow")
flow.output(final)
```

Function-first is the same shape:

```python
loop = ReflectionLoop.from_funcs(
    topic_type=Topic,
    draft_type=Draft,
    review_type=Review,
    final_type=Final,
    draft=draft,
    critique=critique,            # (score, feedback), sync or async
    rewrite=rewrite,
    finish=finish,
    accept_at=0.85,
)
final = add_reflection_loop(flow, loop, source=topic, name="flow")
```

- `draft_type` needs `topic_field`/`round_field`/`status_field` (defaults:
  `"topic"`/`"round"`/`"status"`); `review_type` needs `topic_field` too. Give
  these fields defaults; the recipe stamps real values on every create/update.
- Round-capping (`max_rounds`) and the accept threshold (`accept_at`) are the
  recipe's — not scattered `if round + 1 > MAX_ROUNDS` checks across nodes.
- Supports several topics concurrently in one `Context`.

See `tests/test_recipe_reflection.py` for runnable cases.

## `changed_fields` / `earliest_stage` / `downstream_fields` — change → rebuild

Long multi-stage flows occasionally have to *go back*: the user edits a fact,
the pipeline rebuilds from the earliest affected stage and clears everything
downstream. The helpers are generic; the workflow is your `field_stages` map and
stage order (the `repair` approval is the canonical usage):

```python
from reactifact.recipes import changed_fields, downstream_fields, earliest_stage

field_stages = {"room": "collect", "style": "design_choice",
                "area": "plan", "budget": "estimate"}
order = ("collect", "design_choice", "plan", "estimate")

changed = changed_fields(old_info, new_info)          # {"style", "budget"}
target = earliest_stage(changed, field_stages=field_stages, order=order)
reset = downstream_fields(target, field_stages=field_stages, order=order)
```

`changed_fields` ignores fields the new state left `None` (the model didn't
know); `earliest_stage` returns `None` when nothing changed; `downstream_fields`
is target-inclusive (everything at that stage or later is reset, upstream kept).

## `EffectLedger` — business-keyed effect ledger helpers

External side effects such as refunds need an idempotency identity owned by
the business object (`order_id`), not by a question id or policy version.
`EffectLedger` is a small SQLite reference implementation with
`POSTGRES_LEDGER_DDL` documenting the PostgreSQL shape:

```python
from reactifact.recipes import EffectLedger

with EffectLedger("effects.db") as ledger:
    intent, created = ledger.reserve_intent(
        "ORD-1042", kind="refund", payload={"currency": "USD"}
    )
    # intent.idempotency_key == "refund:ORD-1042"; written before the call
    attempt = ledger.start_attempt("ORD-1042")
    ledger.finish_attempt(attempt.attempt_id, status="succeeded")
    ledger.settle_intent("ORD-1042", status="succeeded")
```

- One immutable intent per `(order_id, kind)`; attempts live in a separate log
  and never define identity. Duplicate reservations return the existing row.
- Lock the business key before reading/settling (`BEGIN IMMEDIATE` here;
  `pg_advisory_xact_lock` in the DDL) with a short retryable lock timeout.
- `finish_attempt(attempt_id, status="succeeded" | "failed" | "unknown",
  error=..., receipt=...)` records the attempt outcome and retains an optional
  provider receipt. An `unknown` attempt leaves the intent `pending` for an
  explicit retry or `reconcile_pending`; the original `idempotency_key` is
  never rewritten.
- `reconcile_pending(resolver)` settles pending rows deterministically by
  business id; unresolved rows (`"keep"`) stay pending.
- `prune(max_age_days=..., dry_run=True, protected_keys=...)` uses DB time and
  is independent of trace retention: pending/open rows and protected keys are
  refused, each run is capped by `min(absolute_limit, fraction * total)`, and
  the report includes cutoff, DB now and a digest of the would-delete set.
- Compensation is an explicit new state/record, never a retroactive undo.

For a worker fleet install the optional `pg` extra and use
`PostgresEffectLedger(dsn, schema="reactifact")` (same synchronous API;
`schema=None` keeps legacy search_path tables). It creates the tables in the
default `reactifact` schema, takes a transaction-local `lock_timeout` and
`pg_advisory_xact_lock(hashtext('kind:order_id'))` around intent mutations, and
lazily imports psycopg (`pip install "reactifact[pg]"`):

```python
# not-run: illustrative
from reactifact.recipes import PostgresEffectLedger

with PostgresEffectLedger("postgresql://app@db/reactifact") as ledger:
    intent, created = ledger.reserve_intent("ORD-1042")
    attempt = ledger.start_attempt("ORD-1042")
    ledger.finish_attempt(attempt.attempt_id, status="succeeded")
    ledger.settle_intent("ORD-1042", status="succeeded")
```

Migration helpers: `POSTGRES_LEDGER_MIGRATIONS` is an ordered tuple of
`LedgerMigration(version, statements)`;
`apply_postgres_ledger_migrations(cursor, schema="reactifact")` guards/creates
the schema, adopts pre-release tables created from `POSTGRES_LEDGER_DDL`
idempotently, applies missing migrations (including
`0002_attempt_outcomes` for `receipt_json`) and records them in
`effect_ledger_migrations` (the caller commits).
`PostgresEffectLedger.apply_migrations()` runs it on the ledger connection.
`postgres_ledger_ddl(schema="reactifact")` returns the DDL qualified for a
schema (or the original `POSTGRES_LEDGER_DDL` with `schema=None`) for external
migration tools.

See `tests/test_effect_ledger.py` and `tests/test_effect_ledger_postgres.py`
for runnable cases.

## `LedgerOutboxDispatcher` — outbox + business-key ledger

The core outbox is already replay/retry safe inside one `Context`; the ledger is
its **important but optional** production companion for business-critical
effects (refunds, payments). `LedgerOutboxDispatcher` wraps a normal outbox
dispatcher and records each action in an `EffectLedger` or
`PostgresEffectLedger`: reserve the intent by business key, start an attempt,
run the external call, then mark the attempt and intent succeeded. Ledger calls
run via `asyncio.to_thread`, so a synchronous psycopg ledger does not block the
event loop.

```python
# not-run: illustrative
from reactifact import Artifact, Context, PendingAction
from reactifact.recipes import EffectLedger, LedgerOutboxDispatcher


async def execute(context: Context, action: Artifact[PendingAction]) -> None:
    await provider.refund(
        order_id=str(action.data.payload["order_id"]),
        amount=str(action.data.payload["amount"]),
        idempotency_key=action.data.idempotency_key,
    )


with EffectLedger("effects.db") as ledger:
    dispatcher = LedgerOutboxDispatcher(ledger, execute)
    runtime = app.runtime(context, dispatcher=dispatcher)
```

- The business key defaults to `payload["order_id"]` and the ledger kind to
  `action.data.kind`; pass `order_id_of=` / `kind_of=` to map another payload.
  The outbox `idempotency_key` is stored on the ledger intent and passed to the
  external call unchanged. `execute` may be sync or async.
- Returning normally or `DispatchOutcome.delivered(receipt=...)` settles the
  intent `succeeded` and stores the receipt on the attempt. Returning
  `DispatchOutcome.failed(...)` records a `failed` attempt, returns the failed
  outcome to the runtime (which marks `PendingAction` `failed`) and leaves the
  intent `pending` for an explicit `retry_action` or `reconcile_pending`.
- Returning `DispatchOutcome.unknown(...)` records an `unknown` attempt with any
  receipt and leaves the intent `pending`; an unclassified exception is also
  recorded as an `unknown` attempt and re-raised (the runtime marks the
  `PendingAction` `unknown`). Core does not auto-retry `unknown`; the app
  reconciles it and calls `context.resolve_action(...)`. Retry/backoff stays
  app-owned.
- A redelivered action whose ledger intent is already `succeeded` or
  `compensated` skips the external call, letting the runtime mark the outbox
  action `dispatched` (closes the crash-after-effect window). A terminal
  `failed` intent returns a failed `DispatchOutcome` (the runtime raises
  `DispatchFailedError`) instead of re-sending.
- The outbox itself stays optional core: use this recipe only when you need the
  shared business-key identity, separate attempt log, locking and reconciliation
  the ledger provides. `PostgresEffectLedger` plugs in the same way.