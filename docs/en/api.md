# API reference

Top-level symbols exported by `reactifact` (see `reactifact/__init__.py`). The format
for each section: name — one-line role. Details live in the doc-strings of the
modules — see [the auto-generated reference](../reference/index.md) for those
rendered directly from source (signatures, types, full docstring text) on
the docs site, rather than copied here by hand. Per-area pages:
[Knowledge](../reference/knowledge.md), [Evaluation](../reference/eval.md),
[Sources](../reference/sources.md), [Providers](../reference/providers.md),
[Recipes](../reference/recipes.md), [Tracing](../reference/tracing.md).

## Stability

reactifact is pre-1.0 (`0.41.0`) but not `rc` — the surface below is the stable
contract, not a moving target. It is **machine-checked**: `tests/test_public_api.py`
pins `reactifact.__all__` and the canonical submodule exports
(`reactifact.consume`, `reactifact._group`, `reactifact._step`, `reactifact.chat`,
`reactifact.tools.use`, `reactifact.eval`, `reactifact.recipes`,
`reactifact.providers`, `reactifact.tracing`) and the documented public layers
(`reactifact.knowledge`, `reactifact.quick`, `reactifact.masking`,
`reactifact.audit`, `reactifact.redaction`, `reactifact.viz`, `reactifact.web`,
`reactifact.testing`, `reactifact.a2a`, `reactifact.mcp`, `reactifact.replay`,
`reactifact.verify`, `reactifact.metrics`, `reactifact.guardrails`,
`reactifact.authz`, `reactifact.quota`, and more), so a new export there has to
be added deliberately (and documented), never by accident.

- **Public API = every name in `reactifact.__all__`** and the pinned submodule
  `__all__` above, including the optional knowledge, quick, masking, audit,
  redaction, viz, web, testing, MCP and A2A surfaces. If it's
  importable from `reactifact` but not in `__all__`, it's an internal detail with
  no compatibility guarantee — e.g. `reactifact.relations.RelationGraph` and
  `reactifact.commit_log.CommitLog` exist because `Context` was split into
  smaller modules for readability, but neither is exported: `Context` is the
  supported surface, they are not.
- **SemVer, pre-1.0 style**: a minor bump (`0.24.0` → `0.25.0`) may add symbols
  or, rarely, change behavior in a way `CHANGELOG.md` marks `Breaking` — pre-1.0
  minors are where reactifact is still allowed to correct a design mistake. A
  patch bump (`0.14.0` → `0.14.1`) never removes or renames a public symbol and
  never changes documented behavior, only fixes bugs against it.
- **Deprecation**: a symbol on its way out stays importable and keeps working
  for at least one minor release; it is marked deprecated in the docstring and
  `CHANGELOG.md` (with the replacement) before any removal, and removal only
  happens in a minor release under a `### Breaking` heading. If a removal
  cannot wait, the `### Breaking` entry and the migration guide must say so
  explicitly (0.23's `Effects.ask/resume/act` is such an exception).
- **Every breaking change is called out in `CHANGELOG.md` under a `### Breaking`
  heading**, even in a pre-1.0 release — see [release.md](release.md). If you
  only read one section before upgrading, read that one.
- **1.0 means this page stops moving**: the [release checklist](release.md#release-checklist)
  is the bar for leaving pre-1.0; after that, SemVer 1.x applies (no
  breaking change in a minor).
- Anything under `reactifact.cli.*` beyond the documented `python -m reactifact …`
  subcommands, and anything in a module's tests-only helpers, is implementation
  detail regardless of whether it happens to be importable.

## Import map

`reactifact` top-level is a curated shortcut for the core primitives and the
main facades. Specialized objects live in their canonical submodule; import
from there when you want the full surface:

| What | Canonical import |
| --- | --- |
| steps, agents, return-style instructions, input annotations | `from reactifact._step import Select, SelectSpec, Step, step`; `from reactifact._group import Group, HITLToolGroup, ToolUseGroup`; `from reactifact.selector import Condition` |
| advanced consume/runtime specs (authoring uses `Select`/`on=`) | `from reactifact.consume import Consume, IdempotentConsume, JoinConsume`; `Consume[T](T, condition=lambda artifact: ...)` types the predicate as `Artifact[T]`, and `Pipeline.branch(key=...)` is typed from `on: type[T]` |
| HITL/outbox instructions | `from reactifact.interaction import Act, Ask, Resume` |
| chat hooks and memory | `from reactifact.chat import Chat, ChatReply, ChatMemory` |
| tool loops | `from reactifact.tools.use import ToolUse, NativeToolUse, ToolUseHITL` |
| an agent/subflow as a tool | `from reactifact.tools.agent import AgentAsTool` |
| providers and provider specs | `from reactifact.providers import EmbeddingSpec, LLMProvider, LLMSpec` |
| recipes | `from reactifact.recipes import CleanupPlan, ScopedCleanup, TurnContextStep` |
| verification | `from reactifact.verify import Verify` |

`reactifact._step` and `reactifact._group` are the canonical packages. Import
`Step`, `Select`, `SelectSpec` and `step` from `reactifact._step` (or from the
top-level `reactifact`), and `Group`, `ToolUseGroup`, `HITLToolGroup` from
`reactifact._group`. `Group` is the only group: steps, policy and `consumes`
live on one object. `Group` is also the top-level import (`from reactifact import Group`).
`Consume` is the advanced runtime spec (what `Select.to_consume()` builds); author
wake-ups with `Select` and `on=`.
`Pipeline.on` is the canonical wiring call, and `Runtime(groups=...)` is the
canonical runtime parameter. `Consume` and the lifecycle consume classes are
advanced runtime specs: import them from `reactifact.consume`.

`reactifact.__all__` remains the shortcut for `Context`, `Artifact`, `Step`, `StepInvocation`,
`Group`, `StepReaction`, `Select`, `Effects`, `Pipeline`, `Application`,
`RunConfig`, `Chat`, `Budget`, `ResourceContext`, `ResourcesFactory`, `ResourcesSpec`,
the lifecycle consumes, `CurrentRequest`, the input annotations, and tools.
The freeze test pins both the top-level set and the canonical submodule
`__all__` lists.

## Legacy compatibility facade (`reactifact.quick`)

`reactifact.quick` remains importable for compatibility, but it is **not the
recommended authoring path**: new code uses `recipes.llm_step` plus explicit
`Pipeline`/`Application` wiring (see [Quickstart §0](quickstart.md) and
[Recipes](recipes.md)). The facade exposes `.agent`/`.agents` and the run's
`.context` so existing callers keep working while they migrate.

| Symbol | Role |
| --- | --- |
| `agent(system, schema)` | one structured LLM call → one typed artifact |
| `rag(sources)` | retrieval → materialize → answer, with `supported_by` provenance |
| `tools_agent(system, tools, human=False)` | LLM + tools (`human=True` → HITL asks) |
| `chat_agent(pipeline)` | a configured `Chat` over a `Pipeline`/`Application` (in-memory store by default) |
| `Question` / `Doc` / `Answer` | the generic artifact models the facade uses |

## Context & state

| Symbol | Role |
| --- | --- |
| `Context` | versioned working state; resources; `request` (the active turn's per-request mapping); queries; `latest(Model)`; announce; diff/checkout (`at(version)` for a snapshot); `compact(keep_commits=, keep_versions=)` to bound history (`compacted_at`); `apply_commit(commit)` replays a commit into the live state (the append-only session load path) |
| `View` | result of a typed join query (`context.view(...)`) |
| `RuntimeResources` | providers + sources + app resources; `RuntimeResources.from_env()` builds llm/embedder/image from the standard env vars for demos (missing ones stay `None`, `llm=`/`embedder=`/`images=` override); `register(Type, instance, owned=False)` / `get(Type)` / `require(Type)` / `has(Type)` / `registered_types` for typed collaborators (`ResourceKey[T]` when two of one type); inject `resources: RuntimeResources` into a step/tool when you need several keyed values in one body; an explicit registration wins over artifact resolution for that type; `owned=True` hands the resource to `aclose()`; string `get`/`set` stay as the `additional` escape hatch; `redactor=` scrubs trace text; trace text is capped by `Tracer(limits=TraceLimits(max_data_chars=…))`; `await resources.aclose()` closes owned resources (LIFO) and then the llm/embedder HTTP clients (duck-typed, async `aclose()` or sync `close()`) — call it yourself at real shutdown; `record_tool_args=True` puts tool args on `ToolRun` (scrubbed by `redactor=`) |
| `ResourceContext` | the `session_id`, typed `request` and optional `tick` a `resources` factory receives |
| `ResourcesFactory` / `ResourcesSpec` | public types for a `RunConfig.resources` value: a `RuntimeResources`, a `ResourceContext -> RuntimeResources` factory, or a zero-arg factory; `ResourcesSpec` is the full union accepted by `RunConfig` |
| `ResourceKey[T]` | a typed handle for registering two resources of one type (primary/replica, per-tenant). In a step/tool, request one with `Annotated[T, KEY]`; `T` may be `list[...]`, a callable, a protocol or a scalar. |
| `ResourceScope` / `RuntimeResources.scope(factory)` | `async with` builder that creates resources on the current loop and closes them on exit — the loop-safe way to own providers (see the class docstring) |
| `current_request()` | the active turn's request mapping (same as `StepInvocation.request`) |
| `CurrentRequest` | read-only `Mapping` of `Runtime.arun(request=...)`; inject `request: CurrentRequest` (or use `Step.request`/`inv.request`) instead of a contextvar |
| `Commit`, `Read`, `Write` | version bookkeeping and recorded provenance ops |
| `ContextCheckpoint` | lightweight view of one commit (`id`, `version`, `parent_ids`, `created_at`, `author`, `message`, `writes`); `context.checkpoints()`, `context.checkpoint(id/version)`, `context.at(checkpoint)` |

## Artifacts & changes

| Symbol | Role |
| --- | --- |
| `Artifact` | immutable `(id, version, data, content_hash)` handle; history lives in `Context` (`artifact_version`/`version_history`/`find_versions`) |
| `ArtifactKey` | stable typed id scheme: `ArtifactKey(Answer, prefix="answer", field="query_id")` → `answer:<id>`; bound string for `Ensure`/`Emit`/`Context.create`, unbound key for `Select.idempotent(AnswerKey)`; explicit prefix survives model renames |
| `Guard` | step run condition: `@step(guard=Guard.idempotent(AnswerKey))`, `Guard.field(...)`, `Guard.ready(...)`, `Guard.has(...)`, `Guard.all/any/not_`, `Guard.custom(...)`; `pre` runs before input resolution, `post` on collected inputs; a denial skips the step without `MissingInputError` |
| `ArtifactConflict` | optimistic-concurrency failure: `effects.update(..., expected_version=…)` / `Context.update` expected a different version; the runtime validates the whole generation before applying any patch |
| `reactifact.hashing` (`canonical_json`, `content_hash`, `sha256_hex`, `domain_hash`, `verify_domain_hash`, `HASH_PREFIX`) | shared canonical JSON profile and versioned/domain-separated hashing; `ArtifactVersion.content_hash` and commit ids delegate to it; `NaN`/`Infinity` are rejected |
| `register_type(Model, *, type_id=, aliases=, migrate=)` (`reactifact.types`) | stable persisted type identity: a rename/move of a model no longer breaks loading old sessions/commits/events. `type_id_of`/`resolve`/`migrate_payload`; default id is the qualified name |
| `Patch` | the runtime's compiled change-set (transport); steps write effects (`effects`/`inv.effects`), `Patch` is assembled by the runtime |
| `reactifact.operations` (`Create`/`Update`/`Delete`/`Link`/`Unlink`/`Relation`) | the compiled operations a patch carries (§12) |
| `Create`, `Update`, `Delete`, `Link`, `Unlink`, `Relation` | op records from which patches are built |
| `Context.apply_patch(patch, author=, message=)` | applies a `Patch` atomically as one commit without a runtime turn (validation + writes + commit log/events); rejects empty patches |
| `Context.erase` / `Tombstone` | purges an artifact's payload from state, retained versions, relations and commit history (serialized blobs no longer carry it) and leaves a content-free `Tombstone` audit artifact; unlike `delete`, history is scrubbed |

## Groups & steps

| Symbol | Role |
| --- | --- |
| `Group` | the scheduling unit: `Group(steps=[...], on=..., name=..., retry=..., timeout=..., fallback=..., fallback_on=..., fallback_skip=..., priority=..., concurrency_limit=..., capabilities=..., wakes=...)`. `wakes=` is an advanced/internal wake predicate, not the authoring wake contract. It owns the wake contract and the policy shared by its steps; `Pipeline.on(...)` creates one; `Pipeline.mount(group)` wires a prebuilt group that already has a wake contract; `on=` takes an artifact type, a `Select[T]` filter or a `Consume`; `group.on` exposes the wake contract, and `group.wake_source` reports `explicit`/`reaction`/`steps`/`none`. `Group.as_units()` exposes the expansion form, and `group.produces` is the computed union of the steps' outputs (declaration order, deduplicated). `Pipeline.groups` exposes these units. A pipeline fragment exposes `pipeline_groups(name=, consumes=)`. `steps=` also accepts `StepReaction(step, on=...)`, and `group.step(step, on=...)` appends one; a reaction replaces that step's implicit typed-input gate. A step without a reaction keeps the reactive default: its required typed inputs both narrow the event and keep it waiting until they exist. When every step carries a reaction and `on=` is omitted, the group wake is the union of the reactions |
| `StepReaction(step, on=...)` | one `Step` plus its own wake contract inside a `Group`: the group wakes on the union, and the step runs only when the event matches its `on=` (artifact type, `Select[T]` or `Consume`). Replaces the step's implicit typed-input gate, so its typed parameters become pure reads (a missing required read is a `MissingInputError`, not a silent skip). The `Step` stays pure and can be reused in another group with a different reaction. When every step carries a reaction and `Group.on=` is omitted, the group's wake contract is the union; with an explicit `Group.on=`, every reaction type must be in it (`validate()` reports a dead step otherwise). |
| `PipelineFragment` | protocol for a reusable group of agents: one `pipeline_groups(name=, consumes=) -> Sequence[Group]`; `Pipeline.on(trigger, fragment)` calls it. Tool loops and composite recipes are fragments (a tool phase + a finish phase) |
| `Condition` / `SelectSpec` | `Condition` is the small predicate tree used by `Select.by_field`/`by_status` (`equals`, `in_`, `exists`, `all_of`, `any_of`, `not_`); `Select.describe()` returns a `SelectSpec` with `mode`, `events`, `unscoped`, `idempotent`, `after_delete`, `condition` and `condition_data` for contracts/UIs. Plain callables and `where()` still work |
| `Select` | input-selection metadata for `Annotated[T, Select...]`: `Annotated[Doc, Select.by_field("kind", "policy")]`, `Annotated[list[Doc], Select.all()]`, `Annotated[Event, Select.after_delete(Scratch)]`, `Annotated[Answer, Select.idempotent(AnswerKey)]`, `Select.all().unscoped()` (cross-turn). A plain annotation is the default (latest single value, all for `list[T]`); optionality comes from `T | None`. The agent's `consumes` decides when the group wakes — `Select` only decides which artifacts the parameter sees. `Select.by_fields({"kind": "policy", "status": ("!=", "draft")})` builds an all-of condition from a field mapping (plain value = equality; tuple operators `!=`, `in`, `not_in`, `exists`). `Select.by_id(id)` and `Select.by_key(ArtifactKey, *values)` match one exact artifact id (`AnswerKey(qid)` for the key form); the contract reads `id == ...`. Define the key at module level when the step module uses `from __future__ import annotations`. `Select.when(callable)` and `Select[T].when(callable)` are constructor forms and receive the artifact, like `Condition` and `Consume.condition`; combine conditions with `Select.by_fields`/`Select.where`, not by calling `.when` on an existing selection. `select.describe()` returns a structured `SelectSpec`. `Select.mode` is `auto` by default; `all()` requires a `list[...]` annotation and `latest()` a scalar. `Select[T]` binds the type for a standalone `pipeline.on(...)` filter (`Select[Doc]` or `Select[Doc].by_field("kind", "policy")`); pass a tuple to OR filters for several types, or `Join(...)` to AND them by a correlation key. The typing-friendly `Annotated[T, Latest()]` is a context read (not collected and not gating); the legacy `Latest[T]` was removed. `Select` on a parameter only chooses which artifact it reads; `pipeline.on(...)` owns the reaction. For a wake contract, `Select[T].debounce()` collapses same-generation events, `.read_only()` keeps a type as input without waking, `.absent(U, key=...)` requires U to be absent, and `.subclasses()` includes subclasses. Use `Select.all().unscoped()` for history. `Consume` remains an advanced/internal runtime spec and compatibility import; new code authors with `Select`. `Select[T]` is the canonical spelling; `Select(Type)` is not supported. |
| `Runtime(groups=..., pipeline=..., turn_schedule=...)` | low-level per-turn engine on an existing `Context`; `pipeline=` derives groups and the turn schedule from a definition (mutually exclusive with `groups=`); `groups=` takes explicit `Group`s; `turn_schedule=` overrides the pipeline strategy. `Application`/`Chat` construct it for you (`app.runtime(context)`, `app.chat()`), so normal app code does not import it |
| `Application.runtime(context, **kw)` / `.run_context(context)` / `.arun_context(context)` / `.astream_context(context)` | bind the app config to an existing `Context` (session, streaming, several seeded artifacts). The context's sources/typed resources stay authoritative; a missing `llm` is filled from `config=` and `override()` fakes apply. `runtime()` forwards `Runtime` keywords such as `session=`, `dispatcher=`, `scheduler=`; the merged resources stay bound to the context (a later `clear_overrides()` does not undo them) |
| `Chat(pipeline, *, config=RunConfig(...), store=...)` | typed chat facade over a `Pipeline`/`Application` (the pipeline owns agents and seed/answer types). Canonical: `app = pipeline.to_application(); chat = app.chat(...)`, which shares the app validation/tracer/trace store and applies `app.override()`; `config=` replaces the app config as a whole; `trace_store=` borrows an existing store. API: `invoke/stream/history/answer`, `seed_factory`, `per_turn`, `resume_pending=`, `router()`, `http()`, `test_client()`, `store=`. A raw `Pipeline` validates by default (`validate=False` skips); `resource_types=` adds typed resource seeds; `config.resources` supplies the app-wide instance or a `ResourceContext` factory, and a factory owns each instance it returns. A pending `PendingQuestion` makes the default reply `waiting: true` with a structured `question`; `resume_pending=True` makes the next turn its answer. `.validate()` / `.describe()` mirror Pipeline and accept `with_memory=`; `.http()` is the session-persisted FastAPI app; `.session(id)` returns a read-only `SessionView` for tests/diagnostics; `.close()`/`.aclose()` and `async with` close the trace store and resources Chat owns. A Chat created by `app.chat()` inherits the Application lifecycle; enter the app (`async with app` or FastAPI lifespan), not `async with chat`. |
| `Pipeline(name=..., seed_type=..., seed_field="text", answer_type=..., extra_seed_types=, extra_terminal_types=, allow_cycles=)` | the authoring object and reusable definition. `init` takes the static contract only: primary `seed_type`/`answer_type` (Chat/HTTP/tool) plus extra validation seed/terminal types and expected-cycle declarations; `.seed_types`/`.terminal_types` expose the combined sets. Wire it with `pipeline.on(trigger, step)` for one step, `pipeline.on(trigger, Group(steps=[...]))` for several, `pipeline.mount(group|subpipeline|sequence)` for already-built groups, `branch(on=, key=, cases=, default=...)` (each case may be a `Group`, a raw `Step` or a sequence of them; case keys may be strings or `Enum` members; labels use the enum value), and `stage(name, reopen=, wake=)`. `groups` is the wiring (steps + consumes/triggers + policy); `.branches` exposes the `Pipeline.branch` groups. `.validate(allow_cycles=...)`/`.describe()`/`.wiring()`/`.mermaid()` are static; `.describe()` includes branches and `.mermaid()` groups them. `.wiring(validate=True)` is the reading view (step/wake/gate/reads/produces/deletes/scope plus the artifact inventory); it marks `!!`/`~` validation issues, and `validate=False` skips them; after `to_application()` the validated report is cached. `wiring().why(step)` expands one step, `wiring().artifact(name)` returns the artifact's producers/consumers/required_by, `wiring().filter(group=, artifact=)` narrows it, `wiring().diff(previous)` reports topology changes, `wiring().overlay(trace)` overlays a run, and `wiring().to_mermaid()` is the artifact-first flow (`artifact_mermaid()` is the shortcut). `.artifacts()` returns the inventory alone. The turn strategy follows the definition: staged when stages exist, reactive otherwise |
| `PipelineDefinition` | shared definition base for `Pipeline` (`groups`, `seed_type`, `answer_type`, `validate`/`describe`/`mermaid`, `turn_schedule`) |
| `Branch` | one conditional routing group from `Pipeline.branch`: `on`, `key`, `cases`, `default`, and `outputs` (possible artifact types per case). Cases accept `str` or one `Enum` type; `key` may return the member or its `.value`, and contract/UI labels use `.value`. Branches are introspection, not an exclusivity proof |
| `Pipeline.to_application(config=None, *, validate=True, strict=False, resource_types=)` | canonical runtime boundary: returns a runnable `Application` for this definition; `Application(pipeline, ...)` remains the low-level form;
| `Application(pipeline, config=None, *, validate=True, strict=False, resource_types=)` | the runnable app: construction validates the static contract and freezes the definition; `resource_types=` supplies registered pydantic services to validation (a `RuntimeResources` instance auto-contributes its `registered_types`); `.pipeline` is that definition; `.workspace_id` is the app's trace scope; `.branches`, `.seed_types` and `.terminal_types` mirror it; `.validation` is the construction report (or `None` when validation was skipped); `.run`/`.arun`/`.astream` (each takes `invocation=Invocation`), `.run_context`/`.arun_context`/`.astream_context`, `.answer`/`.aanswer`, `.chat`, `.daemon`, `.router`/`.http`/`.as_tool`, `.test_client`, `.override`/`.clear_overrides`/`.overrides`, `.close`/`.aclose`, `async with`, `.validate`, `.describe`, `.mermaid`; owns resources, budget, tracing, concurrency and the `last_result`/`last_context` of the most recent run. A `traces=` path or `True` creates an owned store; a `TraceStore`/`PostgresStore` instance is borrowed and left open by `close()`. |
| `RunConfig` | runtime settings for `Application`: `resources` (a `ResourcesSpec`: `RuntimeResources`, a `ResourceContext` factory or a zero-arg factory), `budget`, `workspace_id` (stable trace scope for this app; empty keeps the historical unscoped/`request["workspace_id"]` behavior), `tracer`, `max_concurrency`, `isolate_errors`, `on_agent_error`, `lifespan`, `traces`, `trace_sample`, `drain_unmatched_events` (default `True`; staged turns drop events no agent can consume), `post_turn(context)` (after the schedule, before the final save); use `pipeline.to_application(config=RunConfig(...))` |
| `Daemon(pipeline, *, config=RunConfig(...), seed_source=, interval=, run_once=, max_ticks=)` | low-level interval loop; canonical is `app.daemon(seed_source=..., interval=...)`. Accepts a Pipeline or an `Application`: `seed_source(tick)` may be sync/async and return `None` to skip; graceful SIGINT/SIGTERM, per-tick error isolation. `Daemon(tick=fn)` is the custom-tick form (the bundled daemon template) |
| `RunResult` | `.context`, `.runs`, `.outcome`, `.latest(Type)`, `.sources(artifact)`, `.hash`, `.trace_id`, `.trace()` |
| `RetryPolicy` | per-agent retry config: `max_attempts`, `backoff`, `max_backoff`, `retry_on`; a retry gets a fresh `Effects` slot, so only the successful patch commits |
| `run_subflow(parent, *, agents, input, output_type=, isolate=True, link=, source=, inherit_trace=True, inherit_budget=True, …)` | runs child agents on an isolated Context (or a parent branch), optionally links outputs to the seed, passes the parent tracer and stamps `trace_metadata.parent_run_id`; returns `SubflowResult` |
| `SubflowResult` | `context`, `seed`, `outputs`, `output`, `run_id`, `parent_run_id`, `stats` |
| `describe_contracts(agents, branches=...)` / `ContractReport` | static `on`/consumes/produces/tools contract plus branch groups and a derived `wiring` (`WiringReport`); Markdown/JSON/HTML include the wiring tables, artifact inventory and `!!`/`~` issues; `Pipeline.describe()` attaches the validated wiring, `Chat.describe()` the inferred one; `ContractReport.to_mermaid()` groups branch cases into subgraphs; CLI `reactifact contracts <module|module:factory> [--format md\|json\|table] [--snapshot PATH] [--diff PATH --fail-on-drift]`; `WiringReport.schema()` is the published Draft 2020-12 JSON Schema, `to_json()` serializes `to_dict()`, and `contracts --schema` prints it without a pipeline |
| `validate_contracts(*, groups=, steps=, seeds=, terminal=, budget=, allow_cycles=)` / `ValidationReport` | static contract check over raw steps and/or groups (steps first, like `Runtime`): unknown inputs (errors), dead outputs/never-scheduled/unreachable/cycle warnings, and a `self_wake` warning when an explicit group wakes on an output it can produce from an ungated step; `Pipeline.validate`/`Application` also add `staged_dead_edge` (a type consumed only by an earlier stage without `reopen`) and `uncleaned_scratch` (`scratch=True` with no `deletes`/`CleanupPlan`), and accept `resource_types=` for registered pydantic services; a bounded `budget=` or `allow_cycles=True`/`allow_cycles=[types]` suppresses expected cycle warnings; `raise_for_errors()`; also warns `step_unreachable` when a step’s gated inputs cannot wake its agent; optional/collection reads are `read_guard`s and do not create cycles; CLI `reactifact validate <module|module:factory> [--strict\|--max-warnings N] [--format json]` (or `graph --check`) |
| `Scope` / `Unscoped` / `Consume` / `IdempotentConsume` | declarative (or decorator) reaction declaration; `Consume.by_field` for scoped events; `Consume.by_base` / `include_subclasses=True` wakes on a marker base's subclasses; `IdempotentConsume(T, id_of=...)` wakes only while the derived id is absent; `debounce=True` collapses several same-generation events into one run; `Annotated[T, Select.all().unscoped()]` reads T across every turn instead of only the step's `scope`; `Scope("query_id", aliases=("turn_id",))` accepts a renamed correlation field (the primary field wins; an alias fallback warns) |
| `Consume.on_create` / `Consume.on_update` / `Consume.on_delete` / `Consume.on_stale` | lifecycle-specific `Consume` subclasses: wake only on create, update, delete or stale; `Consume.on_delete` needs `event`/`Trigger` because the data is gone |
| `reactifact.consume.CorrelatedConsume` | fires (and feeds inputs) only for a correlation key where every `require` type is present and every `forbid` type is absent — the mechanism behind `JoinConsume`/`AbsentConsume` |
| `reactifact.consume.Select.join(*parts, key=…)` | `CorrelatedConsume` factory: fires once every listed type exists for the same key |
| `reactifact.Join(...)` | typed `CorrelatedConsume` factory for `pipeline.on(...)`: `Join(Select[Doc].by_field(...), Select[Turn].by_field(...), key=...)` waits until every part exists for one key; typed parameters of the joined types resolve from that same group, so a tuple remains OR while `Join` is the AND |
| `reactifact.consume.AbsentConsume(type, absent_type=…, key=…)` | `CorrelatedConsume` factory: fires for `type` only where no matching `absent_type` exists yet for the same key |
| `Step` / `@step` | the work unit (also `scope=` / `Step(..., scope=...)`, `produces=()` + `deletes=(T,)` for side-effect-only steps): class `run(...)` gets typed inputs + `effects: Effects`; function `@step` gets typed inputs, or one low-level `inv: StepInvocation` when it needs the effect slot, trigger or request (any parameter name works; only an unannotated `call`/`step_call` is the legacy form). `pipeline.on(trigger, step)` is the group wake contract; a step without a reaction keeps the reactive default, where its required typed inputs also form its local event/readiness gate. Use `StepReaction` when a step inside a multi-step group needs its own trigger (then its typed parameters are pure reads). A tuple is OR; `Join(...)` is an AND across artifact types. Joined parameters resolve from the trigger's group. **Typed parameters are the inputs**; `Annotated[T, Select...]` narrows selection (`Select.by_field`, `where`, lifecycle, `idempotent`, `unscoped`). `@step(selects={name: Select})` / `Step(selects={...})` narrows parameters by name without `Annotated` (validated at construction: unknown name, collaborator/resource, multi-type union, `Latest()` read and bound-type mismatch are errors; an inline `Select` on the same parameter conflicts). Parameters not named in `selects` keep their normal derivation and are read-only inputs; name them (even `Select[T]`) to gate on them. The return annotation is the default `produces`: `Answer`, `Answer | None`, `tuple[Answer, Extra]`, `Emit[Answer]`, `Ensure[Answer]`; `Edit`/`Drop`/`Relate` infer no creates. `produces` itself is a create contract of model types: `Answer | None` there is rejected (a step may return `None` without changing `produces`); `produces=()` is for a step that creates nothing. Pass `produces=` only for effects-based/dynamic outputs (`-> None`, `-> Patch`, bare `Emit`/`Ensure`). `guard=` adds a pre/post run condition (`Guard.idempotent`/`field`/`ready`); a plain service parameter is required (`MissingResourceError` if unregistered); `T | None` opts into an honest `None`. Put extra creates in the same tuple (`produces=(Primary, Extra)`). `Step[Foo]` was removed; use `Step` with `produces`/the return annotation (`Step(Foo)` remains). `timeout=` is a hard per-step deadline; `retry=`, `priority=`, `concurrency_limit=` and `name=` are copied into the implicit group. Return `Emit(model, id=..., links=(...))` when the id/provenance must be explicit, `Ensure(...)` for an idempotent create, or `Edit`/`Drop`/`Relate` for a single mutation. |
| `QuestionKind` (`reactifact.interrupt`) | the framework-defined `PendingQuestion.kind` values (`general`, `approval`, `approve`, `clarify`); application-specific kinds stay plain strings |
| `Ask` / `Act` / `Resume` (`reactifact.interaction`) | return-style interaction instructions: `Ask` creates a `PendingQuestion`, `Act` creates a `PendingAction`, `Resume` records an answer on an existing `PendingQuestion`. Return them from a step; call `.apply()` when you need the resulting `Handle` before commit. They are not injected and are not top-level exports |
| `Progress` | injected ephemeral progress channel: `progress(message, kind="status", **data)` publishes a `ProgressEvent` immediately (a thin view over `Context.announce`, never committed). A step that only announces and then calls an LLM/tools needs no `Context`; class steps can use `self.progress(...)` |
| `Handle[T]` | the patch-local handle returned by `Effects.create` / `Ask.apply` / `Act.apply`; return it from a step to infer `produces` and to link before commit. A returned handle is already applied, so the runtime does not create it twice |
| `Emit[T]` / `Ensure[T]` / `Edit[T]` / `Drop[T]` / `Relate[...]` | return-style change instructions: create with explicit id/links, idempotent create (by id or source), update fields, delete, link — compiled into the same atomic patch. The generic form lets the return annotation infer `produces` (`Emit[Answer]`/`Ensure[Answer]` → `Answer`; `Edit`/`Drop`/`Relate` → no creates). `Emit` with an existing id refreshes it (`upsert`); `Ensure` skips when it exists |
| `Trigger` | secondary (non-artifact) enter condition for a step; `context_condition(artifact, context)` for conditions that need other artifacts (joins/correlation); `debounce` hint consumed by `Runtime` |
| `ToolUseGroup` | blocking LLM+tools loop (`system`, `tools`, `max_steps`, `deferred_tool_groups`, `mode`, `max_observation_chars`, `query_id_of`, `goal_of`, `tool_output_redactor`, `native_answer_ok`, `answer_id`/`answer_id_of`, `on_event`); `tool_step=` accepts a preconfigured `ToolUse`/`ToolUseHITL`, `tool_name=` names the tool step (and its `ToolAnswer.agent` filter), `name=` is the display label, `follow_steps=[...]` names the finish phase (a separate `:finish` agent consuming `ToolAnswer`), and `tool_on=`/`finish_on=` add wake contracts to the two phases explicitly. `steps=` is no longer accepted |
| `HITLToolGroup` | LLM+tools loop that can pause for human answers (`max_asks`, `max_approvals`, `resume_announce`, plus the shared hooks); rejects blocking-only options (`mode`, `max_observation_chars`, `native_answer_ok`, `on_event`) at construction |
| `ToolUse`, `NativeToolUse`, `ToolUseHITL` | the tool-loop step: `mode="json" | "native" | "auto"`; native uses `run_tool_loop`/provider tool calls + textual fallback, `auto` falls back to JSON. `ToolUse` declares `ToolAnswer`; `ToolUseHITL` declares `ToolAnswer`/`Observation`/`PendingQuestion` and waits for a human answer. Hooks: `query_id_of(artifact)` (default `artifact.id`), `goal_of(context, trigger, query_id)`, `tool_output_redactor(context, tool_id, args, text)`, blocking `native_answer_ok(text)`, `answer_id`/`answer_id_of` for a stable `ToolAnswer` id (writes with `create_once`), and `on_event(name, payload)` on `ToolUse`/`NativeToolUse` for the loop event stream. `@tool(progress="...")` formats a per-call status in both JSON and native loops. A subclass can use `self.progress(...)` and return `Emit`/`Ensure` (the base returns `Any`) |
| `DeferredToolGroup` (`reactifact.tools.use`) | a tool group whose schemas stay out of the prompt until `ToolUse`'s built-in `load_tools` tool requests it (`ToolUseGroup`/`ToolUse` only, not the HITL variant) |
| `Injected` | shorthand `Annotated[T, Inject()]` for an injected tool/step parameter (useful when a plain class would be ambiguous); `Inject` is the underlying marker, `Depends` a FastAPI-style alias. A plain class parameter is injected without the marker; `Service | None` is an optional injected collaborator and stays out of the tool schema. A **pydantic model is an argument** unless marked `Injected[...]` or keyed with `Annotated[T, KEY]` — `settings: Settings` goes to the model, `settings: Injected[Settings]` is resolved from `RuntimeResources` |
| `Tool`, `FunctionTool`, `tool`, `ToolOutput`, `ToolError` | tool abstraction and registration; `@tool(progress="Looking at {service}")` gives the tool loop a localized status template; `Tool.execute` is instrumented once (trace `ToolRun` + hooks + record/replay) for both direct calls and `execute_tool`; `@tool(retry=RetryPolicy(...), timeout=...)` retries one call; a plain-class parameter is injected from `RuntimeResources` (not in the schema); a pydantic return type fills `ToolOutput.data`; `ToolOutput.failed(ToolError(code=, message=, retryable=))` gives a typed failure while `ToolOutput.error` stays a plain string |
| `ToolAnswer`, `Observation` | tool results and model observations (loop protocol) |
| `PendingQuestion` | HITL primitive: a paused ask waiting for a human answer, resumed via `Resume(...)`; optional `resolution_schema`, typed `resolution_data`, helpers `approved()` / `answer_text()` |
| `Effects.update(artifact, *, expected_version=…, **fields)` | field-bump of an existing artifact; `expected_version=` opts into optimistic concurrency (`ArtifactConflict` instead of last-write-wins) |
| `PendingAction` | the recorded outbound side effect (`kind`, `idempotency_key`, `payload`, `status`, `attempts`); performed once by `Runtime(dispatcher=...)`, then `dispatched` / `failed` (`retry_action` re-arms) |

`Group` is the canonical group (steps + `consumes` + policy); `Step` lives
in `reactifact._step`.

## Runtime

| Symbol | Role |
| --- | --- |
| `Runtime` | wakes agents on events; `run` / `arun` / `astream` (each takes `request=Mapping` and `invocation=Invocation`); `turn_schedule=` selects the per-turn strategy (`ReactiveSchedule`/`StagedSchedule`); `pipeline=` derives agents and strategy from a definition; `scheduler=` stays the adaptive work-ordering policy; `astream_events(stream_mode=...)` yields typed `RunEvent`s; budget & concurrency; `isolate_errors=True` + `on_agent_error(agent, event, exc)` to keep one agent's exception from aborting the whole run (default: propagates, §69); `dispatcher=async (context, action)` drains the `PendingAction` outbox after each commit (once per stable id, keeping the turn alive until it is empty); `on_dispatch_error(action, exc)` fires when the dispatcher raises (the action is marked `failed` and the exception propagates); `flush_pending_actions()` drains without a generation (e.g. after `merge()`); `drain_unmatched_events=False` keeps unmatched pending events (default drops them after a completed turn); `drain_expected=[T, ...]` adds app-specific types to the expected-drain set (pipeline seeds/terminals and group `produces` are automatic); `post_turn(context)` runs once after the schedule and before the final save; `Budget.max_seconds` is a **hard** turn deadline (cancels the generation in flight); `decisions` is a read-only buffer of this turn's explainability decisions |
| `Runtime.request_stop()` / `await ashutdown(timeout=…)` / `in_flight` | graceful shutdown: stop at the next generation boundary (`RunOutcome.STOPPED`; the current generation still commits); `ashutdown` waits, force-cancelling after `timeout` |
| `reactifact.runtime.active_runs()` / `cancel_run(run_id)` | read-only snapshots of the process's in-flight turns (`RunInfo`) and targeted cancel — readiness/ops, in-process only |
| `StepInvocation.request` | the turn's request mapping inside a step (`Runtime.arun(request=…)` / `Chat.stream(request=…)`); empty when none was set |
| `Budget`, `RunOutcome`, `RunStats`, `BudgetTracker` | run limits (`max_runs`/`max_iterations`/`max_seconds`/`max_tool_calls`/`max_tokens`/`max_cost`) and the final outcome/usage stats (`RunOutcome` includes `budget_time_exceeded` and `stopped`). Token/cost limits count LLM usage without a tracer; cost needs an injected `Pricer` (`reactifact.pricing`) |
| `Event`, `EventType` | the wire format of "something changed" — `ARTIFACT_CREATED`/`UPDATED`/`DELETED`/`STALE` |
| `EventHub`, `ProgressEvent` | progress/announce channel consumed by web UIs |
| `RunEvent` (`reactifact.streaming`) | typed events from `Runtime.astream_events`: `RunStart`/`GenerationStart`/`AgentStart`/`AgentRetry`/`AgentEnd`/`ToolStart`/`ToolEnd`/`ArtifactWrite`/`Values`/`LLMDelta`/`CustomEvent`/`RunEnd`/`RunFailed`; modes `custom`/`updates`/`values`/`debug`/`messages` |
| `Scheduler` | filter → rank → LLM tie-break agent-selection policy, callable from the runtime each iteration (see [design notes](design-notes/adaptive.md)) |
| `uncertainty_policy(...)` | builds the built-in hybrid `Scheduler` (filter → rank → LLM tie-break → top-k) |

## Logging (`reactifact.logging`)

| Symbol | Role |
| --- | --- |
| `configure_logging(level="INFO", *, json=False, stream=None)` | turn on correlated structured logs under `reactifact.*` — silent until called; `json=True` → one JSON object per line |
| `get_logger(name)` | a logger that injects the turn's correlation fields (`run_id`/`session_id`/`generation`/`agent`/`request_id`) into every record |
| `bind(**fields)` | add app correlation fields for a block (`tenant`, `user`, …) |

## Chat layer (reactifact.chat + reactifact.web)

Upgrading from 0.39? The [0.40 migration guide](migration-0.40.md) covers the
removed compatibility aliases and the canonical `Group` vocabulary.

| Symbol | Role |
| --- | --- |
| `ChatReply` | declarative terminal reply: `ChatReply(Answer, field="query_id", render=..., extra=..., empty=...)`; `app.chat(reply=ChatReply(...))` avoids a hand-written `reply(ctx, msg_id)` and can share `extra` with `Transcript.state` |
| `ChatMemory` | optional bounded memory for `Chat`; `ChatMemory.from_transcript(transcript, ...)` binds every message type, each field independent: `keep` (prune the raw thread), `summarize(resources, previous, stale)`+`summary_type` (growing digest; the callable type is `reactifact.chat.SummarizeFn`), `compact_commits` (`Context.compact` — bounds history without touching artifacts); `message_types=[UserQuery, Answer]` (or a marker base) bounds a heterogeneous thread |
| `InvocationStore` (`reactifact.invocation`) | durable claim/replay contract: `claim_invocation`, `finish_invocation(..., claim_id=)`, `get_invocation`, `delete_invocation`; `SessionStore` implements it, and the HTTP adapter accepts it as `invocations=` |
| `Invocation` | transport-neutral run identity: `Invocation.new(idempotency_key=..., scope=...)`; injected into steps by type, carried on `RunResult`, accepted by `Application`/`Runtime` and `Chat`. With `SessionStore` records, a completed chat invocation replays its message id instead of running twice |
| `Turn` (`recipes.conversation`) | chat specialization of `Invocation`: `Turn.new(session_id, idempotency_key=...)`; pass `turn.invocation` to `Chat.invoke`/`stream` |
| `ChatEvent` | one transport-neutral frame; `kind` is `ChatEventKind` (`session`/`status`/`tool`/`message`), so the schema is introspectable; `data` carries `ProgressEvent.data`, `source_kind` the producer's kind |
| `ChatEventKind` / `ProgressKind` (`reactifact.streaming`) | string enums for the chat frame kinds and progress kinds (`run_start`, `status`, `agent`, `tool`, `run_end`); app-defined progress kinds stay plain strings |
| `run_message(runtime, text, *, user_message, reply)` | the turn building block: create input → stream statuses → terminal reply |
| `default_session_state(ctx, user_message)` | generic history reader (any artifact with `.text`), plus the latest pending question as a `waiting: true` assistant message |
| `reactifact.contracts.web.create_contracts_router(agents, *, prefix=, title=, username=, password=)` | opt-in FastAPI router: `/contracts` HTML (Wiring table + artifact-first flow + group graph + collapsed contract tree), `/api/contracts` JSON (including `wiring`), `/contracts.md` Markdown; `agents` may be a zero-arg factory |
| `install_error_handlers(app, *, extra=…)` | maps `AuthorizationError`/`GuardrailViolation`/`QuotaExceeded`/`MergeConflict` to JSON HTTP responses (403/422/429/409) with `{"error": {"code", "message", "request_id", "trace_id"}}`; `extra` overrides/adds mappings. `create_*_app` installs it together with `install_request_id`. |
| `install_request_id(app)` | middleware assigning `X-Request-ID` (and `request.state.request_id`) to every response; error envelopes reuse it and `X-Reactifact-Run-Id` when available |
| `create_chat_router(assistant, *, event_names=…, forward_kinds=…, payload_shaper=…, done_event=…, error_event=…, heartbeat=…, request_factory=…)` | FastAPI `APIRouter` for the SSE contract (`/api/chat/stream`, `/api/runs/{id}`, `/api/health`) — needs the `web` extra. The wire **vocabulary is configurable** (rename kinds, filter, reshape payloads, emit a terminal frame); `error_event`/`heartbeat` control the crash frame and keep-alive pings; `request_factory(request)` builds the per-turn `request=` mapping from the FastAPI `Request` (identity/ACL-aware turns); the event schema is published in the route's OpenAPI `responses` |
| `create_pipeline_router(pipeline, *, prefix=, routes_override=, request_factory=, max_iterations=, with_health=, invocations=)` | FastAPI `APIRouter` for a typed `Application` (or a plain `Pipeline`): `POST /run` (body `seed_type`, response `answer_type`), `POST /stream` (SSE `progress`…`done`/`error`), `GET /health`; FastAPI derives validation/OpenAPI/`/docs` from the pipeline's models. `PipelineRoutes` overrides the paths. `invocations=` enables `Idempotency-Key` on `POST /run`: completed runs replay the stored response, a running key returns 409, a failed one is retried, a reused key with a different body returns 422; `/stream` rejects the header |
| `create_chat_app(chat, *, prefix="/api", routes=, traces=, contracts=True, dependencies=, validate=True)` | ready FastAPI app for a `Chat`: sessions, history, clear, SSE, contracts and traces. `ChatRoutes` can expose the DEVOPS-style `/chat`, `/chat/stream`, `/chat/history`, `/chat/clear` |
| `create_http_app(pipeline, *, title=, version=, prefix=, traces=, contracts=True, dependencies=, request_factory=, validate=True, gzip=True, invocations=)` | ready FastAPI app around an `Application` (or a plain `Pipeline`): pipeline router + contracts page + trace dashboard + error handlers; `validate=True` fails at startup on a broken contract; `dependencies=` applies to every router |
| `Workspace(prefix, app, *, chat=, workspace_id=, routes=, chat_routes=, dependencies=, request_factory=, chat_request_factory=, contracts=True)` · `AdminRoutes(prefix="/admin", *, dependencies=, username=, password=)` · `create_workspace_app(workspaces, *, traces=, admin=, …)` (`reactifact.web`) | mount several `Application`s in one FastAPI app: each gets `prefix + "/api"` for pipeline/chat and `prefix` for its scoped traces/contracts; all dashboards read one shared `TraceStore`/`PostgresStore`, filtered by `workspace_id`; `admin=` adds an unscoped `/admin/traces` dashboard and requires auth |
| `reactifact.web.sse(event, data, *, id=, retry=)` · `SSEEvent(event, data, id=, retry=)` | one SSE frame; `SSEEvent` is the transport-neutral dataclass a producer yields |
| `reactifact.web.sse_stream(events, *, heartbeat=15.0)` · `create_sse_response(events, *, heartbeat=, error_event=, done_event=, headers=, **kwargs)` | encode an `SSEEvent` stream with `: ping` keep-alives (a slow producer is not cancelled); the FastAPI `StreamingResponse` wrapper turns a producer crash into one `error` frame (`code`/`message`), ends with `done`, and treats a client disconnect as cancellation, not an error |

## Visualization (reactifact.viz + python -m reactifact)

| Symbol | Role |
| --- | --- |
| `blueprint(agents)` | static map of consumes/produces as Mermaid `flowchart` |
| `context_to_mermaid(context)` | live provenance graph of a context (artifacts + relations) |
| `trace_to_mermaid(trace)` | one run as a Mermaid `sequenceDiagram` |
| `python -m reactifact graph\|context\|trace` | CLI printing the diagrams to stdout |
| `reactifact new agent` / `new app` / `dev` / `doctor` | CLI: one-file minimal Pipeline / bundled FastAPI chat template / run an ASGI app with reload and contracts+traces URLs / check app settings and boundaries |
| `reactifact run` / `trace` | CLI: run a Pipeline and record `.reactifact/traces.db` by default (`--no-trace` skips), then render the latest trace without arguing the path |
| `reactifact daemon <pipeline> --seed func` | CLI: run a Pipeline on `--interval`; `--run-once`, `--max-ticks`, `--trace`/`--no-trace` |
| `trace_provenance_to_mermaid(trace, *, max_nodes=, max_edges=)` | a run's evidence graph (written artifacts + `patch.link` edges); long ids are shortened and the dashboard caps nodes/edges |

## Replay (reactifact.replay, §55)

| Symbol | Role |
| --- | --- |
| `ReplayLLM(recording, mode="record"\|"replay", inner=…)` | records every LLM call to JSONL, or replays them exactly; `ReplayMiss` on divergence |
| `RecordingToolRecorder` / `ReplayToolRecorder` | JSONL record/replay for tool calls (name + exact args + output/exception), covering direct `tool.execute` and `execute_tool`; `ReplayMiss` on an unrecorded call |
| `ReplayMiss` | a replaying call did not match the recording |
| `Runtime.replay_run(llm_recording=, tool_recording=, model=, save=False)` | temporarily installs the replay wrappers, runs a normal turn, restores resources; `save=False` detaches the session |
| `verify_run(build, *, recording=None, repeat=2)` | runs `build(resources) -> Context` `repeat` times under a recorded model **and** strict ids (`counter_ids`), returns a `ReproReport`; `ok` is False when the `context_hash` differs (real nondeterminism) |
| `counter_ids()` | a deterministic `id_factory` (`Model:0000`, `Model:0001`, …) for `RuntimeResources(id_factory=…)` — makes artifacts created without an explicit id reproducible |
| `replay_context(store, session_id, version=None)` | reconstructs a saved session's state at a commit |
| `replay_summary(context)` | compact state summary for the `replay` CLI — includes `dispatched_actions` / `pending_actions` / `failed_actions` (replay never re-sends them) |

## Branching (reactifact.context + reactifact.branching, §39-§40)

| Symbol | Role |
| --- | --- |
| `Context.branch(name="")` | forks an isolated copy; records the base snapshot for three-way merge |
| `Context.merge(other, message=…, policies=…)` | atomic three-way merge; `MergeConflict` on diverged artifacts unless a per-type `MergePolicy` resolves them |
| `MergeConflict` | raised when both sides changed an artifact differently since the fork |
| `MergePolicy` (`reactifact.branching`) | `(target_data, other_data) -> merged_data` callable passed per model type to `Context.merge`; default stays fail-loud |
| `BranchStore(KVBackend)` | persists branches as `branch:<session>:<name>` over a KV backend |
| `python -m reactifact branch …` | CLI: `list` / `save` / `merge` |

## Evaluation (reactifact.eval, §56)

| Symbol | Role |
| --- | --- |
| `run_suite(cases, metrics)` / `run_case(case, metrics)` | execute cases and score the final contexts |
| `EvalCase` / `EvalResult` / `EvalReport` / `Metric` | case/score/report structures (`overall()`, `aggregate()`, `passed()`, `render()`, `to_dict()`) |
| `core_metrics` | the four non-generative metrics (answer/provenance/evidence/claim) |
| `answer_coverage()` · `calculation_correctness(values=…)` · `source_coverage()` · `confidence_calibration()` | ground-truth factories (skip when `expected` is missing) |
| `Dataset` / `Example` | versioned examples (`from_file`/`from_list`, `.json`/`.jsonl`, content-hash `version`) |
| `evaluate(dataset, target, evaluators, *, extract=…, summary=…, max_concurrency=…, on_result=…)` / `aevaluate` | run a target over every example and score it; `target` returns a `Context`, `ScenarioResult`, outputs mapping or `RunResult`; `on_result(result)` streams each scored `EvalResult` (completion order when concurrent) |
| `ResultCallback` | `Callable[[EvalResult], None]` type alias for the `on_result` progress hook |
| `from_metric(name, metric_fn)` | wrap a scoring metric into an `Evaluator` |
| `trajectory_match(mode, *, steps=…, reference_key=…)` | match a run's path (`strict`/`unordered`/`subset`/`superset`) over `agents`/`events`/`reads`/`writes` |
| `llm_judge(llm, *, instructions, …)` · `judge_correctness` · `judge_relevance` · `judge_faithfulness` | LLM-as-judge evaluators (`continuous`/`choices`/`include_reference`) |
| `summary_pass_rate(threshold)` / `summary_mean(key)` · `assert_eval(report, …)` | suite-level aggregators and the CI gate |
| `OnlineEvaluator(store, config, metrics=, on_report=)` · `online_evaluate(store, config, metrics=)` · `OnlineEvalConfig` | score live runs sampled from a `TraceStore`; `run_once()` / `run_forever(interval)` |
| `trace_source()` · `context_source(run_fn)` · `output_present(key)` · `no_errors()` | what to score from a run: the trace itself, a rehydrated `Context`, its outputs, its spans |
| `create_online_eval_router(evaluator)` | FastAPI router: `POST /api/evals/run`, `GET /api/evals/report`, `GET /api/evals/summary` |
| `python -m reactifact eval <traces.db>` | CLI: online-evaluate runs (tags the results, `--evaluators trace\|judge\|all`) |
| `python -m reactifact check <pipeline>` | CLI gate: contracts + `@scenario` modules + a `Dataset` eval (`--scenarios`, `--evals`, `--gate`, `--overall`) |

## Structured output

| Symbol | Role |
| --- | --- |
| `structured_llm(llm, schema, *, system, user, attempts=…, validate=…, repair=…, prompt_hash=…, on_error=…)` / `llm.structured(...)` | one structured call; `None` on honest failure; `validate(model)->bool` adds a domain-rule check retried like a parse failure, `repair(invalid_or_None, last_reply)->str` supplies the retry instruction; `on_error(reason, exc)` (`"no_provider"`\|`"provider_error"`\|`"parse_error"`\|`"validation_error"`) to distinguish *why*, without changing the `None` contract |
| `json_schema_llm(llm, json_schema, *, user, validate=…, repair=…, …)` / `llm.structured_json(...)` | structured output against your own JSON Schema (dict or JSON string), returns a plain `dict`; same `validate`/`repair` retry hooks as `structured_llm` |
| `StructuredLLM(schema, *, system=…, attempts=…, on_error=…)` | reusable instance; `.call(llm, user)` |
| `llm_reply(llm, *, system, user, attempts=…, on_error=…)` / `llm.reply(...)` | plain-text completion → `str` or `None` (single-text schema under the hood) |
| `parse_structured` | lenient JSON→model parser used internally |

## Prompts (reactifact.prompts, §68)

| Symbol | Role |
| --- | --- |
| `PromptTemplate(template, *, defaults=…)` | strict `{var}` rendering: declared `variables`/`required_variables`, `KeyError` on missing vars, model-attribute fields (`{question.text}`), `.partial(**defaults)` for variants; **identifier-shaped placeholders only** — a literal JSON `{"name": …}` / `{}` in the prompt is left verbatim, no escaping. To put a placeholder inside a JSON object, double the object's outer braces: `{{"answer": "{answer}"}}`. Unknown `!conversions` and nested format specs are rejected; `.hash` covers the template and its defaults |
| `MessagesPrompt([(role, template), …], *, defaults=…)` | renders a chat sequence to `list[Message]`; rows may be strings or reusable `PromptTemplate`s, `defaults` is shared fallback (row defaults win); `.hash` covers all rows and their defaults |
| `PromptSequence([part, …], *, separator="\n\n", defaults=…)` | composes several string/`PromptTemplate` sections into one text; empty sections are skipped, `.required_variables`/`.hash` cover the ordered parts and separator |
| `PromptPair(system, user, *, defaults=…)` | reusable system/user pair (strings, `PromptTemplate` or `PromptSequence`); `.render(...)` returns `RenderedPrompt` with `.system`/`.user`/`.prompt_hash`, `.as_kwargs()` feeds `structured_llm`/`llm_reply` |

## Sources (reactifact.sources)

| Symbol | Role |
| --- | --- |
| `Source` | ABC: `asearch(query, limit)` → list[SourceRef] |
| `SourceRef` | the shared atomic search result (ranked, scoped, stable id) |
| `FileSystemSource` | keyword search over local files |
| `CSVSource` | deterministic catalog/table search |
| `WebSource` | discovery + lazy remote document resolution |

## Providers (reactifact.providers)

Every provider lazily creates its `httpx.AsyncClient` and **rebinds it to the
current event loop**, so one provider instance stays usable across repeated
`asyncio.run(...)` and per-test loops (no `RuntimeError: Event loop is closed`);
`aclose()` closes the client for the running loop. The same applies to
`WebSource` and the OTLP/Langfuse sinks.

| Symbol | Role |
| --- | --- |
| `LLMProvider`, `EmbeddingProvider` | the two contracts the core talks to; `LLMProvider` adds default `structured`/`structured_json`/`reply`/`chat` methods (they call `complete`, so tracing/budget still apply), and `EmbeddingProvider` adds `embed_one` |
| `ImageProvider`, `SpeechProvider`, `TranscriberProvider`, `VideoProvider` | media contracts |
| `OpenAICompatProvider`, `OpenAICompatEmbedder` + vendor factories (`openai_llm`, `anthropic_llm`, `deepseek_llm`, `groq_llm`, `mistral_llm`, `openrouter_llm`, `gemini_llm`, `ollama_llm`, `azure_llm`, …) | 20+ chat/embedder backends, all `retry_attempts=3` and `retry_backoff=0.5` by default (408/429/5xx/transport errors, jittered exponential backoff, `Retry-After` capped at 60 s — never on non-retryable 4xx); streams retry only before the first chunk |
| `PacedLLM`, `PacedEmbedder` (`reactifact.providers`) | transparent wrappers that space call starts by `min_interval` (seconds; `0` disables); applied by `LLMSpec`/`EmbeddingSpec(min_interval=...)`, usable with any provider |
| `openrouter_embedder`, `openrouter_speech`, `groq_transcriber`, `together_embedder`, `fireworks_embedder`, `qwen_embedder`, `nvidia_embedder` | embeddings/TTS/STT for vendors whose non-chat endpoints are confirmed OpenAI-compatible (see [providers](providers.md)) |
| `LLMSpec(...)` | canonical settings-shaped chat profile: `provider`/`model`/`base_url`/`api_key`/`api_key_env`/`proxy`/`timeout`/`max_tokens`/`retry_attempts`/`retry_backoff`/`min_interval`; `from_mapping(settings, prefix=...)` also accepts `model_name`, `api_token` and `api_token_env` aliases; `from_env(prefix=...)`, `build()` (returns `None` + `on_error`), `build_required()` (raises `ProviderConfigError` with `.reason`), `describe()` (credential-free); provider is inferred from the base URL when omitted; a positive `min_interval` wraps the result in `PacedLLM` |
| `EmbeddingSpec(...)` | settings-shaped embedding profile: `openai`/`mistral`/`openrouter`/`together`/`fireworks`/`qwen`/`nvidia` or `custom`; same `from_mapping`/`from_env`/`build`/`build_required`/`describe` contract as `LLMSpec` (including the aliases and `retry_backoff`/`min_interval`), with optional provider inference from `base_url`; a positive `min_interval` wraps the result in `PacedEmbedder` |
| `Message`, `Role` | one chat message; `role` is a closed `Literal` + `Message.system/user/assistant/tool` factories |
| `LLMRequest` | one completion: `messages` + `temperature`/`max_tokens`/`response_format`/`stop`/`headers`/`extra` — `None` = provider default (call overrides provider, provider `None` = field omitted); `headers` are per-call HTTP headers and part of the `CachingLLM` key; `extra` carries provider-specific payload fields (`model` overrides the model) |
| `LLMResponse`, `LLMResponseChunk` | one completion result / one streamed chunk (`text`, optional `finish_reason` and `usage`) returned by a provider |
| `*_from_env(**overrides)` | low-level `.env`-driven wiring that returns `None` when unconfigured |
| `CachingLLM`, `KVCache` (`reactifact.cache`) | exact cache for `complete()` keyed by model/messages/options/headers/extra: a repeated request is answered without the provider (`cache=` to persist), a hit is not charged to the budget; not semantic, `stream()` uncached |
| `RouterLLM`, `retryable_only` (`reactifact.routing`) | provider failover: try providers in order, fall back on failure (`should_fallback=`/`on_fallback=`); `complete()` always, `stream()` only before the first chunk |
| `from_env(**overrides)` | demo shortcut, not a settings layer: `OPENROUTER_API_KEY` first, else `OPENAI_BASE_URL`, else `None`; use `LLMSpec` for apps |
| `FakeLLM`, `FakeEmbedder`, `ScriptedLLM`/`QueueLLM` | deterministic stand-ins for tests/demos; `ScriptedLLM(responses=[...], raw=True)` queues OpenAI bodies (including `tool_calls`) for multi-round loops |

## Recipes (reactifact.recipes)

| Symbol | Role |
| --- | --- |
| `llm_step(system, *, consumes, produces, prompt=, name=, attempts=2, temperature=, max_tokens=, provenance=)` | builds a real `Step` for one structured LLM call: typed input → `structured_llm` → typed output, stable `create_once_from` id, `derived_from` provenance, honest `None`; wire with `Pipeline.on(...)` |
| `find(inputs, Model)` / `find_all(inputs, Model)` / `correlation_id_of(artifact, field, owner=)` | typed lookup in a step's `inputs`; `correlation_id_of` pulls a loop key (or the artifact id for its owner type) |
| `search_sources(context, query, owner_id, …)` / `fan_out_sources(…, as_artifacts=False, effects=)` | `search_sources` is pure (ranked, scoped refs); `fan_out_sources` also writes create-or-refresh refs (`source_ref_id`) into the effect slot (or an explicit `effects=`) |
| `materialize_doc(context, ref, doc_factory=None, *, doc_type=, refresh=, on_error=, relation=, effects=)` | lazy ref → document with provenance; accepts an artifact, `SourceRef` or handle; `effects=` selects an explicit slot |
| `StatusMachine` / `StatusState` | deterministic artifact lifecycle: direct `StatusMachine(...)`, `from_funcs(...)` or subclass; key-scoped `next_status(state)` (`all`/`any`/`latest`), overridable `owner_key`, optional `select=`, `terminal`, `on_transition` |
| `EphemeralCleanup` / `PrefixedEphemeralCleanup` | id-based cleanup: `select=` defaults to `Select.on_create(artifact_type)`, `produces=()` and optional `deletes=`; `PrefixedEphemeralCleanup` derives ids from `scratch_prefixes` |
| `ScopedCleanup` | reacts to a terminal artifact and deletes scratch types in the same `scope`; declares `produces=()` and real `deletes=(...)` |
| `CleanupPlan` | one cleanup step for a hybrid of `scoped=(types...)` and `keyed=(ArtifactKey...)` scratch artifacts; declares the real `deletes=(...)` |
| `CleanupStep` | typed base for delete-only cleanup steps (`Step`) |
| `KeyedCleanup` | reacts to a terminal `ArtifactKey` and deletes scratch artifacts by their derived stable ids; declares `produces=()` and real `deletes=(...)` |
| `SeedRequest(identity_type, query_type, *, id, build=…, request_key=…, select=…)` | per-request value → artifact: `build(query, request)` or raw `request[request_key]`, `id` as string/`ArtifactKey`/callable; defaults to `Select.on_create(query_type)` |
| `TurnContext` / `TurnContextStep` / `TurnFacts` | one ready-to-consume artifact per user turn (query/turn id, current/previous query, bounded `history`, `previous_history`, digest, follow-up); `include_current=False` excludes the current message from `history`; `TurnContextStep[Payload, Assistant]` is generic over both the built payload and the previous assistant artifact; `build(facts: TurnFacts[Assistant])` maps a domain context without reading `Context`; `id_prefix=`/`id_of(facts)` customize the per-turn id, `cleanup(terminal, scope=...)` returns a `CleanupPlan`, `scratch=True` enables the uncleaned-scratch warning |
| `WindowSummarizer(message_type, artifact_type, summarize=…, build=…)` | periodic conversation-window checkpoints, idempotent by message count; `message_type` may be a sequence of types; `summarize(resources, history)`. Do not pair with `WindowPruner` (pruning stops the count-based cadence); use `RollingDigestSummarizer` when the raw window must be bounded |
| `WindowPruner(message_type, keep=…)` | deletes messages older than the window; standalone-useful; `message_type` may be a sequence of types. Do not pair with `WindowSummarizer`; use `RollingDigestSummarizer` for fold + prune |
| `RollingDigestSummarizer(..., select=…)` | fold + prune with an explicit wake/select contract; `summarize(resources, previous, stale)`; `select` supplies the input contract for a standalone step (or bind the step in a `Group`) |
| `Conversation` / `ConversationMessage` / `create_turn` / `transcript` | multi-turn conversation generic over a message model (yours, or the default `ConversationMessage`): append turns (`add`/`create_turn`/`add_effect`), render the thread to provider `Message`s (`turn_count` / `conversation_state` helpers) |
| `Transcript` / `MessageSpec` / `TranscriptEntry` | read-only view for apps with *separate* types per side (`MessageSpec(Question, "user")`, `MessageSpec(FinalResponse, "assistant", render=…)`): merges typed turns by role into one `Message` list (`messages` / `state`), and `entries()` returns the ordered `TranscriptEntry(spec, artifact)` pairs |
| `llm_summarizer(system=…)` | builds a `WindowSummarizer(summarize=…)` callback from a system prompt via `llm_reply` |
| `run_tool_loop(context, *, system=None, user=None, messages=None, tools, max_rounds=…, parallel=True, mandatory=…, max_observation_chars=…, redact_tool_outputs=False, redact_output=…, retry_tool_errors=False, tool_retry_attempts=2, tool_retry_delay=0.5, parse_calls=…, fallback=…, on_tool_calls=…, on_event=…)` | opt-in native tool-calling loop over `reactifact.tools.native`: bounded rounds, parallel tool execution, mandatory-tool nudging, forced final answer; honours the turn's `Budget` (`max_tool_calls`, `max_seconds`, token/cost) between rounds; caps tool observations (`max_observation_chars`), optionally redacts them via `resources.redactor` or the source-aware `redact_output(ctx, call, text)`, retries `ToolError(retryable=True)` when `retry_tool_errors=True`, accepts a prepared `messages=` transcript (or `system=`/`user=`), a `parse_calls` codec (e.g. textual DSML), a `fallback` for markup answers, an `on_tool_calls` round callback and an `on_event` streaming hook; returns `ToolLoopResult` (text, transcript, `ToolObservation`s, `stop_reason`/`error`) |
| `native_complete(source, *, messages, tools=…, temperature=, max_tokens=)` | one native tool-calling turn (OpenAI-compatible wire shape); `source` may be a `Context`, a `RuntimeResources`, an `LLMProvider` or `None`. Returns `None` on no provider/error; `run_tool_loop` wraps it for multiple rounds. Anthropic/Gemini native tool APIs are not mapped — use JSON `ToolUse` with them. |
| `looks_like_tool_markup(text)` / `parse_textual_tool_calls(text)` / `parse_tool_calls_with_textual(response)` | opt-in helpers for providers that emit DSML/Hermes/XML tool-call markup instead of native `tool_calls`; pass the last one as `run_tool_loop(parse_calls=…)` |
| `Approval` / `ApprovalIntent` / `ApprovalDecision` | typed yes/no answer; classifier result (`approve`/`reject`/`conditional`/`ambiguous` + confidence); durable decision with `allows(min_confidence=0.8)` and `policy_hash` |
| `ApprovalPolicy` | one object for the prompt and vocabulary: `threshold`, `system`, `instructions`, `examples`, phrase/marker tuples, optional `prompt_builder`; `prompt()` and `policy_hash` |
| `ApprovalFlow` | the ready step list hiding `InterpretApproval` + `ClarifyApproval`; pass `steps=[YourAction()]` and spread it: `Pipeline().on(PendingQuestion, Group(steps=[AskApproval(), *ApprovalFlow(steps=[Action()])], name="approval"))` |
| `classify_approval(llm, question, *, policy=…)` | typed answer → deterministic parser → `structured_llm` fallback; low confidence/conditions/errors become ambiguous, never approve |
| `InterpretApproval` / `ClarifyApproval` | steps: answered `PendingQuestion` → linked `ApprovalDecision`; ambiguous/conditional → one typed follow-up `PendingQuestion` (`Approval` schema) |

## Text & rollback helpers (reactifact.recipes)

| Symbol | Role |
| --- | --- |
| `keyword_score(text, query, *, stopwords=EN_STOPWORDS, use_stems=False)` | deterministic query-coverage scoring (English / Russian) |
| `stem_words(text)` / `stem(word)` | Russian-English token stemming without embedders |
| `EN_STOPWORDS` | the default English stop-word set |
| `changed_fields(old, new, *, ignore=())` | which fields actually changed (new `None` = not a change) |
| `earliest_stage(changed, *, field_stages, order)` | the first stage a change affects (change → rebuild) |
| `downstream_fields(target, *, field_stages, order)` | fields to reset when rebuilding from a stage |

## Sessions, checkpoints, tracing

| Symbol | Role |
| --- | --- |
| `Session`, `SessionView`, `SessionStore` | `SessionView` is the read-only test/diagnostic view returned by `Chat.session()`; `SessionStore` is durable per-chat working memory across requests; `SessionStore(backend, compact_every=N)` bounds the append-only log (roughly every N saves it rewrites the snapshot); `invocation_stale_after=` (default 600s) lets a crashed worker's `running` claim be reclaimed; `store.checkpoints(id)` lists history, `store.fork(id, new_id=…, at=…)` starts a new session from a checkpoint; `finish_invocation(key, record, claim_id=…)` writes a completion only for the current claim |
| `KVBackend`, `FileKVBackend`, `SQLiteKVBackend`, `PostgreSQLKVBackend` | key/value checkpoints backing sessions (`pg` extra for Postgres) — async-native: file I/O runs off-thread, SQLite/Postgres each hold one persistent connection (WAL + busy_timeout on SQLite) serialized by an `asyncio.Lock`; `set_if_absent(key, data)` is a native atomic create for memory/file/SQLite/Postgres (the default fallback is read-then-set); SQLite/Postgres also implement `AppendBackend` (snapshot + append-only commit log, so a save writes only new commits) |
| `CheckpointBackend`, `FileBackend`, `SQLiteBackend` | full-context checkpoints |
| `Tracer`, `CompositeTracer`, `AgentSpan`, `AgentContract`, `RunTrace`, `Decision`, `LLMCall`, `OperationRun`, `StepRun`, `ToolRun`, `TraceStore`, `instrument_embedder`, `instrument_indexer` | tracing primitives (async sinks: `export`/`query`/`get`/`sessions`; `AgentSpan.started_at` powers the dashboard timeline; `AgentSpan.event_artifact_type`/`event_artifact_id` identify the triggering artifact, `AgentSpan.contract` carries the declared consumes/produces/tools/priority, `AgentSpan.produces` lists the step runs that ran, `AgentSpan.tools` lists `ToolRun`s, and `AgentSpan.operations` lists nested `OperationRun`s (`id`/`parent_id`/`depth`); `RunTrace.decisions` records guard/missing-input/stage/event-unmatched reasons (redacted); `RunTrace.scope` is the workspace; `RunTrace.invocation_id`/`invocation_scope`/`idempotency_key` tie a run to its invocation; `get(span_limit=…, span_offset=…)` pages a large run and reports `span_total`/`has_more_spans`/`trace_truncated`; both stores expose `delete_run`/`delete_session`, `scopes()`/`scope_stats()` and `prune(scope=…)`; `TraceStore` also supports `with`/`async with` and its `close()` is idempotent) |
| `TraceLimits` | write-time trace caps for `Tracer(..., limits=TraceLimits(max_spans=5000, max_refs_per_span=50, max_llm_calls_per_span=20, max_data_chars=None, max_decisions=1000))`; `max_data_chars=None` keeps trace text untruncated; dropped data marks the trace `trace_truncated` |
| `TraceColumn` | a configurable, artifact-derived table column for `create_trace_router(store, columns=[…])`: `label`, `field` (dotted path, list→first), `agent`, `type` (class or name), `direction` read/write/any, `index`, `scope` run/session, `default` |
| `Tag`, `TagAssignment`, `TraceAnnotator`, `TraceStoreProtocol` | reviewer annotations: a tag vocabulary (`Tag`) and per-run tags + notes (`TagAssignment`, `RunTrace.annotations`); stores expose `list_tags`/`tag_runs`/`untag_runs`/`rename_tag`/`set_tag_color`/`delete_tag` |
| `LangfuseTracer`, `OTLPTracer`, `PostgresStore` | external trace sinks — `OTLPTracer` is vendor-neutral (GenAI semconv, any OTLP/HTTP collector), `LangfuseTracer` targets Langfuse specifically, Postgres supports async read+write and the full annotation API; the dashboard (`create_trace_router`) accepts any `TraceStoreProtocol` (SQLite or Postgres) |
| `create_trace_router(store, *, scope=None, max_detail_spans=500, max_mermaid_spans=200, max_mermaid_nodes=120, max_mermaid_edges=240, max_concurrent_reads=2)` (`reactifact.tracing.web`) | FastAPI dashboard router: list/detail/sessions pages, tag facets + filtering, bulk tagging, tag-vocabulary management, URL-synced + saved views, sortable table, Tree/Timeline run view, in-trace search, raw JSON, JSON export; `scope=` binds the router to one workspace (list/export/sessions filter; detail/children/tags/diagram/delete return 404 for foreign ids), while `None` is the unscoped admin view; detail/diagram are bounded and lazy, `DELETE /api/traces/{id}` / `DELETE /api/sessions/{id}` remove runs/sessions; pages are prefix-aware (work under `include_router(prefix=…)` / ASGI `root_path`) |
| `Metrics`, `MetricsTracer`, `create_metrics_router` (`reactifact.metrics`) | dependency-free Prometheus metrics: counters/histograms (`runs_total`, `agent_runs_total`, `llm_calls_total`, `llm_tokens_total`, `llm_cost_total`, `artifacts_written_total`, `relations_total`, latencies…) filled from the tracer hook; `render()` emits the text exposition, `create_metrics_router` serves `GET /metrics`. `RuntimeResources(metrics=…)` exposes the same sink to steps (defaults to a no-op) |

## Trust & safety (reactifact.guardrails / reactifact.authz / reactifact.quota, §57)

| Symbol | Role |
| --- | --- |
| `GuardrailPolicy` · `PIIGuardrail` · `InjectionGuardrail` · `DenyListGuardrail` · `SizeGuardrail` · `PatternGuardrail` · `GuardrailViolation` | artifact-boundary checks on agent-produced data; `on_violation="block"|"flag"`, PII redaction via any `Redactor` |
| `Principal` · `PermissionPolicy` · `Access` · `AuthorizationError` | capability-based authz on `run` / `create` / `update` / `delete` / `execute`; inject `access: Access` and use `access.can(...)`/`access.require(...)` without receiving the whole `RuntimeResources` |
| `Quota` · `QuotaTracker` · `QuotaLLM` · `QuotaExceeded` | cross-turn per-principal token/cost/call limits (`RunOutcome.QUOTA_EXCEEDED`) |
| `RuntimeResources(principal=, authorizer=, guardrails=, quota=)` · `resources.authorize`/`require_authorized`/`access`/`quota_key` | opt-in wiring; off by default |

## Testing (reactifact.testing, §56)

| Symbol | Role |
| --- | --- |
| `ScenarioLab(application)`, `Scenario` | scenario harness over an `Application`: seed artifacts, run the app, assert (artifacts/tools/path/relations/llm/errors/events), `mode=` live/record/replay, `on_event=` streams `ScenarioEvent`s (agent/tool errors) while the run is in progress. Fault **and stub** injection: `fail`/`stub_tool` (tools) and `fail_resource`/`stub_resource` (any resource by string name or typed `Type`/`ResourceKey`), each with `times`/`when`/`delay`; `stub_resource` supports `returns`/`side_effect`. `run_sync`/`turn_sync` mirror the async API for plain tests |
| `ScenarioResult`, `Scenario` assertion groups | `result.artifacts(Type)` (`.linked(relation, Type)` for provenance), `result.relations` (`has`/`none`/`count`/`outgoing`/`incoming`), `result.tools`, `result.path`, `result.llm`, `result.errors`, `result.events`. `result.explain()` dumps the whole run |
| `ScenarioReport`, `ScenarioResult.report`, `Scenario.report` | token/latency/tool/operation totals for a turn (or aggregated over a multi-turn scenario): `llm_calls`, `tool_calls`, `operations`/`embedding_calls`/`index_calls`/`retrieval_calls`, `prompt_tokens`/`completion_tokens`/`total_tokens`, `spans`, `agents`, `errors`, `outcomes`, with `to_dict()` and `render()`. `result.llm` exposes `prompt_tokens`/`completion_tokens`/`tokens`; `result.operations` asserts on recorded embedding/index/retrieval calls |
| `current_result()` | the most recent `ScenarioResult` this task produced — so tooling (the CLI) can show the run state when a later assertion fails |
| `capture(context, *, trace=…)`, `assert_golden(context, golden, *, trace=…)`, `assert_golden_file(context, path, *, trace=…, update=…)` | freeze/compare a `GoldenRun`; the file variant **seeds** the snapshot when it is missing (or `update`/`$REACTIFACT_GOLDEN_UPDATE`), and `ScenarioResult.assert_golden(path)`/`Scenario.assert_golden(path)` wrap it |
| `replay_resources(recording, *, base=…)` | a `RuntimeResources` whose llm replays a recording — an offline regression on a real run |
| `reactifact.testing.pytest_plugin` | opt-in pytest plugin (`pytest_plugins = ["reactifact.testing.pytest_plugin"]`): runs `async def` scenarios without pytest-asyncio, maps `ScenarioSkip` to a skip, adds a `scenario_lab(application)` factory fixture |

## MCP (reactifact.mcp, `mcp` extra)

| Symbol | Role |
| --- | --- |
| `mcp_stdio_tools(command, args)`, `mcp_http_tools(url)` | connect to an MCP server, yield its tools as `list[Tool]` |
| `mcp_tools(session)`, `MCPTool` | wrap tools off an existing `mcp.ClientSession` |
| `oauth_client_credentials(server_url, client_id=, client_secret=, issuer=)`, `InMemoryTokenStorage` | `auth=` value for `mcp_http_tools` — OAuth's `client_credentials` grant (machine-to-machine, no browser/human consent) |
| `create_mcp_server(tools, context=...)` | expose `Tool`s (and, with `context=`, a `Context`'s artifacts) as an `mcp.server.mcpserver.MCPServer` |