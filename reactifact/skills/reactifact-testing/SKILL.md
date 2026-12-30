---
name: reactifact-testing
description: Test reactifact flows deterministically with ScenarioLab, provenance assertions, golden snapshots, fault injection, record/replay and the pytest plugin. Use whenever the user wants to test, assert on, debug, or stabilise a reactifact run — checking which artifacts were produced, which tools ran, the node path, LLM usage, or errors — or when a reactifact test is flaky near an LLM or a tool. Not for output-quality scoring (`reactifact-eval`) or production tracing (`reactifact-observability`).
---

# Testing reactifact flows

reactifact tests assert on the **artifact graph a run produced**, not on a
returned value. `reactifact.testing.ScenarioLab` seeds artifacts, runs the
compiled `Flow`/`Application` to a fixpoint, and hands back a `ScenarioResult`
with chainable assertion groups. Because the runtime is deterministic and the
provider is injectable, the whole flow runs with no network.

## A scenario in one call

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


flow = Flow("answerer")
question = flow.input(Question)
out = flow.node(answer, inputs={"question": question}, name="answerer")
flow.output(out)
application = flow.compile(validate=False)

result = ScenarioLab(application).run_sync(Question(text="hi"))

result.artifacts(Answer).exists()          # an Answer was produced (returns its data)
result.path.contains("answerer")           # the node ran
result.path.exact_sequence("answerer")     # ... exactly once, in this order
result.tools.never_called("search")        # no tool was invoked
assert result.errors.count() == 0          # no node raised
```

Use `run(...)`/`turn(...)` (async) in async tests, `run_sync(...)`/
`turn_sync(...)` in plain pytest tests. A node's `Flow.node(..., name=...)` is
the name ScenarioLab records in `result.path` and traces.

For a `Chat` facade, `test_client()` is the short path — an isolated in-memory
session store plus traces:

```python
# not-run: illustrative — `chat` is your configured Chat
with chat.test_client() as client:
    reply = await client.invoke("hi", session_id="u1")
    assert reply["reply"]
    assert await client.history("u1")          # this client's sessions only
    assert client.traces is not None           # TraceStore(":memory:")
```

## Assertion groups on `ScenarioResult`

| Group | Answers |
| --- | --- |
| `result.artifacts(T)` | `.exists()`, `.count(n)`, `.matches(regex)`, `.equals(**fields)`, `.linked(rel, T)` |
| `result.path` | node path — `.contains`, `.sequence`, `.exact_sequence`, `.times` |
| `result.relations` | provenance edges — `.has(source=…, relation=…, target=…)`, `.none(...)` |
| `result.tools` | `.called(name)`, `.called_with(name, **args)`, `.called_times`, `.never_called` |
| `result.llm` | call/token counts — `.calls`, `.tokens`, `.max_calls(n)`, `.by_agent(name)` |
| `result.events` | progress messages from `context.announce()` — `.contains(regex, kind=…)` |
| `result.errors` | isolated node errors — `.none()`, `.count()`, `.expected(agent)` |

Every failure raises `AssertionFailure` with the observed data inlined, so the
pytest output is the debug report. `result.explain()` prints artifacts, the
relation graph, the node path, tool/LLM calls and errors as one string.

## Live events

`ScenarioLab(app, on_event=callback)` delivers live `ScenarioEvent`s while a run
is in progress: kinds `turn_start`, `agent_start`, `agent_end`, `agent_retry`,
`tool_end`, `turn_end`. `event.agent` is the executed node/group name; the
`agent_*` names mirror the observability vocabulary (`AgentSpan`, `RunEvent`),
not a second authoring primitive. `ScenarioLab` has only the `on_event=`
callback; `on_agent_start` and `on_agent_retry` are lower-level `Tracer` hooks.

## Faults and stubs

Queue one-shot faults for the next run — no monkeypatching:

```python
# not-run: illustrative — `application` wraps the flow under test
lab = ScenarioLab(application)
lab.fail("search", TimeoutError("boom"), times=1)     # tool raises once
lab.stub_tool("search", text="cached result")          # tool returns a canned value
lab.fail_resource("llm", ConnectionError("offline"))   # the LLM resource fails
lab.stub_resource("embedder", returns=[[0.0] * 8])     # any resource, stubbed
result = lab.run_sync(Question(text="hi"))
result.errors.count() == 1
```

Because reactifact isolates node errors (`isolate_errors=True` in the harness),
a crashed node shows up on `result.errors` instead of failing the test; assert
on it.

## Record and replay

`ScenarioLab(..., mode="record")` wraps the LLM in `ReplayLLM` and appends every
call to a JSONL recording; `mode="replay"` answers from it with no network and
raises `ReplayMiss` on divergence. `mode` can come from
`REACTIFACT_SCENARIO_MODE` via `mode_from_env()`. This is what makes an
LLM-in-the-loop test deterministic in CI.

## Trace-to-test regressions

Turn a finished `RunTrace` into a reusable `TraceScenario` with
`scenario_from_trace(trace)` (exported from `reactifact.testing`). It infers
seed artifacts from external reads (artifacts read but not written during the
run) and captures outcome, agents, tools, written artifact types and optional
request; if a seed was clipped in the trace, pass `seed=` explicitly or
extraction raises `ScenarioError`. For a committable production fixture filter
seeds with `include_seed_types=`/`exclude_seed_types=`, redact keys with
`redact_fields=("email", ...)` (recursive `"[redacted]"`), and cap long
strings with `max_string_chars=`. `TraceScenario.save()/load()` round-trip
JSON, and `await scenario.verify(lab)` reruns the seed (preserving recorded
artifact ids for stable context hashes/goldens) and fails with
`AssertionFailure` if outcome, tools, agents or `written_types` drift; pass
`golden="..."`/`update_golden=True` to assert/update a golden snapshot in the
same call. `ScenarioLab.from_trace(app, trace)` binds a fresh lab directly.
The trace dashboard's run page also offers **scenario** export via
`GET /api/traces/{id}/scenario`.

```bash
reactifact scenario --from-trace traces.db --run-id <id> --output scenario.json \
  --seed-type Question --redact-field email --max-string-chars 2000 \
  --request-json '{"tenant": "acme"}'
# or --dsn postgresql://... to read the trace from PostgresStore
```

## Golden snapshots

```
result.assert_golden("tests/golden/answerer.json")   # fingerprint: context hash + prompt hashes
```

A missing file (or `REACTIFACT_GOLDEN_UPDATE=1`) records the snapshot; later
drift fails. Use it to catch unintended changes to the whole run shape.

## pytest plugin and CLI

- `pytest_plugins = ["reactifact.testing.pytest_plugin"]` adds a `scenario_lab`
  factory fixture and runs `async def` scenario tests.
- `python -m reactifact scenario <module>` runs `@scenario`-decorated functions
  outside pytest, with a pytest-style failure report and the run state.
- `python -m reactifact check <flow> --scenarios <module>` runs the same
  scenarios together with contracts and an optional dataset eval, as one gate.

## Extraction calibration fixtures

`FixtureManifest`/`FixtureCase` (via `fixture_case`, `build_fixture_manifest`)
freeze fixture bytes by `input_sha256` and expected labels with separate
`authored_by`; `calibrate_extractor(manifest, fixtures, extractor,
seeds=[...])` returns a `CalibrationReport` with `manifest_sha256`, extractor
identity, `n`, `seeds`, passed/failed and false-negative/false-positive rates.
Pre-registration can be anchored with `FixtureAnchor` (`frozen_at`,
`published_ref`, `witnessed_by`); `scope` must name a falsifiable population
(vague values like `"all"` are rejected); `protocol_warnings()` and
`CalibrationReport.manifest_anchored`/`protocol_warnings` keep unanchored
manifests visibly unanchored, and `fixture_authored_by` stays separate from
`extractor_author`. Treat calibration as a measurement on that distribution
(selection bias remains), not a per-run correctness certificate.

## Where to look

- `docs/en/testing.md` for the full harness.
- `docs/en/replay.md` for record/replay and deterministic state replay.
- Score quality (not just structure) with the `reactifact-eval` skill.
