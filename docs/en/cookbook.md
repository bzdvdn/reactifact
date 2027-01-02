# Cookbook

Short, task-first recipes. Each entry tells you what to run, what to copy and
where the full reference lives. All commands work offline unless an LLM provider
is configured.

## First Flow in 30 seconds

```bash
pip install reactifact
reactifact demo
reactifact new agent my-agent
cd my-agent && uv sync
uv run reactifact run main:flow "hello"
uv run reactifact trace
```

Then read [Quickstart](quickstart.md) and [Concepts](concepts.md). The smallest
typed Flow is:

```python
from pydantic import BaseModel
from reactifact import Flow


class Question(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


def answer(question: Question) -> Answer:
    return Answer(text=question.text.upper())


flow = Flow("qa")
question = flow.input(Question)
out = flow.node(answer, inputs={"question": question}, name="answer")
flow.output(out)
```

## Typed LLM step

Use `llm_step` / `structured_llm` when the model returns a schema and you want
a validated artifact; `FakeLLM` and `ReplayLLM` keep the flow testable without
a key. See [Quickstart §0](quickstart.md#0-a-fast-typed-llm-step-recipe) and
[Providers](providers.md).

## Tool-calling agent with approval

```bash
uv run python -m examples.support.web          # browser chat + /traces + /contracts
uv run python -m examples.support.main         # CLI walkthrough
```

The flow computes the refund in Python, waits on a typed approval question and
resumes the same run with the next chat turn. See
[Patterns](patterns.md), [Quickstart §1](quickstart.md#1-a-tool-calling-agent-with-human-in-the-loop)
and [`examples/support`](https://github.com/bzdvdn/reactifact/tree/master/examples/support).

## Retrieval over your docs

```bash
uv run python -m examples.knowledge_formats
```

For a small offline corpus, `add_search_sources` + `add_materialize_doc` gives
ranked source refs with citations; the full ingestion pipeline is
[Knowledge base](knowledge.md) and [Quickstart §2](quickstart.md#2-retrieval-over-your-own-docs).

## Trace → regression scenario

```bash
uv run python -m examples.tour.main --scene scenario
reactifact scenario --from-trace traces.db --run-id <run-id> --output scenario.json
```

`TraceScenario` extracts external seeds from a recorded trace, supports
`redact_fields` / `max_string_chars`, exports `written_types` and verifies a
fresh run against the recording. See [Testing](testing.md) and
[Replay](replay.md).

## Audit a computed answer

```bash
uv run python -m examples.fintech_audit.main --brief
uv run python -m examples.reliability_proof
```

`build_report` walks `supported_by` / `calculated_from` relations and emits a
Markdown/JSON receipt with `context_sha256`; a second run hashes identically.
See [Replay](replay.md), [Observability](observability.md) and the
[claim-to-test map](claims.md).

## Contracts, expectations and quarantine

```bash
uv run python -m examples.support.quarantine
uv run python -m examples.tour.main --scene quarantine
```

Attach `Expectation` to `flow.node(..., expectations=[...],
on_expectation_violation=ExpectationAction.QUARANTINE)`; review markers in
`/hitl?tab=quarantine`, `GET /api/quarantine` or `reactifact quarantine`.
See [Patterns §Quarantine](patterns.md#quarantine-and-taint) and
[Testing](testing.md).

## Fork a checkpoint and diff alternatives

```bash
uv run python -m examples.fork_and_diff
```

The example runs `draft -> review` once, forks at the checkpoint after `draft`
with two different `Style` artifacts, and structurally diffs the results. The
shared draft prefix is not executed again and no new model call is made for
it. See [Branching & merge](branching.md) and [Replay](replay.md).

## FastAPI + observability + Postgres

```python
from fastapi import FastAPI
from reactifact.web import create_observability_router

app = FastAPI()
app.include_router(
    create_observability_router(
        traces=trace_store,
        contracts=flow,
        metrics=metrics,
        prefix="/ops",
        dependencies=[Depends(auth)],
    )
)
```

Use `app.chat(...)`, `app.http()` or `create_observability_router`; see
[Observability](observability.md), [Chat](chat.md) and
[`examples/support/web.py`](https://github.com/bzdvdn/reactifact/blob/master/examples/support/web.py).

## Coming from LangGraph

`Command(goto)`, `Send`, interrupts, checkpoints and back-edges map to typed
unions, `flow.fanout`, `list[Artifact[T]]` / `map_reduce`, `Human` /
`PendingQuestion`, `Context` and `flow.stage(..., reopen=True)`. Read the
full mapping and tested snippets in [Control flow](control-flow.md).
