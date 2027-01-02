---
name: reactifact-agents
description: Author reactifact agents deeply with typed Flow ports and nodes — inputs and outputs, union cases, any-of and correlated joins, lifecycle ports, filters, debounce, provenance, ids and idempotency, optimistic updates, deletions, HITL, priority/concurrency, and reusable recipes. Use when writing or reviewing the Flow authoring layer of a reactifact app, when wiring several nodes that must run in a particular order or only when a set of artifacts exists, or when a node runs too often, too rarely, or produces duplicates. Not for model calls or prompts (`reactifact-llm`) or retrieval (`reactifact-rag`).
---

# Authoring agents with typed Flow ports

reactifact has one authoring object: **`Flow`**. A graph is an explicit set of
typed ports and nodes:

- `flow.input(Model)` declares an external input port;
- `flow.node(fn, inputs={...}, name=...)` mounts a plain sync/async callable;
- a `node` handle is a `NodeHandle`; its `.created` / `.updated` / `.changed` /
  `.deleted` ports are typed outputs, and `node.case(Model)` selects one variant
  of a union return;
- `flow.any_of(a, b)` wakes on any alternative; `flow.join(a, b, key=...)`
  wakes once when every joined type exists for a key;
- `flow.output(port)` marks terminal ports;
- `flow.compile(...)` / `flow.run(...)` / `flow.arun(...)` run the graph.

```python
from pydantic import BaseModel
from reactifact import SUPPORTED_BY, Artifact, Flow, Linked


class Question(BaseModel):
    text: str


class Evidence(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


def scout(question: Question) -> Evidence:
    return Evidence(text=f"about {question.text}")


def answer(
    question: Question,
    evidence: Artifact[Evidence],
) -> Linked[Artifact[Answer]]:
    return Linked(
        Artifact(Answer(text=question.text.upper()), id=f"answer:{question.text}"),
        links=((SUPPORTED_BY, evidence),),
    )


flow = Flow("qa")
question = flow.input(Question)
evidence = flow.node(scout, inputs={"question": question}, name="scout")
out = flow.node(
    answer,
    inputs={"question": question.readonly(), "evidence": evidence},
    name="answer",
)
flow.output(out)

result = flow.run(Question(text="hello"))
answer_artifact = result.latest(Answer)
assert answer_artifact is not None
assert result.context.related(answer_artifact.id, SUPPORTED_BY)
```

The key point: `scout` wakes on `Question`; `answer` wakes on `Evidence` and
reads the existing `Question` through a read-only port. The ports, not a hidden
dispatcher, own the schedule.

## Node inputs

A node callable declares typed parameters. The flow binder connects each
parameter to a port by its `inputs={param: port}` mapping; the node wakes on the
triggering port(s).

| Parameter annotation | What the node receives |
| --- | --- |
| `Question` | latest matching artifact payload (data model) |
| `Artifact[Question]` | the artifact handle (id/version/data) |
| `Question \| None` | latest payload or `None` if absent |
| `list[Question]` | all matching payloads |
| `list[Artifact[Question]]` | all matching artifact handles |
| `Context` | the active context, when a body truly needs queries or announcements |

Resources can be injected as typed parameters (for example an `LLMProvider` or
a resource registered in `RuntimeResources`), or read through `context.resources`
when the body needs several dependencies.

Prefer typed model parameters for ordinary reads; use `Artifact[T]` when the
node needs the artifact id, version, or a provenance link target.

## Node outputs and changes

Return annotation is the node's contract; the runtime commits it atomically.

| Return value | Effect |
| --- | --- |
| `Answer` (Pydantic model) | create an artifact (stable id when `once=True` / explicit `Artifact`) |
| `Artifact(Answer(...), id="...")` | create with an explicit id; refresh if it exists |
| `tuple[A, B]` / `list[Artifact[T]]` | multiple typed outputs from one run |
| `Linked(..., links=((relation, target),))` | create + explicit provenance edges |
| `Updated(model, id=..., expected_version=...)` | optimistic update of an existing artifact |
| `Deleted(artifact_or_id, reason=...)` | delete + emit a `Deletion` marker |
| `Human[AnswerModel](question, ...)` | HITL request; creates a `PendingQuestion`, answer bridges to `AnswerModel` |
| `Outbox(payload, idempotency_key=...)` | enqueue a `PendingAction` for the configured dispatcher |
| `None` | no change this run |

A node may return an optional/list/union of the above. Use `node.case(Model)` to
expose one branch of a union return as a typed port.

Every node has `provenance` (default `DERIVED_FROM`): created artifacts link to
the triggering/gating inputs. Pass `provenance=None` when a node owns its links
explicitly (for example a `Linked` result), or a relation reference/`True` to
select another relation.

Relations are a typed vocabulary, not arbitrary strings: use core
`RelationName` constants (`SUPPORTED_BY`, `DERIVED_FROM`, `CALCULATED_FROM`, …)
or register an app-specific edge with
`register_relation("refund_of", description=..., include_in_audit=True)` and
pass the returned `RelationSpec` anywhere a relation is accepted (`Linked.links`,
`provenance=`, `connect(relate=...)`, `Effects.link`, `Context.link`,
`Patch.link`). `RelationSpec` serializes as its name string and is read-tolerant
with old persisted strings. Unregistered relation names emit
`unregistered_relation` warnings in `flow.validate()` (errors under
`compile(strict=True)`) and trace decisions for dynamic links; registered
`include_in_audit=True` relations are followed by `build_report()` by default
(opt out with `include_in_audit=False`).

## Ports and lifecycle

A port is both an edge and a wake filter. Lifecycle and combinators are methods
on `Port`:

```python
# not-run: illustrative
ready = evidence.updated.where(lambda item: item.text.startswith("ok"))
stable = ready.debounce()
readonly = question.readonly()       # read, but do not wake on this port
any_report = flow.any_of(k8s_report, gitlab_report)
k8s, gitlab = flow.join(k8s_report, gitlab_report, key=lambda r: r.query_id)
```

- `.created` (default), `.updated`, `.changed` (created + updated), `.deleted`
  (typed `DeletionEvent[T]`).
- `.where(predicate)` filters on artifact data.
- `.debounce()` collapses several matching events in one generation into one
  wake for that node.
- `.readonly()` binds an input without making it a wake reason.
- `.subclasses()` also matches subclasses of the port's artifact model.
- `flow.any_of(*ports)` wakes on any alternative.
- `flow.join(*ports, key=...)` is a correlated all-of barrier: the node wakes
  once a matching artifact of every type exists for the key. Bind the returned
  ports as node inputs. Each artifact type may appear once; two same-type
  artifacts with distinct ids sharing a key raise `AmbiguousJoinError` by
  default (`on_duplicate=LatestBy("version"|"created_at"|callable)` or a
  selector is an explicit opt-in; it never auto-creates `PendingQuestion`).
  The error carries `JoinCandidate`s, node/event, `run_id`/`generation` and
  `context_sha256` (`to_dict()`); because it aborts before commit/consume, the
  same `Context`/session can be retried with a selector. Before retrying, call
  `verify_replay_state(error, context)` — a `context_sha256` mismatch raises
  `ReplayStateMismatch` with candidate drift (missing/changed/added).
  `allow_drift=True` requires a `reason`/`actor` and marks `fresh_after_drift`;
  call `record_replay_provenance(context, drift)` before retrying so
  `AuditReport.replays` distinguishes a true replay from a drift-accepted fresh
  run. With `isolate_errors=True` the batch is consumed and recovery is a fresh
  run.

For a union result, `routed = flow.node(route, ...)` then
`routed.case(Billing)` / `routed.case(Support)` gives one typed port per variant;
each case can feed a different downstream node.

## Ordering, priority and concurrency

`flow.node` accepts `priority`, `concurrency_limit`, `capabilities`, `retry`
(`RetryPolicy`) and `timeout`. Lower priority values run earlier within one
generation; `concurrency_limit` throttles that node independently from the
runtime default; retries receive a fresh effect slot and only the successful
attempt commits.

```python
# not-run: illustrative
from reactifact import Flow
from reactifact.policy import RetryPolicy

flow = Flow("pipeline")
request = flow.input(Request)
slow = flow.node(
    enrich,
    inputs={"request": request},
    name="enrich",
    retry=RetryPolicy(max_attempts=2),
    timeout=30,
    concurrency_limit=4,
    priority=10,
)
```

If two nodes wake on the same event and one must finish before the other, wire
them with a port instead of relying on order (`first.created` as the second's
input). Add `flow.output(...)` for each terminal artifact type.

## Ids, idempotency and stable keys

Artifacts are versioned and immutable; updates create new versions. Prefer
explicit stable ids derived from the domain key, and make the node body
idempotent when it can run again after a retry or resume:

```python
# not-run: illustrative
async def summarize(context, question: Artifact[Question]) -> Artifact[Summary] | None:
    artifact_id = f"summary:{question.id}"
    if context.get(artifact_id) is not None:
        return None
    return Artifact(Summary(text=question.data.text[:200]), id=artifact_id)
```

Use `ArtifactKey(...)` for shared id schemes (for example
`answer:<query_id>`), `Updated(..., expected_version=...)` for optimistic
concurrency, and `Deleted(...)` for explicit removal. A `Context` query by id
(`context.get(id)`) is the normal idempotency guard for count/aggregate nodes.

External side effects (refunds, payments) need a business-keyed ledger, not a
question/policy-derived key: `reactifact.recipes.EffectLedger` keeps one
immutable intent per `(order_id, kind)` (default `refund:{order_id}`), attempts
in a separate log, retryable lock timeouts, deterministic `reconcile_pending`,
and DB-time `prune` with protected-key/open-row refusals and a dry-run digest;
`POSTGRES_LEDGER_DDL` documents the PostgreSQL shape and
`PostgresEffectLedger` (psycopg, `pg` extra) exposes the same API with schema
default `reactifact`, advisory-key locks and migration helpers. Look rows up by
`order_id`, not key string, and record the intent before the external call.
For outbox-driven effects, `LedgerOutboxDispatcher(ledger, execute)` is the
optional production companion to core `Outbox`: it records the intent/attempt,
settles on success, leaves failed attempts pending for retry/`reconcile_pending`,
records uncertain outcomes and receipts and skips redelivered actions whose
ledger intent already succeeded. Core dispatchers classify outcomes with
`DispatchOutcome.delivered(...)`, `.failed(...)` or `.unknown(...)`; an
unclassified exception becomes `unknown` and requires explicit
`context.resolve_action(...)`.

## HITL: asking a human

Return `Human[AnswerType](...)` from a node to create a `PendingQuestion` with a
schema derived from `AnswerType`. When the question is answered (`ctx.resume`
or the chat/API transport), the runtime writes an `AnswerType` artifact linked
to the question; downstream nodes bound to the answer port continue.

```python
# not-run: illustrative
from pydantic import BaseModel
from reactifact import Flow, Human


class Approval(BaseModel):
    approved: bool


flow = Flow("approval")
report = flow.input(Report)
ask = flow.node(
    lambda report: Human[Approval]("Approve deployment?", kind="approval"),
    inputs={"report": report},
    name="ask",
)
decision = ask.case(Approval)
```

Approval recipe builders (`add_approval_gate`, `add_approval_interpreter`,
`add_approval_clarifier`) package the common approval vocabulary, policy hash
and follow-up loop; `reactifact.recipes.ApprovalState` is the shared
`approved`/`rejected`/`stale`/`expired`/`legacy`/`unverifiable` lifecycle enum.
`PendingAction`/`PendingQuestion` are terminal types automatically when HITL is
present.

For artifact-level checks, attach typed `Expectation`s to a node with
`expectations=[Expectation(id=..., artifact_type=Model, field="path",
op=ExpectationOp.GT, value=0)]`; `artifact_type` accepts a model class (preferred)
or a string, and manifests/receipts store the display name plus canonical
`artifact_type_id` (`type_id_of(model)`; legacy name-only strings keep 0.46
matching/digests). `ExpectationOp`/`ExpectationAction` are enums.
`on_expectation_violation=ExpectationAction.BLOCK` raises
`ExpectationViolation` before commit; `FLAG` records a typed
`ExpectationResult` artifact and trace decision; `QUARANTINE` commits with a
typed `QuarantineMarker` and consumers opt in with
`quarantine_policy="skip"|"propagate"` (default `"ignore"`; no retroactive
undo; `record_quarantine_compensation` records explicit compensation).
`quarantine_queue(context, include_propagated=True)` lists markers awaiting an
explicit disposition; `record_quarantine_disposition(...)` records
`acknowledged`/`compensated`/`released`/`expired` (`QuarantineDispositionKind` /
`QuarantineQueueStatus` are `StrEnum`s). `QuarantineMarker.owner` propagates
`Expectation.owner` through propagated/aggregate markers, and
`quarantine_queue_entries(...)` returns typed rows with owner/status/age.
Review operators use the `/hitl` **Quarantine queue** tab
(`/hitl?tab=quarantine`, `GET /api/quarantine`, `POST /api/quarantine/disposition`)
or `reactifact quarantine <traces.db>` (`--fail-on-open` CI gate,
`--disposition` action). Quarantine has no automatic TTL:
`prune_quarantine(context, policy=QuarantineRetentionPolicy(...), now=...,
dry_run=True)` is a deterministic admin helper that refuses
unresolved/protected/missing payloads by default, erases aged payloads via
`Context.erase` + `Tombstone` while keeping markers, and expires old unclaimed
payloads only with `unresolved="expire"`.

`AggregateExpectation`/`AggregateOp` reduce across artifacts of one type
pre-commit; `ExpectationRegistry` pins versioned `(id, version)` definitions;
`ExpectationGuardrail` composes expectations with `GuardrailPolicy`.
`flow.expectation_manifest()` is content-addressed and `AuditReport` exposes
`expectation_manifests` / `expectation_results`. A consumer of a `FLAG` type
should read `ExpectationResult` or be covered by an explicit append-only
`flow.waive_expectation(expectation_id, consumer, reason=..., actor=...,
expires_at=... | indefinite=True)`; `flow.validate()` emits `unwaived` /
`waiver_expired`, and `severity`/`warn_until`/`owner` control the consumer gate.
After `warn_until`, `expectation_stage_promoted` is emitted (warning notice, gate
stays `error`); `flow.acknowledge_stage_promotion(...)` records a scoped
`ExpectationStageAck` that never lowers the gate. `flow.describe()` lists
waivers, stage statuses and acks. `ExpectationWaiverPolicy` (passed as
`Flow(..., waiver_policy=...)`) tracks consecutive self-renewal streaks:
`max_self_renewals` emits `waiver_self_renewal_repeated`, and
`require_distinct_after=N` raises `WaiverPolicyViolation`
(`waiver_distinct_approver_required`) for the next same-actor renewal past N
self-renewals; a different actor resets the streak. `/contracts` renders an
Expectations dashboard (manifest hash, policy, stages, owners, waivers/streaks,
acks, and an ack summary where `active = indefinite + active_expiring`) and
`/api/contracts` exposes the same JSON; validation JSON carries the same
`stage_ack_summary`. Contracts payloads are schema v2 with a required
`review_view`; opt-in `as_of`/`review_within` gives read-only historical views
and `expiring_soon`, while legacy payloads read as `unknown`/legacy.

## Recipes

Use a recipe builder instead of re-implementing a known shape; each mounts on a
Flow and returns typed port(s)/handle(s):

| Need | Builder |
| --- | --- |
| one structured LLM call | `llm_step(flow, source=..., output=..., system=...)` |
| LLM tool loop / HITL agent | `create_tool_agent(flow, source=..., output=..., tools=..., finish=...)` |
| route by classification | `add_router(flow, Router(), source=...)` |
| approval before finalizing | `add_approval_gate(flow, ApprovalGate(), source=...)` |
| interpret/clarify approval text | `add_approval_interpreter`, `add_approval_clarifier` |
| plan → execute → finish | `add_plan_execute(flow, runner, source=...)` |
| draft → critique → rewrite | `add_reflection_loop(flow, loop, source=...)` |
| status lifecycle | `add_status_transition(flow, source=..., next_status=...)` |
| cleanup scratch artifacts | `add_cleanup_plan`, `add_scoped_cleanup`, `add_keyed_cleanup`, `add_ephemeral_cleanup`, `add_prefixed_cleanup` |
| per-request identity | `add_seed_request`, `add_seed_identity` |
| conversation context | `add_turn_context(flow, source=..., user_type=...)` |
| source search + document resolution | `add_search_sources`, `add_materialize_doc` |
| bounded conversation memory | `add_window_summarizer`, `add_window_pruner`, `add_rolling_digest_summarizer` |
| fan-out map/reduce | `map_reduce(...)` |
| peer handoff loop | `swarm(...)` |
| opt-in native tool loop | `reactifact.tools.ToolLoop(...).run(...)` (see `reactifact-llm`; `run_tool_loop` deprecated) |

Builders accept explicit `source` port(s), validate their domain configuration
at mount time, and preserve stable ids/provenance. See `docs/en/recipes.md` and
the tests under `tests/test_recipe_*.py` for runnable examples.

## Debugging without running

Inspect the declared graph first:

```python
from pydantic import BaseModel
from reactifact import Flow


class Note(BaseModel):
    text: str


class Summary(BaseModel):
    text: str


def summarize(note: Note) -> Summary:
    return Summary(text=note.text[:20])


flow = Flow("notes")
note = flow.input(Note)
out = flow.node(summarize, inputs={"note": note}, name="summarize")
flow.output(out)

print(flow.wiring().to_text())
print(flow.mermaid())
print(flow.describe().to_dict())
```

`flow.wiring()` reports ports/reads/produces/issues; `flow.validate()` checks
reachability and cycles; `flow.artifacts()` lists the artifact inventory;
`flow.mermaid()` renders the graph. Contracts and traces use the same declared
nodes, so docs cannot drift from code.

## Top mistakes (and the structural fix)

| Wrong | Right |
| --- | --- |
| mutating `artifact.data` or storing state in a dict | return a model/`Artifact`/`Updated` |
| calling one node directly from another | connect ports in `flow.node(inputs={...})` |
| using a shared mutable global to pass data | declare a typed artifact/port |
| a node waking on every artifact type by accident | bind explicit ports and use `.where`/`.join` |
| creating duplicates on retries | stable ids + `context.get(id)` guard or `ArtifactKey` |
| free-text answer with no provenance | return `Linked(..., links=((SUPPORTED_BY, evidence),))` |
| ignoring missing inputs | model required typed params; optionality is `T \| None` |

## Where to look

- `references/consume.md` — port/selection forms and lifecycle behavior.
- `references/effects.md` — returned changes, provenance, low-level Effects.
- `references/ids-and-keys.md` — stable ids, ArtifactKey, idempotency.
- `docs/en/recipes.md` — recipe-by-recipe examples.
- `examples/` — runnable typed Flow apps (`devops`, `starter_app`, `chat`,
  `repair`, `knowledge`, `fintech_audit`).
