# Testing agent pipelines

`reactifact.testing` is a behavioral harness for agent pipelines: **seed some
artifacts, run the agents, assert on what happened**. It is separate from
`pytest` on purpose — scenarios can run live, record a real model, or replay a
recording — but it plugs into `pytest` when you want it to.

```python
from reactifact import Application, RunConfig
from reactifact._pipeline import Pipeline
from reactifact.testing import ScenarioLab

pipeline = Pipeline(name="refunds")
pipeline.mount([my_agent])
app = Application(
    pipeline,
    config=RunConfig(resources=lambda: build_resources()),
    validate=False,
)
lab = ScenarioLab(app)
result = await lab.run(Question(text="what's the refund policy?"))

result.artifacts(Answer).exists()
result.artifacts(Answer).linked("supported_by", Evidence)
result.tools.called("search")
result.path.contains("answer")
result.llm.max_calls(3)
result.errors.none()
```

A fresh `Context`/`Runtime` is built on every `run()`, so a queued fault or the

For a multi-round native tool loop, script the provider instead of inventing a
new fake:

```python
# not-run: illustrative
from reactifact.testing import ScriptedLLM

llm = ScriptedLLM(
    [
        {"choices": [{"message": {"tool_calls": [...]}}]},
        {"choices": [{"message": {"content": "done"}}]},
    ],
    raw=True,
)
```

`QueueLLM` is the same class under a queue-flavoured name. Each `complete()`
consumes one response; an empty queue raises loudly instead of repeating the
last answer.
tool-call recorder can't leak between runs.

## Sync or async

`run()`/`turn()` are async; `run_sync()`/`turn_sync()` are the same thing for
plain (non-async) pytest tests:

```python
result = lab.run_sync(Seed(n=21))          # asyncio.run(lab.run(...))
```

## Running explicit agents

When a test already has a seeded `Context`, use `run_agents` instead of
building a `Pipeline` just to run it. It returns the `Runtime`, so the test can
inspect the context, outcome and run stats:

```python
from reactifact._group import Group
from reactifact.consume import Consume
from reactifact.testing import run_agents

agent = Group(answer_agent, on=Question)
runtime = run_agents(ctx, [agent], budget=Budget(max_runs=10))

assert ctx.latest(Answer).exists()
assert runtime.last_stats is not None
```

`arun_agents` is the async form. `Runtime` remains available as
`reactifact.runtime.Runtime` for full control.

## Assertion groups

Everything a scenario needs to assert is a property on `ScenarioResult`
(aggregated variants on `Scenario`):

| Group | What it checks |
| --- | --- |
| `result.artifacts(Type)` | fields on the latest/any artifact: `exists`, `none`, `count`, `contains`, `matches` (regex), `equals(**fields)`, `field_in`, and `linked(relation, Type)` for provenance |
| `result.relations` | the artifact graph's edges: `has`/`none`/`count` (any filter may be a wildcard), `outgoing`/`incoming` |
| `result.tools` | recorded tool calls: `called`, `never_called`, `called_times`, `called_with`, `called_any`, `call_order` |
| `result.path` | the agent execution path: `contains`, `not_contains`, `sequence`, `exact_sequence`, `any_of`, `times` |
| `result.llm` | call/token counts: `calls`, `prompt_tokens`, `completion_tokens`, `tokens`, `max_calls`, `max_tokens`, `by_agent` |
| `result.operations` | knowledge operations: `all`, `called(name, kind=…)`, `never_called`, `count(kind=…, name=…)`, `with_attr(key, value)` |
| `result.errors` | isolated agent errors (`isolate_errors=True`, the harness default): `none`, `count`, `expected(agent)` |
| `result.events` | `context.announce()` progress events: `contains`/`not_contains` (regex), `messages(kind=…)`, `count`, `min_count` |

Failures raise `AssertionFailure` with the observed data inlined, so a failing
test is debuggable from the pytest output alone.

### Watching a run live

An isolated agent error is recorded on the span and normally surfaces only in
`result.errors`/`result.explain()` after the turn. Pass `on_event=` to see it
while the run is still going:

```python
from reactifact.testing import ScenarioEvent

def show(event: ScenarioEvent) -> None:
    if event.error:
        print(event.render())

lab = ScenarioLab(app, on_event=show)
```

Events are `turn_start`, `agent_start`, `agent_end`, `agent_retry`, `tool_end`
and `turn_end`; `agent_end.error` and `tool_end.error` carry the failure
immediately. `on_event` is also accepted by `Scenario` (via
`lab.scenario()`), and exceptions raised inside the callback never break the
run.

Here `event.agent` is the name of the executed `Group` (`Group.name`), the same
value recorded on trace spans; the `agent_*` event kinds mirror the
observability vocabulary (`AgentSpan`, `RunEvent`), not a second authoring
primitive. `ScenarioLab` exposes only the `on_event=` callback — the hook names
`on_agent_start` / `on_agent_retry` belong to the lower-level `Tracer`
protocol.

The `reactifact scenario` CLI prints each scenario's result (and failure
traceback/state) as soon as that scenario finishes, and `--live` streams agent
starts/errors during the run; it defaults to on when stdout is a TTY.

### Provenance is an assertion, not a convention

The typed artifact graph is the reason to use reactifact, so the harness asserts
on it directly:

```python
answer = result.artifacts(Answer).exists()
evidence = result.artifacts(Answer).linked("supported_by", Evidence)
result.relations.has(source=answer.id, relation="supported_by")
result.relations.none(relation="contradicted_by")
```

## Multi-turn scenarios

`lab.scenario()` reuses one `Context` across `.turn()` calls, so a later turn
sees everything an earlier one produced — for flows that need more than one
round of input to reach the state under test:

```python
convo = lab.scenario()
await convo.turn(UserMsg(text="вот мои пожелания"))
await convo.turn(UserMsg(text="1"))          # pick design option 1
await convo.turn(UserMsg(text="да, согласен"))  # approve

convo.tools.called_times("estimate", 1)      # aggregated across every turn
convo.path.contains("repair_flow")
```

## Faults and stubs

Everything below is **one-shot**: queued on the lab, consumed by the next
`run()`/`.turn()`, never carried over.

```python
# make a tool raise (times=N: only the first N, then delegate)
lab.fail("search", ConnectionError("unreachable"), times=1)
lab.fail("kubectl", RuntimeError("boom"), when=lambda args: args["resource"] == "pods")
lab.fail("slow_tool", TimeoutError(), delay=5.0)   # slow-then-fail

# make a tool return a canned output instead of running
lab.stub_tool("search", text="canned result")

# the same for any non-tool resource — "llm", "embedder", a source id, a name
# set via resources.set(...), or a typed Type/ResourceKey
lab.fail_resource("llm", ConnectionError("model down"))
lab.fail_resource("embedder", RuntimeError("no vectors"), method="embed")
lab.stub_resource("catalog", returns={"sku": "A1"})
lab.stub_resource("catalog", side_effect=[{"sku": "A1"}, KeyError("missing")])
```

`stub_resource(side_effect=[…])` follows `unittest.mock` semantics: an item
that is an `Exception` is raised, anything else is returned. `when(args)` /
`when(args, kwargs)` narrow a fault to matching calls; `delay` sleeps first
(async resources yield; sync ones block).

Tool faults are one caveat: `ToolUse` catches a tool exception and hands the
model a `"Tool 'x' failed: …"` string, so an injected fault usually does **not**
abort the run — the agent sees it like a real transient failure and may retry.
`result.tools.called("x")[0].error` shows the failed call while
`result.errors.none()` can still pass.

## Record / replay

`mode=` controls the LLM behind `resources.llm`:

- `"live"` (default) — the real provider;
- `"record"` — wraps it, appending every call to `recording_path`;
- `"replay"` — no network; a call that diverges from the recording raises
  `ReplayMiss` instead of guessing (§59).

```python
lab = ScenarioLab(app,
                  mode=mode_from_env(),              # live/record/replay
                  recording_path="scenarios/data/calls.jsonl")
```

`mode_from_env()` reads `$REACTIFACT_SCENARIO_MODE`, which `reactifact scenario
--mode …` sets — so the same scenario runs live, records, or replays depending
only on how it was invoked.

## Golden snapshots

Freeze a run's fingerprint (`context_hash` + the trace's prompt hashes) and
fail when it drifts. A missing file — or `update=True` /
`$REACTIFACT_GOLDEN_UPDATE=1` — **writes** the snapshot instead of failing, so
the first run seeds it:

```python
result.assert_golden("scenarios/data/gpu.golden.json")
# later: REACTIFACT_GOLDEN_UPDATE=1 pytest   # rewrite after an intended change
```

Pair record/replay with golden for a fully offline regression on a real run.

## Debugging a run

`result.explain()` (and `scenario.explain()`) dumps everything the run produced
— artifacts by type, relations, path, tool/LLM calls, errors — for a failing
test's output or a quick `print()`:

```python
print(result.explain())
```

## Verification inside a run

`Verify` applies `reactifact.eval`'s ground-truth-free metrics to a *live*
`Answer`, in the generation that produced it (batch eval scores a finished
`Context` after the fact). Add it to the agent's `steps`; `Verify` declares its
own `VerificationResult`/`VerificationFailed`/`PendingQuestion` outputs, so it
needs no dummy `Step(...)` entries. Passing the model class makes it
self-scheduling:

```python
from reactifact import Context, RuntimeResources
from reactifact._group import Group
from reactifact.consume import Consume
from reactifact.verify import Verify

Answerer = Group(
    steps=[BuildAnswer(), Verify(Answer)],
    on=Question,
    name="answerer",
)

ctx = Context(resources=RuntimeResources(verification_threshold=0.8))
```

`Verify("Answer")` keeps the by-name mode for callers that do not import the
domain model; then the containing agent supplies `Answer`.
`Verify(threshold=...)` overrides the resource-wide bar;
`required_metrics=("provenance_grounded",)` fails regardless of the weighted
average; `on_fail="ask"` (default) raises a HITL
`PendingQuestion(kind="approve")`, while `on_fail="retry"` emits a
`VerificationFailed` marker for an agent that regenerates. `VerificationResult`
records `overall`, `metrics`, `skipped`, `required_failed` and
`answer_version`, and is linked to the answer with a `verifies` edge.

## Protocol conformance

Extension points are structural contracts, not framework-owned base classes
(except where noted). The suite's minimal custom implementations live in
`tests/test_protocol_conformance.py` and the focused test files; if a protocol
gains a required member, these fixtures fail before user code does.

| Protocol / surface | Minimal custom implementation / coverage |
| --- | --- |
| `Source` | `test_protocol_conformance.py` (subclass overriding `resolve` only; default `search`/`asearch`) |
| `Connector` / `ListingConnector` | `test_protocol_conformance.py` (`isinstance` + `has_listing`) |
| `LLMProvider` | `test_protocol_conformance.py` (`complete`, `stream`, default `structured`) |
| `EmbeddingProvider` | `test_protocol_conformance.py` (`embed`, default `embed_one`) |
| `Tool` | `test_protocol_conformance.py` (custom `Tool` subclass via `execute_tool`) |
| `Tracer` | `test_protocol_conformance.py` (lifecycle hooks) + `tests/test_tracing.py` |
| `KVBackend` / `AppendBackend` | `test_protocol_conformance.py` (sessions through both) + `tests/test_checkpoint.py` / `tests/test_session_append.py` |
| `Guardrail` | `test_protocol_conformance.py` + `tests/test_guardrails.py` |
| `Redactor` | `test_protocol_conformance.py` + `tests/test_redaction.py` |
| `QuotaStore` | `test_protocol_conformance.py` + `tests/test_quota.py` |
| `Scheduler` / custom async scheduler callable | `test_protocol_conformance.py` + `tests/test_scheduler.py` |

## Running tests

Under pytest, opt in to the plugin so `async def` scenarios run without
`pytest-asyncio` and `ScenarioSkip` becomes a skip:

```python
# tests/conftest.py
pytest_plugins = ["reactifact.testing.pytest_plugin"]
```

It also provides a `scenario_lab` factory fixture that defaults `mode=` to
`$REACTIFACT_SCENARIO_MODE`:

```python
def test_refund_policy(scenario_lab):
    lab = scenario_lab(app)
    result = lab.run_sync(Question(text="refund policy?"))
    result.artifacts(Answer).contains("14 days")
```

Outside pytest, register scenarios with `@scenario` and run them with the CLI —
useful for live/record runs a normal `pytest` session must not touch:

```bash
reactifact scenario examples.repair.scenarios
reactifact scenario examples.knowledge.scenarios --mode replay
reactifact check my_app.pipeline:pipeline --scenarios examples.repair.scenarios
```

A failure is reported pytest-style: a `FAILURES` section, the failing frame
from *your* code with its source line, the exception, and — when the scenario
ran a `ScenarioLab` — the run state (`result.explain()`), so you debug from the
terminal alone. `--no-state` omits the state dump.

For *scoring* a pipeline's output (evidence quality, provenance grounding,
calculation correctness) rather than asserting on behavior, see
[Evaluation](eval.md).
