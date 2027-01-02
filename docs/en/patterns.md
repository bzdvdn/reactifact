# Patterns

Reusable patterns observed across examples. All use typed `Flow` ports/nodes
and recipe builders; internal runtime classes are never needed in app code.

## TL;DR

| Do | Don't | Why |
| --- | --- | --- |
| Return a model/`Artifact`/`Linked`/`Updated`/`Deleted` | Mutate `artifact.data` or build `Patch` by hand in ordinary code | The runtime compiles one atomic patch per node |
| Filter by port `.where(...)` / `node.case(Model)` / `flow.join` | Rely on scheduling order to skip work that isn't ready | Eligibility is declared data, not luck |
| Use stable ids (`answer:{qid}`) + `context.get(id)` guard | Derive ids from counters/timestamps | Idempotent retries must not duplicate state |
| Return `None`/honest fallback on failed LLM parse | Substitute a confident-sounding canned answer | Deterministic logic stays deterministic; failure stays visible |
| Keep `next_status`/scoring pure `(state) -> ...` | Mix side effects into pure transitions | Pure functions are unit-testable without runtime |
| Use `Outbox(...)` for external side effects | Send email/webhook inside a node body | Intent is committed state; replay/retry/merge never double-send |
| Use `context: Context`/`Effects` only as escape hatches | Make every node take full context | Typed ports keep contracts visible and testable |

## Nodes, ports and applications

`Flow` is the unit of composition; `Application` owns resources/budget/tracing.

```python
from pydantic import BaseModel
from reactifact import Flow, RunConfig
from reactifact.policy import RetryPolicy


class Question(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


async def answer(question: Question) -> Answer:
    return Answer(text=question.text.upper())


flow = Flow("qa")
question = flow.input(Question)
out = flow.node(
    answer,
    inputs={"question": question},
    name="answer",
    retry=RetryPolicy(max_attempts=2),
    timeout=30,
)
flow.output(out)
app = flow.compile(config=RunConfig(traces=True))
result = app.run(Question(text="hello"))
```

- A Flow node is a typed callable; its return annotation is its output contract.
- For a plain linear chain use `flow.chain(source, f1, f2, ...)`; each step's
  compatible unbound input is wired to the previous output (pre-mount a
  `flow.node(..., inputs={...})` handle for extra inputs/options).
- For several independent consumers of one source use
  `flow.fanout(source, f1, f2, ...)`; it binds each branch and returns handles
  in order, ready to feed `flow.join(...)`/`flow.any_of(...)`.
- A port decides *when* the node wakes (`.created`/`.updated`/`.changed`/
  `.deleted`, `.where`, `.debounce`, `.readonly`, `.subclasses`).
- A node parameter decides *what* it reads (`T`, `Artifact[T]`, `list[T]`,
  `T | None`, `Context`, injected resources).
- `Application`/`RunConfig` own resources, budget, tracing and transports.

## Pre-registered artifact expectations

Attach typed `Expectation`s to a node; they are evaluated after the node
returns and before the runtime commits its patch. `ExpectationOp` and
`ExpectationAction` are enums, not string flags. In Python code
`artifact_type=` accepts a Pydantic model class (preferred) or a string;
`ExpectationManifest`/receipts store the display name plus a canonical
`artifact_type_id` (`reactifact.types.type_id_of(model)` — a registered stable
`type_id` or qualified name) and match against `Artifact.data_type`. Legacy
name-only string expectations keep the 0.46 matching/digest behavior, while
`register(Model, type_id=..., aliases=[...])` keeps receipts stable across model
renames/moves:

```python
# not-run: illustrative — Question/Answer are the models above
from reactifact import Expectation, ExpectationAction, ExpectationOp

out = flow.node(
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
            description="the answer must not be blank",
        )
    ],
    on_expectation_violation=ExpectationAction.BLOCK,
)
```

`BLOCK` raises `ExpectationViolation` before commit; `FLAG` records a typed
`ExpectationResult` artifact (linked by `artifact_id`) plus an
`expectation_failed` trace decision and lets the run continue for post-hoc
analysis. `QUARANTINE` commits the produced artifact with a typed
`QuarantineMarker` (never retroactive undo); `ExpectationGuardrail` composes
an expectation with `GuardrailPolicy`.

`flow.expectation_manifest()` returns the content-addressed
`ExpectationManifest`; the runtime seeds it in the Context before the first
turn, and `AuditReport` exposes `expectation_manifests` /
`expectation_results` so the receipt can be checked against the commitment
made before execution.

### Aggregate expectations and consumer safety

`AggregateExpectation` spans multiple artifacts of one type (for example all
`MessageGrade`s before a verdict), and `ExpectationRegistry` pins named
definitions by `(id, version)`:

```python
# not-run: illustrative — Grade/Answer are your models
from reactifact import AggregateExpectation, AggregateOp, ExpectationOp

flow.node(
    verdict,
    inputs={"question": question},
    name="verdict",
    aggregate_expectations=[
        AggregateExpectation(
            id="all-grades-present",
            artifact_type="MessageGrade",
            aggregate=AggregateOp.COUNT,
            op=ExpectationOp.GE,
            value=2,
        )
    ],
)
```

A consumer of a type produced by a `FLAG` expectation should read
`ExpectationResult` (acknowledge the deviation) or be covered by an explicit
`ExpectationWaiver` added with `flow.waive_expectation(expectation_id,
consumer, reason=..., actor=..., expires_at=... | indefinite=True)`. Waivers
are append-only records visible in `flow.describe()`, validation reports and
trace decisions (`expectation_waived` / `expectation_waiver_expired`); an
expired waiver re-enables the diagnostic as `waiver_expired`. Per-expectation
`severity="warning"|"error"`, optional `warn_until` and `owner` control when
the consumer gate becomes an error. Once `warn_until` passes,
`flow.validate()` emits `expectation_stage_promoted` as a warning-level notice
even when there are no violations (the effective gate stays `error`). An
explicit `flow.acknowledge_stage_promotion(...)` appends a scoped
`ExpectationStageAck` (bound to the expectation config digest and `warn_until`,
with reason/actor and `expires_at` or explicit `indefinite=True`) that
suppresses only that notice; config changes or expiry make it resurface, and
an ack never lowers the gate. `flow.describe()` shows expectation stages and
acknowledgments.

Repeated waiver self-renewals are governed by `ExpectationWaiverPolicy` on the
flow (`Flow(..., waiver_policy=...)`). Consecutive renewals by the same actor
increment a per-`(expectation_id, consumer)` streak; reaching
`max_self_renewals` emits `waiver_self_renewal_repeated` (warning by default). A
different actor resets the streak. Setting `require_distinct_after=N` makes the
next same-actor renewal past N consecutive self-renewals raise
`WaiverPolicyViolation` with `reason_code="waiver_distinct_approver_required"`;
validation also reports that code as an error for such a chain. Thresholds,
streaks and policy violations are visible in `flow.describe()`, `/contracts`
Expectations dashboard and validation/receipt JSON.

```python
# not-run: illustrative
flow.waive_expectation(
    "positive-amount",
    "receive",
    reason="legacy reply path is audited downstream",
    actor="team:payments",
    indefinite=True,
)
```

### Quarantine and taint

With `on_expectation_violation=ExpectationAction.QUARANTINE`, the produced
artifact is committed with a `QuarantineMarker`. Consumers opt in with
`quarantine_policy="skip"` (do not run on marked inputs) or `"propagate"`
(mark outputs derived from a marked input); the default `"ignore"` preserves
observation-only behavior. `quarantine_markers(context, artifact_id)` and
`is_quarantined` inspect markers; `record_quarantine_compensation` records an
explicit compensating action as a new artifact rather than pretending to undo
the original commit.

`quarantine_queue(context, include_propagated=True)` returns markers still
awaiting an explicit disposition; `record_quarantine_disposition(context,
marker_id, disposition="acknowledged"|"compensated"|"released"|"expired",
actor=..., reason=...)` appends that resolution (legacy compensation records
also count as resolved). `QuarantineDispositionKind` and `QuarantineQueueStatus`
are `StrEnum`s; `QuarantineMarker.owner` propagates `Expectation.owner` through
propagated and aggregate markers, and `quarantine_queue_entries(...)` returns
typed review rows with `owner`, `status`, `age_ms` and disposition details.
Quarantine has no automatic TTL: payloads stay as ordinary `Context` state
until app cleanup or explicit retention:

```python
# not-run: illustrative
from reactifact import QuarantineRetentionPolicy, prune_quarantine

policy = QuarantineRetentionPolicy(
    max_age_days=30,
    unresolved="refuse",   # default: unclaimed payloads are refused, not erased
    keep_markers=True,     # keep audit markers after payload erasure
)
report = prune_quarantine(context, policy=policy, now=now, dry_run=True)
applied = prune_quarantine(context, policy=policy, now=now, dry_run=False)
```

`prune_quarantine` is deterministic/admin-only (explicit `now` and digest;
never auto-runs in the reactive loop). It erases payloads via
`Context.erase(..., reason="quarantine-retention")`, leaving content-free
`Tombstone` artifacts while keeping markers/dispositions by default. Default
`unresolved="refuse"` records refusals (also for `protected_ids`,
`missing_payload`, and `blocked_by_unresolved` groups); `unresolved="expire"`
lets old unclaimed payloads expire and records an `expired` disposition. The
caller persists the Context; forks/external copies remain the caller's
responsibility.

Operator surface: trace stores project marker/disposition writes into a
quarantine review queue. The existing `/hitl` HITL inbox has a **Quarantine
queue** tab (`/hitl?tab=quarantine`, alias `/quarantine`) with owner, status,
age and session filters plus an explicit disposition form backed by
`GET /api/quarantine` and `POST /api/quarantine/disposition`.
`reactifact quarantine <traces.db>` exposes the same queue as a table/JSON,
supports `--disposition --marker ... --actor ... --reason ...` and a
`--fail-on-open` CI gate. Dashboard/CLI dispositions update the trace-store
review projection; `record_quarantine_disposition(...)` remains the canonical
in-process Context helper.

## HITL: humans as first-class participants

A human pause is an artifact (`PendingQuestion`). Return `Human[AnswerModel]`
from a node for a typed answer via `ctx.resume(question_id, value)`; for
free-text chat turns, use `PendingQuestion` + `add_approval_interpreter`.

```python
from pydantic import BaseModel
from reactifact import Flow, Human


class Report(BaseModel):
    text: str


class Approval(BaseModel):
    approved: bool
    note: str = ""


def ask(report: Report) -> Human[Approval]:
    return Human("Approve the deployment?", kind="approve")


flow = Flow("approval")
report = flow.input(Report)
question = flow.node(ask, inputs={"report": report}, name="ask")
decision = question.case(Approval)
flow.output(decision)
```

- `Human[Approval]` creates a typed schema; after resume the runtime bridges the
  answer into an `Approval` artifact.
- `context.pending_questions()` shows waiting UI state.
- Pass an explicit `id=` to `Human(...)` for re-derivable questions so the
  `context.get(id) is not None` guard prevents duplicate questions.
- `add_approval_gate` / `add_approval_interpreter` / `add_approval_clarifier`
  package the common approval loop.

## Outbox: external side effects

Never perform external I/O directly inside a node. Return `Outbox(payload,
idempotency_key=...)`; the runtime commits a `PendingAction` and a configured
dispatcher sends it once after commit.

```python
from pydantic import BaseModel
from reactifact import (
    Artifact,
    Context,
    DispatchOutcome,
    Flow,
    Outbox,
    PendingAction,
)


class Order(BaseModel):
    order_id: str
    email: str


class Receipt(BaseModel):
    order_id: str


class Notify(BaseModel):
    order_id: str
    email: str


def notify(order: Artifact[Order]) -> tuple[Artifact[Receipt], Outbox[Notify]]:
    oid = order.data.order_id
    return (
        Artifact(Receipt(order_id=oid), id=f"receipt:{oid}"),
        Outbox(
            Notify(order_id=oid, email=order.data.email),
            idempotency_key=f"notify:{oid}:email",
        ),
    )


async def dispatch(
    context: Context, action: Artifact[PendingAction]
) -> DispatchOutcome | None:
    if action.data.kind == "notify":
        try:
            receipt = await send_email(
                action.data.payload, key=action.data.idempotency_key
            )
        except ProviderRejected as exc:  # proven: not applied
            return DispatchOutcome.failed(str(exc))
        except TimeoutError as exc:  # unknown: may have been applied
            return DispatchOutcome.unknown(str(exc))
        return DispatchOutcome.delivered(receipt=receipt)
    return None


flow = Flow("notify")
order = flow.input(Order)
flow.node(notify, inputs={"order": order}, name="notify")
ctx = Context()
runtime = flow.compile(validate=False).runtime(
    ctx, dispatcher=dispatch
)
```

Replay reads recorded actions without re-sending; retries/merges dedupe by
`idempotency_key`. Dispatchers return `None`/`DispatchOutcome.delivered(...)`,
`DispatchOutcome.failed(...)` for a proven non-effect, or
`DispatchOutcome.unknown(...)` when the external outcome is uncertain; an
unclassified exception is treated as `unknown`. `unknown` actions are not
drained or retried automatically and require `context.resolve_action(...)`,
while a proven `failed` action can be re-armed with `context.retry_action(id)`.
Both retain the original key and any `receipt`. Merge is pure state — call
`flush_pending_actions()` after merge if needed.

For business-critical external effects, wrap the dispatcher with
`reactifact.recipes.LedgerOutboxDispatcher(ledger, dispatch)` — an important but
optional companion that records the business-key intent, attempts (including
`unknown`) and receipts in `EffectLedger`/`PostgresEffectLedger` and skips
redelivered actions whose ledger intent already succeeded. Core outbox does not
require it; see [Recipes](recipes.md).

## Tool agents: LLM + tools

Use `create_tool_agent` for a reactive tool loop with a typed output port:

```python
# not-run: illustrative
from reactifact import Flow, tool
from reactifact.recipes import create_tool_agent
from reactifact.tools.use import ToolAnswer


@tool
async def lookup(query: str) -> str:
    """Search the knowledge base."""
    return search_index(query)


async def build_answer(answer: ToolAnswer) -> Answer:
    return Answer(text=answer.text)


flow = Flow("research")
question = flow.input(Question)
answer = create_tool_agent(
    flow,
    name="researcher",
    source=question,
    output=Answer,
    system="Use lookup before answering.",
    tools=[lookup],
    finish=build_answer,
    max_steps=6,
)
flow.output(answer)
```

- Blocking mode (`hitl=False`) excludes destructive tools; HITL mode
  (`hitl=True`) lets the model ask clarifying questions and request approval for
  `destructive=True` tools (`PendingQuestion(kind="approve")`).
- `finish` is a typed Flow node named `{name}:finish`; `finish=None` returns the
  loop's `ToolAnswer` port directly.
- For a plain loop inside a node use `ToolLoop` from `reactifact.tools`
  (parallel calls, mandatory tool nudges, observations, budget).

## Structured output

```python
# not-run: illustrative
from pydantic import BaseModel
from reactifact import Flow
from reactifact.recipes import llm_step


class Sentiment(BaseModel):
    label: str


flow = Flow("classify")
question = flow.input(Question)
sentiment = llm_step(
    flow,
    source=question,
    output=Sentiment,
    system="Classify sentiment as positive or negative.",
    prompt=lambda q: q.text,
    name="classify",
)
```

`llm_step`/`structured_llm` parse JSON tolerantly, retry on parse/validation
failure, and return `None` on no provider/failed parse. Add `validate=` domain
checks or a deterministic fallback in a custom node.

## Plan-and-execute

```python
# not-run: illustrative
from reactifact import Flow
from reactifact.recipes import PlanExecute, add_plan_execute

flow = Flow("plan-execute")
goal = flow.input(Goal)
final = add_plan_execute(flow, MyPlan(), source=goal)
flow.output(final)
```

Domain hooks: `plan`, `execute_step`, `finish`; the recipe owns ordering,
idempotent re-entry, and completion detection. Steps/results are scoped by
`goal_field` and final links `supported_by` to every result.

## Correlating across artifact types

`flow.join` is a typed all-of barrier for one key:

```python
# not-run: illustrative
report, approval = flow.join(
    report_port,
    approval_port.where(lambda a: a.approved),
    key=lambda item: item.thread_id,
)
```

The node wakes once an artifact of every joined type exists for the key and can
receive the joined values as typed parameters. `flow.any_of(a, b)` is the
OR-alternative wake; `node.case(Model)` is the exclusive union branch.

## Reacting to deletions

Return `Deleted(target, reason=...)` from a node. Bind a `.deleted` port to a
node taking `DeletionEvent[T]`; the payload only carries identity/version/reason.

```python
# not-run: illustrative
from reactifact import DeletionEvent


def on_deleted(event: DeletionEvent[Scratch]) -> AuditNote:
    return AuditNote(artifact_id=event.artifact_id, reason=event.reason)
```

Cleanup builders (`add_scoped_cleanup`, `add_keyed_cleanup`,
`add_cleanup_plan`, `add_ephemeral_cleanup`) package deleting scratch artifacts
when a terminal artifact appears.

## Reading without waking up

Use `port.readonly()` for an input that should resolve when another port wakes
the node but not cause an extra run. Use `.debounce()` when a fan-out creates
many artifacts of one type in a generation and the node should run once; read
all of them via `list[Artifact[T]]` or `context.list_artifacts(T)`.

```python
# not-run: illustrative
answer = flow.node(
    compose,
    inputs={
        "question": question.readonly(),
        "evidence": evidence.changed.debounce(),
    },
    name="answer",
)
```

## Filtering inputs with conditions

Put filters on the port (wake + read) or on a typed parameter's selection:

```python
# not-run: illustrative
ready = report.updated.where(lambda r: r.status == "ready" and r.reviewer)
```

A node that reads several artifacts of one type may take
`list[Artifact[T]]` and filter in Python when the condition is dynamic; for
static conditions prefer `.where` so contracts and traces show why it didn't run.

## Keyed resources and typed DI

Register services on `RuntimeResources` and annotate node/tool parameters by
type. Use `Injected[T]` for pydantic/dataclass collaborators or `NewType` keys;
use a `ResourceKey` in `Annotated[T, KEY]` for duplicate instances, lists,
callables or scalars.

```python
# not-run: illustrative
from typing import Annotated
from reactifact import ResourceKey, RuntimeResources


PRIMARY = ResourceKey[Store]("primary")
resources = RuntimeResources()
resources.register(Store, Store("primary.db"))


async def read_item(item_id: str, store: Annotated[Store, PRIMARY]) -> Item:
    return await store.get(item_id)
```

Missing required services raise `MissingResourceError`; `T | None` is an explicit
optional dependency.

## Fallbacks and honest degradation

Return `None` when a node has nothing honest to emit; keep deterministic
fallbacks in Python. `apply_fallback`/budget controls are runtime-level; for LLM
failures use structured parse + `fallback=` callbacks or a deterministic node.

## Cost/rollback model ("change → rebuild")

Helpers `changed_fields`, `earliest_stage`, `downstream_fields` compute which
downstream stages must reset when an upstream artifact changes. Use them in a
node that returns `Updated`/`Deleted` for affected artifacts; keep status
transitions pure via `add_status_transition`.

## Budget and fairness

`RunConfig(budget=Budget(max_runs=..., max_seconds=..., max_tool_calls=...,
max_tokens=..., max_cost=...))` bounds a flow; cost needs a `pricer`. The runtime
stops the next node once crossed. `Runtime(isolate_errors=True,
on_agent_error=...)` is an explicit product decision, not the default.

## Chat memory with sessions

Use `ChatMemory` on the chat facade (`keep`, `summarize`, `compact_commits`).
Typed low-level builders: `add_window_summarizer`, `add_window_pruner`,
`add_rolling_digest_summarizer`; conversation context: `add_turn_context` +
`TurnContext`.

## Status machines for long lifecycles

`add_status_transition(flow, source=..., next_status=state -> str | None,
terminal=...)` owns the deterministic lifecycle. `StatusState` exposes
`status`, `all(T)`, `any(T)`, `latest(T)` scoped to the owner key; `on_transition`
announces progress. Keep verification in another node reacting to status changes.

## Determinism as a habit

- Calculations in Python; the LLM only judges/phrases.
- Stable ids and content-derived keys; no timestamps/random ids in hashes.
- Sort collections defensively when order affects output.
- Test with `FakeLLM`/`ReplayLLM` and `ScenarioLab`; assert artifacts, paths and
  provenance, not just return strings.
