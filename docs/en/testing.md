# Testing agent flows

`reactifact.testing` is a behavioral harness: **seed artifacts, run the compiled
Flow, assert on what happened**. `ScenarioLab` works with `FakeLLM`/`ReplayLLM`
and produces exact, deterministic traces for CI.

## A scenario

```python
from pydantic import BaseModel
from reactifact import Flow
from reactifact.testing import ScenarioLab


class Question(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


async def answer(question: Question) -> Answer:
    return Answer(text=question.text.upper())


flow = Flow("qa")
question = flow.input(Question)
out = flow.node(answer, inputs={"question": question}, name="answer")
flow.output(out)
app = flow.compile(validate=False)

lab = ScenarioLab(app)
result = lab.run_sync(Question(text="what's the refund policy?"))

result.artifacts(Answer).exists()
result.artifacts(Answer).contains("REFUND")
result.path.contains("answer")
result.path.exact_sequence("answer")
result.errors.none()
```

A fresh `Context`/runtime is built on every `run()`, so queued faults or tool
recorders never leak between runs. `run(...)`/`turn(...)` are async;
`run_sync(...)`/`turn_sync(...)` are aliases for plain pytest tests.

`ScriptedLLM`/`QueueLLM` script provider responses (JSON or raw OpenAI bodies):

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

## Assertion groups

| Group | What it checks |
| --- | --- |
| `result.artifacts(T)` | `exists`, `none`, `count`, `contains`, `matches` (regex), `equals(**fields)`, `field_in`, `linked(relation, T)` |
| `result.relations` | provenance edges: `has`/`none`/`count`/`outgoing`/`incoming` |
| `result.tools` | tool calls: `called`, `never_called`, `called_times`, `called_with`, `called_any`, `call_order` |
| `result.path` | node execution path: `contains`, `not_contains`, `sequence`, `exact_sequence`, `any_of`, `times` |
| `result.llm` | `calls`, `prompt_tokens`, `completion_tokens`, `tokens`, `max_calls`, `max_tokens`, `by_agent` |
| `result.operations` | knowledge operations: `all`, `called`, `never_called`, `count`, `with_attr` |
| `result.errors` | isolated errors: `none`, `count`, `expected(agent)` |
| `result.events` | `context.announce()` events: `contains`, `messages`, `count`, `min_count` |

Failures raise `AssertionFailure` with observed data; `result.explain()` dumps
artifacts, relations, path, tool/LLM calls and errors.

### Live events

`ScenarioLab(app, on_event=callback)` receives `ScenarioEvent`s during the run:
`turn_start`, `agent_start`, `agent_end`, `agent_retry`, `tool_end`,
`turn_end`. `event.agent` is the executed Flow node/group name; errors are
available immediately while the run is in progress.

```python
# not-run: illustrative
from reactifact.testing import ScenarioEvent


def show(event: ScenarioEvent) -> None:
    if event.error:
        print(event.render())


lab = ScenarioLab(app, on_event=show)
```

### Provenance assertions

```python
answer = result.artifacts(Answer).exists()
result.artifacts(Answer).linked("supported_by", Evidence)
result.relations.has(source=answer.id, relation="supported_by")
result.relations.none(relation="contradicted_by")
```

## Multi-turn scenarios

`lab.scenario()` reuses one `Context` across `.turn()` calls:

```python
# not-run: illustrative
convo = lab.scenario()
await convo.turn(UserMsg(text="here are my requirements"))
await convo.turn(UserMsg(text="choose option 1"))
await convo.turn(UserMsg(text="approved"))
convo.path.contains("repair_flow")
```

## Faults and stubs

All queued faults/stubs are **one-shot** for the next `run()`/`.turn()`:

```python
# not-run: illustrative
lab.fail("search", ConnectionError("unreachable"), times=1)
lab.fail("kubectl", RuntimeError("boom"), when=lambda args: args["resource"] == "pods")
lab.fail("slow_tool", TimeoutError(), delay=5.0)
lab.stub_tool("search", text="canned result")
lab.fail_resource("llm", ConnectionError("model down"))
lab.fail_resource("embedder", RuntimeError("no vectors"), method="embed")
lab.stub_resource("catalog", returns={"sku": "A1"})
lab.stub_resource("catalog", side_effect=[{"sku": "A1"}, KeyError("missing")])
```

`stub_resource(side_effect=[...])` follows mock semantics: an Exception item is
raised, anything else returned. `when(args)`/`when(args, kwargs)` narrow faults;
`delay` sleeps first. Tool exceptions caught by a tool loop become observation
text, so check `result.tools.called("x")[0].error` as well as `result.errors`.

## Record / replay

`mode=` controls the LLM behind `resources.llm`:

- `"live"` — real provider;
- `"record"` — wrap and append calls to `recording_path`;
- `"replay"` — no network; divergence raises `ReplayMiss`.

```python
# not-run: illustrative
lab = ScenarioLab(
    app,
    mode=mode_from_env(),
    recording_path="scenarios/data/calls.jsonl",
)
```

`mode_from_env()` reads `$REACTIFACT_SCENARIO_MODE` (also set by
`reactifact scenario --mode ...`).

## Golden snapshots

Freeze a run fingerprint (`context_hash` + trace prompt hashes):

```python
# not-run: illustrative
result.assert_golden("scenarios/data/gpu.golden.json")
# later: REACTIFACT_GOLDEN_UPDATE=1 pytest   # rewrite after intended change
```

A missing file or `update=True`/`REACTIFACT_GOLDEN_UPDATE=1` writes the snapshot.

## Trace-to-test regressions

Turn a finished `RunTrace` into a reusable JSON scenario with
`scenario_from_trace(trace)`. It infers seed artifacts from external reads
(reads whose artifact was not written during the run) and captures the outcome,
executed agents, tool names, written artifact types and optional request
fields. If a seed payload was clipped by trace limits (its JSON ends with `…`),
extraction raises `ScenarioError` — pass `seed=` explicitly (a Pydantic model,
`Artifact`, or a sequence of them). For a committable production-trace fixture,
filter seeds with `include_seed_types=`/`exclude_seed_types=`, strip sensitive
keys with `redact_fields=("email", ...)` (replaced recursively with
`"[redacted]"`), and cap oversized string leaves with `max_string_chars=`
(appends `…[truncated]`):

```python
# not-run: illustrative
from reactifact.testing import ScenarioLab, TraceScenario, scenario_from_trace

scenario = scenario_from_trace(result.trace, seed=Question(text="hello"))
scenario.save("scenarios/question.json")

# later / in CI:
loaded = TraceScenario.load("scenarios/question.json")
verified = await loaded.verify(ScenarioLab(app))
assert verified.artifacts(Answer).exists().text == "..."

# or bind a fresh lab directly:
bound = ScenarioLab.from_trace(app, result.trace, seed=Question(text="hello"))
verified = await bound.verify()
```

`verify()` reruns the seed(s) — preserving recorded artifact ids so
`context_hash`/golden snapshots stay stable — and raises `AssertionFailure` if
the outcome, executed tools, agent set or `written_types` drift. Pass
`golden="tests/golden/run.json"` (and `update_golden=True` or
`REACTIFACT_GOLDEN_UPDATE=1`) to assert/update a golden snapshot in the same
call. Run detail in the trace dashboard exposes the same flow as a **scenario**
button (seed type checkboxes, redaction fields, max string chars) backed by
`GET /api/traces/{id}/scenario`. Export a scenario from the CLI too:

```bash
reactifact scenario --from-trace traces.db --run-id <id> --output scenario.json \
  --seed-type Question --redact-field email --max-string-chars 2000 \
  --request-json '{"tenant": "acme"}'
# or read a trace from Postgres with --dsn postgresql://...
```

## Extraction calibration fixtures

For extraction quality, `reactifact.testing` provides a calibration harness
separate from per-run receipts: `FixtureManifest`/`FixtureCase` freeze a list
of fixtures (id + `input_sha256` + expected label), `calibrate_extractor`
runs the extractor over them and returns a `CalibrationReport` with the
manifest hash, extractor identity, `n`, `seeds`, passed/failed counts and
false-negative/false-positive rates.

Pre-registration can be anchored with `FixtureAnchor` (`frozen_at`,
`published_ref` such as a release/commit/receipt URL, `witnessed_by`), and the
manifest scope should name a falsifiable population and its exclusions (vague
values like `"all"` are rejected). The framework records the anchor but cannot
prove it was published before outputs; `FixtureManifest.protocol_warnings()`
and `CalibrationReport.manifest_anchored`/`protocol_warnings` keep an
unanchored manifest visibly unanchored. Fixture authorship
(`FixtureManifest.authored_by`, surfaced as `CalibrationReport.fixture_authored_by`)
stays separate from `CalibrationReport.extractor_author`.

```python
# not-run: illustrative
from datetime import UTC, datetime

from reactifact.testing import (
    build_fixture_manifest, calibrate_extractor, fixture_case,
)

manifest = build_fixture_manifest(
    [
        fixture_case("refund-1", b"refund ORD-1042", expected="positive"),
        fixture_case("norefund-1", b"what is the weather?", expected="negative"),
    ],
    authored_by="fixture-author",
    scope="refund-intent; excludes non-USD requests",
    frozen_at=datetime(2026, 12, 26, 12, 0, tzinfo=UTC),
    published_ref="https://github.com/bzdvdn/reactifact/releases/tag/v0.46.0",
    witnessed_by="ci:release",
)
report = await calibrate_extractor(
    manifest,
    {"refund-1": b"refund ORD-1042", "norefund-1": b"what is the weather?"},
    my_extractor,
    extractor_author="team:extraction",
    seeds=[0, 1],
)
```

Keep fixture authorship separate from extractor authorship and publish the
manifest hash before looking at extractor output. The report is a measurement
on that fixture distribution, not a per-run certificate: the fixture selection
itself is a claim that hashing makes auditable, not representative.

## Debugging a run

`result.explain()` and `scenario.explain()` dump artifacts by type, relations,
path, tool/LLM calls and errors. `result.report` / `ScenarioReport` aggregates
tokens, latency, tool calls and operations.

## Verification inside a run

`reactifact.verify.Verify` applies eval's ground-truth-free metrics to a live
`Answer` generation, emits a stable `VerificationResult`, and on failure either
asks a human (`PendingQuestion(kind="approve")`) or emits `VerificationFailed`
for a regenerating node. See `tests/test_verify.py` for typed Flow wiring.

## Protocol conformance

Extension points are structural contracts (mostly protocols/ABCs), not
framework-owned base classes. `tests/test_protocol_conformance.py` covers minimal
implementations for `Source`, connectors, `LLMProvider`, `EmbeddingProvider`,
`Tool`, `Tracer`, KV/append backends, `Guardrail`, `Redactor`, `QuotaStore` and
schedulers.

## Running tests

```python
# tests/conftest.py
pytest_plugins = ["reactifact.testing.pytest_plugin"]
```

The plugin runs async scenarios without `pytest-asyncio`, maps `ScenarioSkip`
to skip, and provides a `scenario_lab` fixture. Outside pytest:

```bash
reactifact scenario examples.repair.scenarios
reactifact scenario examples.knowledge.scenarios --mode replay
reactifact scenario --from-trace traces.db --run-id <id> --output scenario.json
reactifact check my_app.flow:build_flow --scenarios examples.repair.scenarios
```

For quality scoring over a dataset (evidence quality, provenance grounding,
calculation correctness), see [Evaluation](eval.md).
