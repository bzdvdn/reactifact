# Upgrading an existing reactifact app

The current authoring API is the typed-port **`Flow`**. Older apps may still
have legacy `Pipeline`/group/step wiring; migrate one boundary at a time and
keep tests green at each step.

## Canonical replacements

| Old surface | Current replacement |
| --- | --- |
| imperative graph / `Pipeline` wiring | `Flow(name)`, `flow.input(Model)`, `flow.node(fn, inputs={...})`, `flow.output(port)` |
| old `Agent` / `ToolUseAgent` / `HITLToolAgent` | typed Flow nodes, `create_tool_agent`, or recipe builders |
| `@step` / `Step` / `Group` | plain sync or async node callables mounted with `flow.node(...)`; use `flow.join`/`flow.any_of`/`node.case` for fan-in and branching |
| `Pipeline.branch` | a node returning a union + `node.case(Model)` (or `add_router`) |
| `StatusMachine` | `add_status_transition(flow, source=..., next_status=...)` |
| `InterpretApproval` / `ClarifyApproval` / `ApprovalFlow` | `add_approval_interpreter`, `add_approval_clarifier`, `add_approval_gate` |
| `TurnContextStep` | `add_turn_context(flow, source=..., user_type=...)` |
| `WindowSummarizer` / `WindowPruner` / `RollingDigestSummarizer` | `add_window_summarizer`, `add_window_pruner`, `add_rolling_digest_summarizer` |
| `PlanExecute` / `ReflectionLoop` legacy wiring | config class + `add_plan_execute` / `add_reflection_loop` |
| `fan_out_sources` / `materialize_doc` effects helpers | `add_search_sources` / `add_materialize_doc` (pure `search_sources` remains) |
| `Pipeline` transport assembly | `flow.compile(config=RunConfig(...))` → `Application` |

## Migration checklist

1. **Model the artifacts first.** Keep your pydantic models; they are already
   the contract.
2. **Wrap each old step/group as a typed node.** Inputs become typed
   parameters (`T`, `Artifact[T]`, `list[T]`, `Context` if needed); returns
   become models/`Artifact`/`Linked`/`Updated`/`Deleted`/`Human`/`Outbox`.
3. **Replace edges with ports.** `on=...` becomes a bound `Port`;
   `Select.by_field`/lifecycle becomes port `.where`/`.updated`/`.changed`/
   `.debounce`; `Join` becomes `flow.join(..., key=...)`; exclusive branches
   become union returns + `node.case(Model)`.
4. **Replace recipe classes with builders.** See the table above.
5. **Compile and run.** `flow.compile(...)`, `flow.run(seed)`, or mount it in
   `Chat`; `.describe()`/`.wiring()` replace old pipeline inspection.
6. **Update tests.** Prefer `ScenarioLab(flow.compile(validate=False))` and
   assert on artifacts/provenance/path.

## Compatibility notes

Some internal runtime modules remain while the scheduler is being replaced.
Do not import private `_step`/`_group`/`_pipeline` modules in application code;
use `reactifact.Flow`, `reactifact.recipes` builders, and `reactifact.Context`.
