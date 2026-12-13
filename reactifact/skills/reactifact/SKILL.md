---
name: reactifact
description: Build, extend, refactor, migrate/upgrade, review, inspect or debug Python agents with reactifact, the artifact-driven reactive runtime. Use this whenever the user mentions reactifact, artifacts, a Context, Group/Step/StepReaction/Consume, Pipeline.on, Effects, provenance, wiring/contracts, a reactive agent graph, CI gates (validate/contracts diff), or asks for an agent pipeline, recipe or multi-agent flow in Python — even when they do not name the framework. This is the entry point of the reactifact skill pack; it holds the mental model and routes to the focused skills (agents, llm, rag, knowledge, testing, eval, observability, migration). Do not use it for generic Python questions that involve no agent pipeline.
---

# reactifact — the mental model and the working loop

> **This skill pack is the canonical API surface.** Read it before opening
> `reactifact` source or inventing helpers. The installed bundle matches the
> version reported by `pip show reactifact`; if a symbol is missing, say so or
> check `reactifact.__version__` — do not guess a legacy API.

reactifact is a reactive runtime over **typed, versioned, provenance-aware
artifacts**. There is no imperative orchestration and no mutable state dict. A
step declares its typed inputs and may produce an artifact
(`produces`); it writes changes as **effects**; the runtime compiles a turn's
effects into one atomic patch and loops until nothing new can run. The graph of
artifacts *is* the program state.

Need this skill first, then load only the focused skill the task needs (see the
routing table below). Loading every skill wastes context and blurs the rules.

**When not to use it.** A fixed A → B → C chain, a one-off script, or a single
function call does not need a runtime: plain Python (or LangGraph) is simpler.
reactifact earns its keep when state is shared across steps, must be auditable,
or must be re-derived after a crash. Don't wrap every script in a `Group`.

## The three invariants

Everything else follows from these. Violating one is what makes an LLM's
reactifact code look like LangChain wearing a costume.

1. **State changes only through a returned change (or a raw `Effects` slot).**
   Return a model or `Emit`/`Ensure`/`Edit`/`Drop`/`Relate`; `effects: Effects`
   is the low-level escape hatch for batch/conditional writes and integrations.
   Never assign to the context or mutate `artifact.data`. The runtime commits
   the change set as one atomic patch.
2. **A step declares its inputs and outputs.** Typed parameters are the
   step's inputs; `Annotated[T, Select...]` narrows which artifacts a parameter
   sees. `produces=(Answer,)` is the allowed create set. A `Pipeline` declares
   the reaction (`pipeline.on(...)`); steps, [...]
   stay pure and never own the wake contract.
3. **Everything is a typed artifact with provenance.** Answers link to their
   evidence (`answer.link("supported_by", evidence)`); downstream code and
   `reactifact.eval` trust the graph, not the prose.

## Pick the primitive, not the workaround

Start at the top; only move down when the higher-level form genuinely cannot
express the task. Most "framework friction" is reaching for `Context`, a
hand-built `Patch`, or a custom imperative step when a typed step would do.

1. **`@step` / `Step` with typed inputs.** Declare typed parameters and
   `produces`; return a model or `Emit`/`Ensure`/`Edit`/`Drop`/`Relate`, or
   write `effects`. `scope=` and `Select.all().unscoped()` cover correlation
   and cross-turn history;
   `guard=` adds a pre/post run condition; `ArtifactKey` names a stable id;
   `CurrentRequest` and `Progress` are injected by type; `Ask`/`Act`/`Resume` are return-style instructions.
   A `Group` groups one or more steps with one wake contract and one policy;
   mount it with `Pipeline.mount(...)`.
2. **`on=` / `Select` for event-shaped work.** `on=` on `pipeline.on`
   decides *when* the group wakes; it accepts
   a type, `Select[T]...` or an advanced `Consume`. `Annotated[T, Select...]`
   on a step parameter decides *which* artifacts it receives
   (`Select.by_field`/`by_status`/`where`, lifecycle forms, `idempotent`,
   `debounce()`, `read_only()`). `select.describe()` exposes the result to
   contracts.
3. **A recipe** when the flow is a known pattern: `TurnContextStep` for a
   conversation window + digest, `Pipeline.branch` for
   mutually exclusive cases, `ApprovalGate`, `ReflectionLoop`, `PlanExecute`,
   `StatusMachine`, `WindowPruner`, `materialize_doc`. Use `Verify(Answer)` for
   live quality checks without a dummy `Step(...)`.
4. **Low-level API only when the flow is genuinely imperative:** a custom step that builds a `Patch` directly, or direct `Context` queries that
   cannot be expressed as typed inputs, or a custom `Patch` for an integration.
   This is an escape hatch, not the authoring style; document why in a
   comment.

The same ladder applies to conversations: prefer `TurnContextStep` +
`TurnContext` over every step taking `Context` and rebuilding the
transcript. Inside a step use `Conversation.add_effect(effects, ...)` (not
`add`, which writes directly); `window=0` renders an empty window when you
deliberately want no history.

## Tools and typed services

An external operation is a `@tool` (or a `Tool`/`FunctionTool` when you need
full control); an LLM picks it in `ToolUseGroup`/`ToolUse`. A tool's plain-class
parameter is **injected** from `RuntimeResources`, not sent to the model:

```python
# not-run: illustrative — K8sClient is your app type
from reactifact import RuntimeResources, tool


@tool
async def get_pod(name: str, k8s: K8sClient) -> dict:
    """Need one pod by name."""
    return await k8s.get(name)


resources = RuntimeResources()
resources.register(K8sClient, K8sClient())
```

Use `Injected[T]` (shorthand for `Annotated[T, Inject()]`) only when the type
would otherwise be read as data — a pydantic/dataclass collaborator, or a
`NewType` resource key:

```python
# not-run: illustrative
@tool
async def refresh(settings: Injected[Settings]) -> str:
    ...
```

Plain classes and protocols stay bare. For a keyed value — the same type twice,
a `list`/`Callable`, a runtime key — put the `ResourceKey` in
`Annotated[T, KEY]`; for duplicate concrete instances or containers prefer a
`NewType` brand (`Providers = NewType("Providers", list[DocProvider])`): tools
need `providers: Injected[Providers]`, steps resolve a bare `Providers`. Inject
`RuntimeResources` itself when a step needs several keys in one body.

Static validation treats `Injected`/`Annotated[T, KEY]` parameters as resources.
A bare pydantic model is still an artifact: seed `resource_types=[Settings]` or
mark it `Injected[Settings]`. Full details:
`reactifact/references/injection.md`; tool loops and HITL:
`reactifact-llm/references/tools.md`.

## Canonical example

The smallest end-to-end pipeline: seed a `Question`, a step reads it and
creates an `Answer`, the runtime runs to a fixpoint.

```python
import asyncio
from pydantic import BaseModel
from reactifact import Application, Group, Context, Pipeline, RunConfig, step


class Question(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


@step
async def answer(question: Question) -> Answer:
    return Answer(text=question.text.upper())


pipeline = Pipeline(seed_type=Question, answer_type=Answer)
pipeline.mount(
    Group(steps=[answer], on=Question, name="answerer")
)
app = pipeline.to_application(config=RunConfig(traces=True))

ctx = Context()
ctx.create(Question(text="hello"))
app.run_context(ctx)

assert ctx.latest(Answer).data.text == "HELLO"
```

`run()`/`run_context()` run to a fixpoint: they re-schedule steps whose consumed
artifacts exist until nothing new is produced. `arun()`/`arun_context()` are the
async variants; `astream()`/`astream_context()` stream the same run.

The canonical app is `Pipeline` + `pipeline.to_application()` + `RunConfig`. `RunConfig`
owns resources, budget, tracing and concurrency; `Application` adds run, chat,
HTTP, daemon, MCP/tool and test transports. See
`references/application.md` before writing a full app.

## Choose the entry point

| Need | Use | Why |
| --- | --- | --- |
| one run of a pipeline (script, job, service) | `Pipeline(...)` + `.mount()` + `pipeline.to_application()` | `Pipeline` owns structure; `Application` (from `to_application`) plus `RunConfig` owns resources/budget/tracing and `run/arun`/`answer()` |
| a persisted multi-turn chat | `app = pipeline.to_application(config=RunConfig(...))` then `app.chat(...)` | sessions, `invoke/stream/history/answer`, `router()`, `test_client()`, shared run config; pass `Invocation` for retry-safe turns |
| ordered stages with barriers | `Pipeline.stage(...)` | agents stay reactive inside a stage; the next stage starts at quiescence; `Stage(reopen=True)` allows re-entry |
| a custom `Context`/`Session`/scheduler | `app.runtime(ctx, session=..., scheduler=...)` | full control without importing `Runtime`; `RunResult.trace()` plus `trace_id`/`trace_store` stay available |

For example, the same `answer` step as a one-shot pipeline:

```python
# not-run: illustrative — answer/Question/Answer from the example above
from reactifact import Group, Pipeline

pipeline = Pipeline(seed_type=Question, answer_type=Answer)
pipeline.on(Question, answer, name="answer")
result = pipeline.to_application().run(Question(text="hello"))
assert result.context.latest(Answer).data.text == "HELLO"
```

`Chat` is the FastAPI-shaped facade for conversations:
`app = pipeline.to_application()` gives the app for one request, and `app.chat()`
opens its session. Bind the
engine to your own context with `app.runtime(ctx, session=..., scheduler=...)`;
reach for `Runtime` directly only for custom integrations.

Inspect the declared surface — steps, reads/produces, tools, timeout/retry —
with `reactifact contracts <module> --format table` (or Markdown/JSON), or
mount `create_contracts_router(agents)` from `reactifact.contracts.web` as an
opt-in FastAPI page (`/contracts`, `/api/contracts`, `/contracts.md`). The page
shows the wiring table, artifact inventory, issues, group graph and artifact
flow.

### Inspect and gate a pipeline

```python
from pydantic import BaseModel
from reactifact import Pipeline, step


class Note(BaseModel):
    text: str


class Summary(BaseModel):
    text: str


@step
def summarize(note: Note) -> Summary:
    return Summary(text=note.text)


pipeline = Pipeline(seed_type=Note, answer_type=Summary)
pipeline.on(Note, summarize, name="summarize")

report = pipeline.wiring()    # validate=True by default
print(report.to_text())       # step | wake | gate | reads | produces | deletes | scope
report.why("summarize")       # branch, gate source, reads, issues
report.artifact("Summary")    # producers, consumers, required_by
# report.overlay(trace)       # ran/skipped steps, actual writes, missing types
```

- `T` required, `T?` optional, `T[]` list; `gate=implicit` means typed
  readiness still gates the step.
- `gate=select`/`reaction`/`branch` names the explicit source.
- `report.filter(group=, artifact=)` and `report.diff(previous)` narrow and
  compare snapshots; `to_dict()` carries `schema_version`.
- CLI gates: `validate --strict`/`--max-warnings N`/`--format json`,
  `contracts --snapshot PATH`, `contracts --diff PATH --fail-on-drift`,
  `trace ... --wiring MODULE`.
- A CLI source can be a ready `Pipeline`, a list of groups, or a zero-argument
  factory (`module:build_pipeline`).

## The working loop

Follow this order for any non-trivial task. Each step has an exit criterion —
do not skip ahead, because a wrong artifact model is expensive to unwind.

1. **Design the artifacts.** Name the `BaseModel` types and the provenance
   edges between them. Exit when every piece of state the user mentioned is a
   type, and every "because/which supports" is a relation.
2. **Design the steps.** For each transformation: what it reads, what it
   produces. Exit when inputs and outputs are artifacts.
3. **Implement the steps.** Effects or a returned model; deterministic logic in
   Python, the LLM only for reasoning. Exit when no step mutates and every
   answer links its evidence. → `reactifact-agents`, `reactifact-llm`
4. **Wire and run.** Bundle steps into a `Group`/`Pipeline`, call
   `pipeline.to_application()`, seed inputs, then `app.run(seed)` (or
   `app.run_context(ctx)` for a prepared context). Exit when the run reaches a
   fixpoint and produces the target artifact.
5. **Test, then evaluate.** Assert on the produced graph with `ScenarioLab`
   (deterministic, no network), then measure quality over a dataset.
   → `reactifact-testing`, `reactifact-eval`.

For an existing codebase, do steps 1–2 as a review first: find the places that
mutate state or call agents directly, and turn those into the model above —
`reactifact-from-langchain` has the mapping.

## Routing table

| Task | Skill | Key reference |
| --- | --- | --- |
| Write/review steps, inputs, effects, provenance | `reactifact-agents` | `reactifact-agents/references/consume.md`, `reactifact-agents/references/effects.md` |
| Add an LLM step, structured output, tools, budget | `reactifact-llm` | `reactifact-llm/references/providers.md`, `reactifact-llm/references/tools.md` |
| Assemble an app, transports, lifecycle | this skill | `reactifact/references/application.md` |
| Wire branches, stages, validate the contract | this skill | `reactifact/references/pipeline-wiring.md` |
| Understand/debug wiring, implicit gates, `StepReaction` | this skill | `reactifact/references/pipeline-wiring.md` |
| CI gates: strict validate, contracts drift, wiring snapshots | this skill | `reactifact/references/pipeline-wiring.md` |
| Stable artifact ids and idempotency | `reactifact-agents` | `reactifact-agents/references/ids-and-keys.md` |
| Project layout and scaffolding | this skill | `reactifact/references/project-layout.md` |
| Register/inject app services into steps or tools | this skill | `reactifact/references/injection.md` |
| Upgrade an existing reactifact app | this skill | `reactifact/references/migration-0.33.md`, `reactifact/references/migration-0.32.md` |
| Retrieve from files/CSV/web/knowledge, RAG, fan-out | `reactifact-rag` | `reactifact-rag/references/sources.md` |
| Build/refresh a knowledge corpus, connectors, indexes, jobs, `/knowledge` | `reactifact-knowledge` | `docs/en/knowledge.md`, `examples/knowledge_formats` |
| Guardrails, prompt masking, authorization/scopes, per-tenant quota | this skill | `reactifact/references/trust-and-safety.md` |
| Test/debug a pipeline deterministically | `reactifact-testing` | — |
| Score quality over a dataset, CI gate | `reactifact-eval` | — |
| Traces, metrics, sessions, durability, CLI/viz, trace overlay | `reactifact-observability` | — |
| Call or serve another agent over A2A (Agent2Group) | `reactifact.a2a` (module, not a skill) | `docs/en/a2a.md` |
| Port LangChain/LangGraph code | `reactifact-from-langchain` | — |

The `docs/en/...` paths point into the reactifact repository (or the docs site
https://bzdvdn.github.io/reactifact/): an installed skill bundle carries only
the skills and their `references/`, not the docs tree.

Docs (when the skills are not enough): `docs/en/concepts.md`,
`docs/en/effects.md`, `docs/en/recipes.md`, `docs/en/providers.md`,
`docs/en/testing.md`, `docs/en/eval.md`, `docs/en/observability.md`.

## Top mistakes (and the structural fix)

| Wrong | Right |
| --- | --- |
| `context.state["x"] = v`, or mutating `artifact.data` | return a model/`Emit`, or `effects.create/update(...)` |
| treating a step's return value as a function result | return the model/`Emit` — the runtime commits it as an artifact; downstream steps read it |
| calling another step directly | declare an agent's `consumes`; give the step typed inputs and `produces`; let the runtime schedule |
| a fresh `Runtime` per request with an empty context | seed the context; keep one session across turns |
| state in a module global or a plain dict | make it an artifact (typed, versioned, traced) |
| free-text answer with no links | create source artifacts and `link("supported_by")` |
| a manual `isinstance(trigger...)` guard | declare `Group(..., on=...)` or `Annotated[T, Select...]` |
| wiring behavior inside a step | put app-level reactions in `pipeline.on`/`Group.on` |
| guessing an API from memory | check it: `python -c "import reactifact; help(...)"` or the docs |

## Glossary

- **Artifact** — an immutable, typed snapshot in the `Context`
  (`ctx.latest(T) -> Artifact[T]`; `.data` is your pydantic model, `.id`,
  `.version`, `.content_hash`). History lives in the context store.
- **Context** — the queryable artifact graph (`latest`, `list_artifacts`,
  `related`, `relations`, `get`, `artifact_version`).
- **Application** — the runnable app: `Pipeline` + `RunConfig`; owns
  `run/arun/astream`, `chat`, HTTP, daemon, MCP/tool and test transports.
- **RunConfig** — runtime settings and `resources` (a `RuntimeResources` or a
  `ResourceContext` factory).
- **RuntimeResources** — typed app dependencies: providers, clients, authz,
  memory, sources. Register with `resources.register(Type, instance)`; inject it
  directly when you need several keyed values.
- **Injected** — `Injected[T]` is the shorthand for `Annotated[T, Inject()]`;
  mark a pydantic/dataclass collaborator or a `NewType` key so it is injected
  instead of read as data. Plain classes/protocols need no marker.
- **ArtifactKey** — a named stable id scheme (`answer:<query_id>`) shared by
  guards, writes, idempotent reads and cleanup.
- **NewType** / **ResourceKey** — a type-level key (`NewType`) for duplicate
  concrete instances/containers, or a `ResourceKey` in `Annotated[T, KEY]` for
  protocols, callables and dynamic keys.
- **Tool** — an external operation with a JSON schema; `@tool`, `FunctionTool`
  or a `Tool` subclass.
- **Step** — the unit of transformation: typed inputs and `produces`, `run()`
  or a `@step` function; return a model for create-sugar or write `effects`.
- **Group** — the group and scheduling unit: an ordered list of `steps` plus
  policy (retry, timeout, fallback, priority) and the `on=` wake contract.
- **Select** — the selector behind both `Annotated[T, Select...]` reads and
  `on=Select[T]...` wake filters (`Select.by_field`, `Select.where`,
  `Select.on_create`, `Select.after_delete`, `Select.idempotent`,
  `Select.debounce`, `Select.read_only`, `Select.all().unscoped()`, ...).
  `select.describe()` returns a structured `SelectSpec`.
- **Join** — `Join(Select[A].by_field(...), Select[B].by_field(...), key=...)`
  is the `Select.join(...)` AND across artifact types; it fires only when every part
  exists for one key, and joined typed parameters resolve from that group.
- **Condition** — an optional predicate tree for a `Select`/`Consume`
  (`Condition.equals`, `in_`, `exists`, `all_of`, `any_of`, `not_`); use it when
  one field is not enough. Plain callables/`where()` still work.
- **Consume** — advanced/internal runtime spec; author wake-ups with
  `on=Select[...]` instead. It remains importable for advanced cases.
- **Unscoped** — legacy alias for `Select.all().unscoped()`, which reads a type
  across every turn instead of only the current `scope`.
- **Effects** — the low-level step-scoped escape hatch; compiled into one `Patch`.
- **Progress** — an ephemeral UI status from a step (`ProgressEvent`, never
  committed); inject `progress: Progress` or use `self.progress`. `kind` is a
  `ProgressKind` (`status`, `agent`, `tool`); tool loops announce `tool` with
  `phase`/`tool`/`ok`/`latency_ms`, and `Chat` forwards `status`+`tool` as
  distinct frames.
- **CurrentRequest** — read-only `Mapping` of `Runtime.arun(request=...)`,
  injected by type.
- **TurnContext** — a recipe artifact with the current query, previous query,
  window and digest, so downstream steps need no `Context`.
- **Relation** — a typed provenance edge (source —relation→ target).

## Self-check before you are done

1. No step assigns to `context` or to `.data` — everything goes through
   `effects` or a returned model/`Emit`. (Search your diff for `= ` on
   context/artifacts.)
2. Every terminal artifact (answer/report/decision) has a provenance edge to
   what justifies it.
3. Every step's inputs and outputs are artifacts (or it is an explicit
   side-effect-only step with `produces=()` / `deletes=(...)`), and `Runtime`
   is built once with the full agent/step list.
4. Tests assert on artifacts, the path, and relations — not on returned values
   — and pass with no network (`FakeLLM`/`ReplayLLM` or no LLM at all).
5. You verified the real API of anything you were unsure about; you did not
   invent a signature.

## Where to look

- `references/effects-and-state.md` — reading state, ids, provenance,
  multi-turn sessions, determinism.
- `references/application.md` — application assembly, transports, lifecycle,
  ownership, HITL and invocation identity.
- `references/pipeline-wiring.md` — contract, agent/mount wiring, branch,
  stage, validation.
- `references/project-layout.md` — generated app/daemon layout and CLI checks.
- `references/injection.md` — typed resources, `Injected`/`NewType`/`ResourceKey`,
  overrides and ownership.
- `references/migration-0.33.md` — 0.32 → 0.33 upgrade checklist (Group owns
  `on=`, typed inputs and `Select`; `Consume` remains advanced).
- `references/migration-0.32.md` — 0.31 → 0.32 upgrade checklist (keyed DI, required services, memory callbacks).
- `references/migration-0.31.md` — 0.30 → 0.31 additive upgrade checklist.
- `references/migration-0.30.md` — 0.22/older → 0.30 migration checklist.
- The focused skills above, and the bundled examples in `examples/`
  (`knowledge`, `knowledge_formats`, `repair`, `devops`, `forklab`,
  `fintech_audit`, `chat`).
