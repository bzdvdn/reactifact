# Patterns

Reusable patterns observed across the examples. They are not abstract —
each is concretely instantiated in `examples/`.

## TL;DR

| Do | Don't | Why |
| --- | --- | --- |
| Write `effects.create/update/delete/link/upsert(...)`, return `None` | Assemble a `Patch` by hand in an ordinary step | The runtime compiles one atomic patch per step — building it yourself is the escape hatch, not the default |
| Guard eligibility with an early `return None` | Rely on scheduling order to skip work that isn't ready | Eligibility is a state decision, not a lucky accident (§69) |
| Use stable ids (`answer:{qid}`) or `effects.create_once(...)` | Re-derive an id from a counter or timestamp | Idempotent re-runs — the same event twice must not duplicate state |
| Return `None` on missing model / failed parse, then show an honest fallback | Substitute a canned "confident-sounding" answer when the LLM call fails | Deterministic work stays deterministic; generative failure must be visible, not papered over |
| Keep `next_status`/scoring functions pure `(state) -> ...` | Mix LLM calls or side effects into a `StatusMachine.next_status` | Pure functions are unit-testable without a runtime |
| Use `Runtime(isolate_errors=True, on_agent_error=...)` only when you've decided partial progress is acceptable | Reach for `isolate_errors` as a default to silence exceptions | Default is fail-loud (§69) — isolating errors is an explicit product decision, not a safety net |
| Record an outbound side effect with `Act(...)`, do the I/O in `Runtime(dispatcher=...)` | Send an email / call a webhook directly inside `run()` | The intent is committed state — replay, retries and merges cannot re-send it (§42) |

Each row links to the fuller pattern below.

## Groups and applications

`Group` is the everyday authoring unit and the runtime scheduling unit: a
named set of steps behind one `consumes` contract and a retry/timeout/fallback/
priority policy.

```python
from reactifact import Application, RetryPolicy, RunConfig
from reactifact._step import Step
from reactifact._group import Group
from reactifact._pipeline import Pipeline

class Answerer(Step):
    async def run(self, question: Question) -> Answer:
        return Answer(text=question.text.upper())

QA = Pipeline(name="qa", seed_type=Question, answer_type=Answer)
QA.on(
    Question,
    Group(steps=[Answerer()]),
    name="answer",
    retry=RetryPolicy(max_attempts=2),
    timeout=30,
)

app = QA.to_application(config=RunConfig(resources=resources))
result = app.run(Question(text="hello"))
```

- `Group(steps=[...])` owns the steps and policy; it **is** the scheduling
  unit. `Pipeline.mount` accepts it directly.
- `Pipeline.groups` is the wiring `Runtime` dispatches.
- `Application` + `RunConfig` own resources/budget/tracing and execution.
- An agent is **not** an execution barrier: it is a named scheduling unit,
  not an ordering constraint. The runtime still schedules by artifact
  availability.

## HITL: humans as first-class participants

A human is just another reaction to the context. The runtime represents a
question with `PendingQuestion`:

```python
class PendingQuestion(BaseModel):
    question: str
    kind: str = "general"          # e.g. "clarify", "approval"
    notes: dict[str, Any] = {}     # routing info ("which agent asked")
    resolution_schema: dict | None = None   # optional JSON Schema for a form
```

A step returns `Ask(...)`, and the answer comes back through `Resume(...)`
(an instruction that marks the `PendingQuestion` answered, §60):

```python
from reactifact.interaction import Ask, Resume

return Ask("Approve the estimate?", kind="approval")
# ... the web/UI sees a pending question and shows a waiting state ...
return Resume(question_artifact, "да")
```

When the UI needs a typed answer, pass a Pydantic model as `schema=` and
resume with a model or a mapping — `resolution_data` carries the JSON-safe
value, while `resolution` keeps the legacy string form:

```python
class RefundApproval(BaseModel):
    approved: bool
    note: str = ""

return Ask("Approve the refund?", kind="approve", schema=RefundApproval)
# ...
return Resume(question_artifact, RefundApproval(approved=True, note="ok"))
# or: return Resume(question_artifact, {"approved": True})
```

Read it back with `question.data.approved()` / `question.data.answer_text()`
(fallback to `resolution` keeps old code working).

The producing agent sees the answer as a new event (the corresponding
`PendingQuestion` artifact is updated). Web demos query
`context.pending_questions()` to know whether to render a "waiting" state.

Pattern: **activate stage → immediately ask** (the repair `ApprovalStage`
creates the approval `PendingQuestion` the moment it becomes eligible, without
waiting for a user message), then **react to the answer** on the next event.

For a re-derivable question (`f"steer:{qid}:{round}"`, `medic-lab`'s steering
ask), pass `id=` to `Ask(...)` so a guard
(`if context.get(id) is not None: return None`) can stop the step from
asking again while the question is still unanswered — the same idempotency
idiom as `effects.create_once`.

## Outbox: external side effects

A step should never perform external I/O itself — send an email, call a
webhook, deploy. It records the **intent** and the runtime performs it, once,
after the intent is committed:

![The outbox: a step records a PendingAction (no I/O), the runtime commits it, and only after the commit a dispatcher calls the world once per stable id. Replay, retry and merge rebuild state from the commit chain and never re-send.](../img/outbox-flow.svg)

```python
from reactifact import Artifact, PendingAction, Application
from reactifact._step import Emit, Step
from reactifact._pipeline import Pipeline
from reactifact.consume import Consume
from reactifact.interaction import Act


class Notify(Step):
    async def run(self, order: Artifact[Order]) -> tuple[Emit[Receipt], Act]:
        # stable, content-derived key -> idempotent re-runs and merges
        return (
            Emit(Receipt(order_id=order.data.id), id=f"receipt:{order.data.id}"),
            Act(
                "notify",
                key=f"notify:{order.data.id}:email",
                payload={"to": order.data.email, "order": order.data.id},
            ),
        )


async def dispatch(context: Context, action: Artifact[PendingAction]) -> None:
    if action.data.kind == "notify":
        await send_email(action.data.payload, idempotency_key=action.data.idempotency_key)


pipeline = Pipeline(seed_type=Order, answer_type=Receipt)
pipeline.on(Order, Notify(), name="notify")
app = pipeline.to_application(validate=False)
await app.runtime(ctx, dispatcher=dispatch).arun()
```

The runtime dispatches every committed-but-undispatched `PendingAction` after a
generation commits (and keeps the turn alive until the outbox is empty), marking
each `dispatched` — or `failed` (then re-raising) if the dispatcher throws. A
failing dispatcher must be idempotent on `action.data.idempotency_key`, because
resume is at-least-once ([durability](durability.md)).

Why it holds up:

- **Replay** reconstructs state without running the runtime, so it never
  re-sends; the `replay` CLI reports `dispatched / pending / failed` counts.
- **Retries** re-derive the same id, so `Act(...).apply()` returns `None` — no second
  intent. Two produces in one generation (snapshot isolation) both see nothing,
  but the outbox dedupes at drain.
- **Branches** that independently reach the same action share the id and merge
  to one intent; a `dispatched` side wins whichever branch is the merge target,
  so a merge never re-sends an already-sent action. Divergent payloads under one
  id raise `MergeConflict`.
- **Merge is pure state**: it never dispatches. Call
  `await runtime.flush_pending_actions()` after a merge if no new trigger will
  run.
- **Operations**: there is no background relay — the next `arun()` drains the
  outbox, and `flush_pending_actions()` drains it without a generation (call it
  on startup and periodically from your own timer). A failing dispatcher marks
  the action `failed` (bumping `attempts`), fires
  `Runtime(on_dispatch_error=...)`, and re-raises; `retry_action(id)` re-arms
  it. Backoff/retry policy belongs to the application or the dispatcher.

## Tool agents: LLM + tools (blocking or HITL)

For "the model decides which tool to call" flows, use the built-in agents:

```python
from reactifact.consume import Consume
from reactifact._group import HITLToolGroup

class OpsFlow(HITLToolGroup):
    name = "ops"
    system = "You run Kubernetes/GitLab/Ansible tasks."
    tools = [...]        # FunctionTool instances
    max_steps = 8
    max_asks = 2
    steps = [BuildReport()]  # your step: typed ToolAnswer -> Report

pipeline.on(Project, OpsFlow())
```

- `ToolUseGroup` — blocking loop: the LLM emits `tool_call`, the runtime runs the
  tool, the observation feeds the next step. No human in the loop.
- `HITLToolGroup` — same, plus the LLM can emit `ask`: a `PendingQuestion` is
  created, the loop pauses, and the human's answer returns as
  `Observation(source="user")`. Tool *execution* itself is also gated by
  `ToolUseHITL`, so risky commands wait for a human click before running.

The `devops` example is the canonical `HITLToolGroup` demo (LLM tool router +
approval for K8s/GitLab/Ansible mutations).

### Tool loop plus post-processing

The tool loop and the step that turns its `ToolAnswer` into a domain artifact
have different wake contracts. `follow_steps` makes that split explicit:

```python
from reactifact._step import Step
from reactifact._group import Group
from reactifact._pipeline import Pipeline
from reactifact.consume import Consume
from reactifact._group import ToolUseGroup


class Bridge(Step):
    produces = (Answer,)

    async def run(self, answer: Artifact[ToolAnswer]) -> Ensure[Answer]:
        return Ensure(Answer(text=answer.data.text), id=AnswerKey(answer.data.query_id))


pipeline.on(
    ResearchTurn,
    ToolUseGroup(
        name="kb_react",
        system=...,
        tools=[...],
        follow_steps=[Bridge()],
    ),
)
```

`ToolUseGroup` expands into `kb_react:tool` (consumes `ResearchTurn`) and
`kb_react:finish` (consumes `ToolAnswer` filtered by `agent="kb_react"`). Pass
`finish_on=[...]` when the post-step also needs the original trigger, and
`tool_on=[...]` for extra tool-phase contracts.

If you need **one** agent instead of two, keep the raw `ToolUse` step:

```python
Group(
    steps=[ToolUse(...), Bridge()],
    on=[
        ResearchTurn,
        Select[ToolAnswer].by_field("agent", "kb_react"),
    ],
)
```

Use the split when the post-step only needs `ToolAnswer`; use the explicit
`Group` when it needs both the original trigger and the answer in one
scheduling unit. `ToolUseGroup` takes `follow_steps=`, not `steps=`; `name=` is
the display label, while the tool step keeps its own `tool_name`.

### Deferred tool groups: many tools without the context cost

Connecting several MCP servers (or any large tool sets) means every one of
their schemas would otherwise land in the system prompt on every step, most
of them never called. `DeferredToolGroup` keeps a group's tools out of the
prompt — only its name, description, and bare tool names show up in a
compact catalog — until the LLM asks for it by calling the built-in
`load_tools` tool. `ToolUse`/`ToolUseGroup` support it; `ToolUseHITL`/
`HITLToolGroup` don't yet (see the class docstring for why):

```python
from reactifact.tools.use import DeferredToolGroup, ToolUse
from reactifact.mcp import mcp_stdio_tools

async def load_github_tools():
    async with mcp_stdio_tools("npx", ["-y", "@modelcontextprotocol/server-github"]) as tools:
        return tools

github_group = DeferredToolGroup(
    group_id="mcp:github",
    display_name="GitHub",
    description="Issues, PRs, repos, code search",
    tool_names=["create_issue", "search_repos", "create_pr"],
    loader=load_github_tools,
)

ToolUse(
    system="...",
    tools=[...],                       # always-visible tools
    deferred_tool_agents=[github_group],  # hidden until requested
)
```

`loader` runs at most once per group per `ToolUse` run — the group's real
tools (full schemas) join the regular tool list for the rest of that run
once loaded.

## Structured output: never parse raw JSON yourself

The runtime wraps a single LLM call into a `pydantic` schema with retries and
lenient JSON parsing:

The first argument is an `LLMProvider` — usually an injected `llm: LLMProvider`; code with only a `Context` can pass `context.resources.llm`. Functions and provider methods share the same parse/retry policy.

```python
from reactifact.structured import StructuredLLM, structured_llm

# procedural variant:
body = await structured_llm(
    llm, schema=AnswerBody,
    system="You assemble coherent answers.",
    user=f"Question: {question}\nFacts: {facts}",
)

# re-usable object variant:
_extractor = StructuredLLM(ProjectInfo, system="Extract repair facts; unknown = null")
facts = await _extractor.call(llm, user=message_text)
```

Both return `None` on a missing model or a parse failure after retries — and the
caller is expected to handle `None` (see fallbacks). If you need to tell
"no provider configured" apart from "the provider is down" (e.g. to alert on
a real outage) without changing that `None` handling, pass `on_error`:

```python
def alert_if_down(reason: str, exc: Exception | None) -> None:
    if reason == "provider_error":
        logger.error("LLM outage: %r", exc)

body = await structured_llm(llm, schema=AnswerBody, user=text, on_error=alert_if_down)
```

Build the `system`/`user` strings with `PromptTemplate` (core): declared
variables, a `KeyError` on missing vars, and model-attribute fields
(`template.render(topic=…, question=…)`) — no hand-rolled `.format` in app code.
For a reusable pair use `PromptPair(SYSTEM, USER).render(...)`, whose
`.as_kwargs()` also passes the prompt hash.

Wrap this in a `Step`: call `structured_llm`, then return the model or an
`Ensure(..., id=...)`; the step records inputs and provenance explicitly.

## Plan-and-execute: draft once, run one step at a time

For a goal that decomposes into an ordered sequence of dependent steps, use the
`PlanExecute` recipe. The recipe owns ordering, gating, idempotent re-entry and
completion; your domain supplies three hooks:

```python
class MyPlan(PlanExecute[Goal, PlanStep, StepResult, FinalAnswer]):
    goal_type = Goal
    step_type = PlanStep
    result_type = StepResult
    final_type = FinalAnswer

    async def plan(self, context, goal): ...
    async def execute_step(self, context, step, history): ...
    async def finish(self, context, goal, results): ...


MyPlanPipeline = MyPlan().pipeline(seed_type=Goal)
```

`PlanExecute` runs exactly one step per generation and re-triggers itself from
the new `StepResult`; the last result triggers `finish`. See
`tests/test_recipe_plan_execute.py` for the runnable cases.

## Correlating across artifact types

`Consume.condition` only ever sees the single artifact matched by its own
type — it can't look at a *different* type's instance to decide whether to
fire. The real cases that need that ("a `Report` and its answered
`PendingQuestion` exist for the same thread", "no `HelpdeskTicket` has been
filed for this thread yet") used to get hand-rolled *inside* `run()`,
exactly the guard logic `consumes` exists to keep out of there.
`reactifact.consume.CorrelatedConsume` (and its two single-purpose factories)
puts that back where it belongs — on the class declaration:

```python
from reactifact.consume import AbsentConsume, JoinConsume

ApprovalGate = Group(
    steps=[RecordApproval()],
    name="approval_gate",
    on=[
        Select.join(
            Report, PendingQuestion,
            key=lambda d: d.thread_id,
            part_conditions={PendingQuestion: lambda d: d.answered},
        ),
    ],
)

TicketGate = Group(
    steps=[FileTicket()],
    name="ticket_gate",
    on=[
        Select[Report].absent(HelpdeskTicket, key=lambda d: d.thread_id),
    ],
)
```

`Select.join(*parts, key=...)` fires once every listed type exists for the
same key; `AbsentConsume(type, absent_type=..., key=...)` fires for `type`
only where no matching `absent_type` exists yet for the same key. Both are
thin factories over `CorrelatedConsume(require=..., forbid=...)` — reach for
`CorrelatedConsume` directly when a case needs *both* at once (required
present **and** forbidden absent), which neither factory alone can express
without nesting one inside the other. the step reads `inputs` the same
way it would read a mixed list from several ordinary `Consume`s — no
`isinstance`/scan guard needed inside the body.

## Selecting one of several triggers

Each step owns its consume contract, so an agent with several steps does not
need a global trigger: a step that reads `ResolvedDocuments` simply does not
run for a `DecisionReply` event.

```python
class FinalizeWithDocuments(Step):
    produces = (DraftAnswer,)

    async def run(self, docs: Artifact[ResolvedDocuments]) -> DraftAnswer:
        return DraftAnswer(query_id=docs.data.query_id, source="documents")


class DirectFinalize(Step):
    produces = (DraftAnswer,)

    async def run(self, reply: Artifact[DecisionReply]) -> DraftAnswer:
        return DraftAnswer(query_id=reply.data.query_id, source="direct")
```

Wire each step with its own group:

```python
pipeline.on(ResolvedDocuments, FinalizeWithDocuments())
pipeline.on(DecisionReply, DirectFinalize())
```

For conditional selectors, use `Select[T].by_field(...)`/`.by_status(...)` in
`pipeline.on(...)`. The runtime skips the step for events outside its group's
contract, so the body needs no type guard. A DELETED event on
the step's own consumed type is the one exception: `trigger` is `None` there
(the data is gone); use `inv.event`/`event: Event` when reacting to deletions.

## Reacting to deletions

`Consume` listens to CREATED/UPDATED by default. A step that must react when an
artifact disappears includes the event type explicitly:

```python
from reactifact import Artifact, Context, Effects, Event
from reactifact._step import Select, Step

class ResetPlan(Step):
    produces = (Project,)

    async def run(
        self,
        context: Context,
        event: Event,
        effects: Effects,
    ) -> None:
        assert context.get(event.artifact_id) is None
        project = context.latest(Project)
        if project is not None:
            effects.update(project, plan=[], stage="plan")
```

Two rules for deletion-reactive steps:

- There is **no trigger artifact** — the data is gone. Take `event: Event`
  (or `inv.event`), not `Artifact[T]`; use `event.artifact_id` /
  `event.artifact_type`.
- The version store keeps history: `ctx.get(id)` is `None`, while
  `ctx.version_history(id)` / `find_versions(...)` still return prior versions.

Caveat: today `Context.delete()` emits only `ARTIFACT_DELETED` and does **not**
mark dependents `STALE` (unlike `update()`). If deleting an input should
invalidate derived artifacts, either handle it in an explicit
deletion-reactive step or mark those dependents stale yourself. Treat this as
the deletion contract until the core grows delete→stale invalidation.

## Reading input without waking up on it

`pipeline.on(trigger, step)` declares the step's reaction; its typed parameters
are reads. The recurring case: an agent runs when a `Question` arrives but also wants
`ConversationHistory` as input, without re-running once per history artifact:

```python
class Reply(Step):
    produces = (Answer,)

    async def run(
        self,
        question: Question,
        history: ConversationHistory,
    ) -> Answer:
        ...
```

`history` is collected, validated and recorded as an input. `pipeline.on(...)`
decides what wakes the group and therefore the step; a step with a different
trigger belongs in a different `pipeline.on(...)`. `triggers=` is still right
for a fully imperative step that assembles a `Patch` directly.

## One group, several reactions

A `Group` has one wake contract, but its steps do not have to share one
trigger. A `StepReaction` pairs a step with the artifacts that wake it inside
the group; the group wakes on the union and each step runs only when the event
matches its own `on=`:

```python
from reactifact._step import Select
from reactifact._group import Group, StepReaction

research = Group(
    steps=[
        StepReaction(
            scout,
            on=Select[ResearchTurn].by_fields(
                {"status": "researching", "domain": "rag"}
            ),
        ),
        StepReaction(verify, on=Evidence),
    ],
    name="research",
)
```

When every step carries a reaction and the group omits `on=`, the group's wake
contract is the union of the reactions, so `pipeline.mount(research)` works.
`group.step(step, on=...)` is the same wiring in builder form:

```python
research = Group(name="research")
research.step(scout, on=ResearchTurn)
research.step(verify, on=Evidence)
```

Inside the group a reaction replaces the step's implicit gate: its typed
parameters become pure reads (a missing required one is a `MissingInputError`,
not a silent skip) and `on=` decides when it runs. The step itself stays pure,
and the same step can sit in two groups with different reactions.

With an explicit `Group.on=`, every reaction type must be part of it — the
group never wakes on an event its own `on=` does not name. `validate()` reports
a step whose reaction can never fire.

## Filtering inputs with conditions

A `Select`/`Consume` condition decides **which artifacts are eligible**; it is
not a run guard. Use it when an input type is too broad and the step should
only see a subset:

```python
# not-run: illustrative
from typing import Annotated
from reactifact.selector import Condition
from reactifact._step import Select, step

active_policy = Condition.all_of(
    Condition.not_equals("status", "draft"),
    Condition.equals("kind", "policy"),
)

@step
async def answer(doc: Annotated[Doc, Select.where(active_policy)]) -> Answer:
    return Answer(text=doc.text)
```

For one equality, the shorter forms are enough:
`Annotated[Doc, Select.by_field("kind", "policy")]` / `Annotated[Doc, Select.by_status("ready")]`, or
`Annotated[Doc, Select...]` on a typed parameter. `Consume.by_field` /
`Consume.by_status` apply the same condition to the wake contract.

Why conditions instead of `if` inside `run()`:

- the runtime collects only matching artifacts, so the step body stays free of
  filtering and `isinstance`/attribute checks;
- a waking `Consume` does not fire for irrelevant values;
- contracts and UIs can render the condition (`select.describe().condition`)
  instead of showing an opaque lambda.

`Condition` is an optional tree (`equals`, `not_equals`, `in_`, `not_in`,
`exists`, `all_of`, `any_of`, `not_`); `Condition.predicate(fn, label=...)`
wraps an escape-hatch callable. A `Guard` is different: it decides whether the
step runs at all around input resolution (`Guard.idempotent`,
`Guard.field`), while a condition decides which inputs match.

## Keyed resources and typed DI

A plain class parameter is injected by type. That is enough when the type is
unique; put a `ResourceKey` in `Annotated[T, KEY]` when it is not:

- the same type is registered twice (primary/archive, two stores);
- the value has no useful injectable type (`list[...]`, a callable, a scalar,
  a protocol without a concrete implementation).

For duplicate concrete instances or containers, a `NewType` brand is usually
shorter: `Providers = NewType("Providers", list[DocumentProvider])`.

```python
# not-run: illustrative
from collections.abc import Callable
from typing import Annotated

from reactifact import ResourceKey

PRIMARY = ResourceKey[TokenBudget]("primary")
ARCHIVE = ResourceKey[TokenBudget]("archive")
PROVIDERS = ResourceKey[list[DocumentProvider]]("providers")
FORMAT = ResourceKey[Callable[[str], str]]("format")

Primary = Annotated[TokenBudget, PRIMARY]
Providers = Annotated[list[DocumentProvider], PROVIDERS]
Formatter = Annotated[Callable[[str], str], FORMAT]

async def run(
    self,
    primary: Primary,
    providers: Providers,
    formatter: Formatter,
) -> ...:
    ...
```

Type-based injection remains the default (`clock: Clock`). The keyed annotation
is only an explicit override; the parameter is a resource, not an artifact, so
it never appears in reads, contracts or a tool's JSON schema.

If a step needs several keyed values in one body, inject `RuntimeResources`:

```python
async def run(self, resources: RuntimeResources) -> ...:
    primary = resources.require(PRIMARY)
    providers = resources.require(PROVIDERS)
```

Register the values once:

```python
resources.register(PRIMARY, TokenBudget("primary", 1000))
resources.register(ARCHIVE, TokenBudget("archive", 50))
resources.register(PROVIDERS, [StaticProvider(...), ...])
resources.register(FORMAT, format_brief)
```

Use `Annotated[...]` aliases in a module to keep signatures short. The alias is
still the underlying type; if two same-type resources should be statically
non-interchangeable, give their roles distinct `Protocol`/`NewType` types or
use a typed dependency bundle (see the injection reference).

## Debouncing fan-out

A fan-out step that creates several artifacts of one type in a single commit
(five `Evidence` from one search step) fires one event per artifact. An
agent consuming that type by default runs once per event — five times for
one batch. `Select[T].debounce()` collapses same-generation events for that wake
contract into a single run:

```python
pipeline.on(Select[Evidence].debounce(), collect)
```

The single run reads `inputs` (collected fresh from `Context`), not
`event` — that's exactly the "which one changed" information debouncing
discards, so a debounced step should never key off `event` for anything
beyond "something changed." Debouncing is scoped to the `Consume` it's set
on, not the whole agent: an agent with a mix of debounced and
non-debounced `Consume`s only collapses the debounced type's events. A
debounced run also correctly costs **one** against `Budget(max_runs=...)`,
not one per collapsed event.

## Fallbacks: honest degradation

Deterministic work stays deterministic; generative work degrades *honestly*:

1. If **no model is configured** — use the deterministic variant
   (canned options, fallback plans): demo mode without a key.
2. If a **model returns nothing usable** — do NOT substitute canned answers;
   report the failure openly: *"Не удалось подобрать варианты…"*.

The `repair` example implements both paths in `_make_design_options`:
`fallback_options` only when `context.resources.llm is None`, otherwise a
clear failure message.

## Cost/rollback model ("change → rebuild")

Long multi-stage conversations occasionally need to *go back*. The `repair`
example models this as: parse the change request → determine the earliest stage
affected → reset everything downstream deterministically:

```python
target = rollback_target(changed)      # "plan" | "estimate" | …
updates = _downstream_resets(target)   # clears design_options/plan/estimate
updates |= {"stage": target, "info": new_info, "handled_msg": ""}
```

Resetting `handled_msg` re-arms the stages so the rebuild actually runs. This
is the manual twin of `StatusMachine` — for those workflows where rollback is
part of the product, not a lifecycle.

## Budget and fairness

`Budget` caps a run:

```python
from reactifact import Application
app = Application(
    PIPELINE,
    config=RunConfig(budget=Budget(max_runs=200), max_concurrency=2),
)
await app.run(seed)          # or app.run_context(ctx) for prepared inputs
```

- `max_runs`, `max_iterations`, `max_seconds`, tool-call caps — the runtime
  stops and reports `RunOutcome` (`completed` | `budget_exhausted` | …) with
  `RunStats`.
- `Group.concurrency_limit` (LLM-bound agents default to a lower cap) + the
  runtime's global `max_concurrency` keep provider rate limits happy — the
  `medic-lab` demo runs a hypothesis laboratory with a LLM-limit of 2 inside a
  global cap of 6.
- By default one agent's exception propagates out of `arun()`/`astream()` and
  stops the whole run (§69 — fail loud, not silently). Opt into isolating it
  instead with `Runtime(isolate_errors=True, on_agent_error=...)`: that
  agent contributes no patch this generation, unrelated agents still make
  progress, and the failure is traced (`AgentSpan.error`) and counted
  (`RunStats.errors`) rather than hidden.

## Chat memory with sessions

State lives in the context, so *chat memory is just state*. Across requests:

```python
store = SessionStore(FileKVBackend("sessions"))
session = await store.open(session_id, resources=resources)
# ...create UserMsg, astream, await session.save()
```

`store.open` rehydrates the context from the last checkpoint; a background
step (`Consume`/trigger) can trim history, update a `handled_msg` pointer, and
patch pending questions. The web demos ship this pattern verbatim.

## Status machines for long lifecycles

See [recipes](recipes.md). The rule of thumb for choosing between patterns:

| Situation | Approach |
| --- | --- |
| An artifact moves through agent states | `StatusMachine` + a verification step |
| A workflow needs to roll *back* on user edits | stage guard + `_downstream_resets` |
| Explore & compare alternative states | `branch()` + `merge()` (§39-§40) |
| "Which of these did the model pick?" | `PickStage`-style parse + guard |

## Determinism as a habit

- The **step contract**: write `effects.create/update/delete/link/upsert(...)` and
  return `None`; the runtime compiles the slot into one atomic patch (§24).
  `Patch` is the transport — you rarely type it in an ordinary step.
- Make eligibility a guard, not a lucky scheduling accident (`return None` early).
- Prefer stable ids (`answer:{qid}`, `ref:{sid}:{owner}`) → idempotent re-runs.
  `effects.create_once(Model(...), id=...)` folds the "already done"
  guard into the call — `None` back means skip, don't rebuild the guard by
  hand above every `create`.
- Pure decision functions (`next_status`) are unit-testable without a runtime.
- Every LLM call has a structured schema, a retry budget, and a `None` path.