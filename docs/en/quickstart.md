# Quickstart — three real applications

This page takes you from a one-node `Flow` to three practical shapes: a typed
LLM step, a tool-calling agent, retrieval over your own docs, and a
session-persisted chat. Every active example can be reasoned about without
importing private runtime classes.

## Install and scaffold with uv

```bash
uv init my-agent && cd my-agent
uv add reactifact                 # core + CLI; FastAPI stays optional
uv run reactifact skills install  # teach your coding agent the model
```

Or start from the bundled templates (no web, no API key):

```bash
uvx reactifact new agent my-agent
cd my-agent && uv sync
uv run reactifact run main:flow "hello"
uv run reactifact trace
```

`run` writes `.reactifact/traces.db`; `trace` renders the latest run. The
bundled no-API-key demo is:

```bash
uv run reactifact demo            # ~3 seconds; --plain disables colour
uv run --with "reactifact[web]" reactifact demo --web
```

For a web app:

```bash
uv add "reactifact[web]"
uv run reactifact new app my-app
cd my-app && uv sync
cp .env.example .env
uv run reactifact dev
```

`reactifact dev` starts the app with reload and prints the app, `/contracts` and
`/traces` URLs. `reactifact new daemon` generates a scheduled runner instead.
Both scaffolds expose an importable `flow`/`flow` factory so `validate`,
`contracts` and `trace --wiring` inspect the same definition the app runs.

The daemon loop is also available as a library:

```python
# not-run: illustrative — flow/next_tick are from your app
import asyncio

from reactifact import RunConfig

app = flow.compile(config=RunConfig(traces=True))


async def serve() -> None:
    async with app:  # closes resources the app owns
        await app.daemon(
            seed_source=next_tick,   # sync/async: tick index -> seed | None
            interval=60,
        ).serve()


asyncio.run(serve())
```

## One definition: `Flow` + `Application`

`Flow` is both the authoring object and the definition. `flow.compile()` validates
the graph and returns an `Application` that owns resources, budget, tracing and
execution, building a fresh `Context` per run.

```python
from pydantic import BaseModel
from reactifact import Flow, RunConfig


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

app = flow.compile(config=RunConfig(traces=True))
result = app.run(Question(text="what is the Q2 variance?"))

answer_artifact = result.latest(Answer)
assert answer_artifact is not None
print(answer_artifact.data.text)
print(result.sources(answer_artifact))
print(result.hash)
```

Async variants are `arun(seed)` and `astream(seed)`; for a prepared context use
`run_context(ctx)` / `arun_context(ctx)` / `astream_context(ctx)` or
`app.runtime(ctx, ...)`. `result.context` stays available for branch/merge,
replay and tests.

Nodes can receive resources by type, and tests can override them without
rebuilding the flow:

```python
# not-run: illustrative — LLMProvider is configured on RuntimeResources
from reactifact import RuntimeResources
from reactifact.providers import LLMProvider


async def answer(question: Question, llm: LLMProvider) -> Answer:
    text = await llm.reply(user=question.text)
    return Answer(text=text or "")


resources = RuntimeResources(llm=default_llm)
app = flow.compile(config=RunConfig(resources=resources))
app.override(LLMProvider, FakeLLM())
```

For long-lived resources use a lifespan:

```python
# not-run: illustrative
from contextlib import asynccontextmanager
from reactifact import RunConfig


@asynccontextmanager
async def lifespan():
    yield build_resources()
    await close_resources()


async with flow.compile(config=RunConfig(lifespan=lifespan)) as app:
    result = await app.arun(Question(text="..."))
```

Tests get an in-memory trace store and isolated overrides:

```python
# not-run: illustrative — flow from above
client = flow.compile().test_client()
client.override(LLMProvider, FakeLLM())
result = client.run(Question(text="..."))
client.close()
```

## Chat in a few lines

`app.chat()` opens the typed chat facade: inputs/outputs come from the Flow,
sessions are persisted, streaming/history are ready.

```python
# not-run: illustrative — flow/question/answer from above
chat = flow.compile().chat(store="sessions.db")

reply = await chat.invoke("why is checkout down?", session_id="u1")
async for event in chat.stream("and now?", session_id="u1"):
    ...
```

`seed_factory(text, session_id, request)` supplies app metadata;
`per_turn(text, session_id, request)` is an async context manager for turn-scoped
vars/cleanup. `chat.router()` returns a FastAPI `APIRouter` (SSE + history), and
`chat.test_client()` is a copy with an in-memory store and traces. A pending
`PendingQuestion` is reported as `waiting: true`; with
`app.chat(..., resume_pending=True)` the next user message is its answer, so HITL
needs no separate endpoint. Runtime settings live in
`flow.compile(config=RunConfig(...))`, not on `Chat`.

For a sessionful HTTP app:

```python
# not-run: illustrative — chat from above
from reactifact.web import ChatRoutes

http_app = chat.http(
    routes=ChatRoutes(
        invoke="/chat",
        stream="/chat/stream",
        history="/chat/history",
        clear="/chat/clear",
        history_messages=True,
    )
)
```

`/docs`, `/api/contracts` and `/api/traces` are mounted too; `reactifact dev`
serves it.

## Small typed nodes

A Flow node is an ordinary sync or async callable. Annotate inputs and return
type; connect ports explicitly:

```python
from pydantic import BaseModel
from reactifact import Flow


class Question(BaseModel):
    text: str


class Evidence(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


def scout(question: Question) -> Evidence:
    return Evidence(text=f"about {question.text}")


def compose(question: Question, evidence: Evidence) -> Answer:
    return Answer(text=f"{question.text}: {evidence.text}")


flow = Flow("qa")
question = flow.input(Question)
evidence = flow.node(scout, inputs={"question": question}, name="scout")
out = flow.node(
    compose,
    inputs={"question": question.readonly(), "evidence": evidence},
    name="answer",
)
flow.output(out)
```

Return a model to create an artifact, `Artifact(..., id=...)` for a stable id,
`Linked(...)` for explicit provenance, `Updated(...)` for optimistic updates,
`Deleted(...)` to remove scratch artifacts, `Human[T]` for HITL, and `Outbox(...)`
for external side effects. For a known pattern use a builder from
`reactifact.recipes` (`llm_step`, `add_search_sources`, `add_materialize_doc`,
`add_turn_context`, `add_router`, …).

## One command: `check`

```bash
reactifact validate app.flow:build_flow --strict
reactifact contracts app.flow:build_flow --format table
reactifact graph app.flow:build_flow
reactifact check app.flow:build_flow --evals evals/qa.json --overall 0.8
reactifact dev app.flow:build_flow
```

The CLI accepts a `Flow`, a zero-argument factory (`module:build_flow`), or an
`Application`/compiled Flow.

## HTTP in one line

```python
# not-run: illustrative — app is a compiled Flow
http = app.http()            # /run, /stream, /docs, /contracts, /traces
```

## 0. A fast typed LLM step recipe

`llm_step` mounts one structured LLM call on a Flow — typed source port to typed
output port, stable output id and `derived_from` provenance by default:

```python
from pydantic import BaseModel
from reactifact import FakeLLM, Flow, RuntimeResources
from reactifact.recipes import llm_step


class Question(BaseModel):
    text: str


class Summary(BaseModel):
    text: str


flow = Flow("summarize")
question = flow.input(Question)
summary = llm_step(
    flow,
    source=question,
    output=Summary,
    system="Summarize in one sentence.",
    prompt=lambda q: q.text,
    name="summary",
)
flow.output(summary)

result = flow.run(
    Question(text="Reactifact stores typed artifacts."),
    resources=RuntimeResources(
        llm=FakeLLM('{"text": "Typed artifacts are stored."}')
    ),
)
assert result.latest(Summary) is not None
```

For a custom node body, take `context: Context` or an injected `LLMProvider` and
call `structured_llm` / `llm_reply` directly. For tools and HITL use
`create_tool_agent`.

## 1. A tool-calling agent (with human-in-the-loop)

```python
# not-run: illustrative — Question/Answer and tools are your app types
from reactifact import Flow, tool
from reactifact.recipes import create_tool_agent
from reactifact.tools.use import ToolAnswer


@tool
async def lookup(query: str) -> str:
    """Look up a fact in the knowledge base."""
    return f"fact:{query}"


async def build_answer(answer: ToolAnswer) -> Answer:
    return Answer(text=answer.text)


flow = Flow("agent")
question = flow.input(Question)
reply = create_tool_agent(
    flow,
    name="assistant",
    source=question,
    output=Answer,
    system="Use lookup before answering.",
    tools=[lookup],
    finish=build_answer,
    hitl=True,
    max_steps=4,
    max_asks=1,
)
flow.output(reply)
```

`hitl=True` allows clarifications (`PendingQuestion(kind="clarify")`) and approval
of `destructive=True` tools (`kind="approve"`). `hitl=False` uses a blocking
loop that never offers destructive tools. A custom tool loop inside a node can
use `reactifact.tools.ToolLoop` instead.

## 2. Retrieval over your own docs

Sources are a capability: `FileSystemSource`, `CSVSource`, `WebSource`, or
`IndexSource` over `reactifact.knowledge`. `add_search_sources` creates ranked,
idempotent `SourceRef` artifacts; `add_materialize_doc` resolves a ref lazily with
`materialized_from` provenance:

```python
from pydantic import BaseModel

from reactifact import Artifact, Context, Flow, RuntimeResources
from reactifact.recipes import add_materialize_doc, add_search_sources, keyword_score
from reactifact.sources import FileSystemSource


class Question(BaseModel):
    text: str


class Doc(BaseModel):
    text: str


class Answer(BaseModel):
    text: str
    sources: list[str] = []


flow = Flow("rag")
question = flow.input(Question)
refs = add_search_sources(flow, source=question, limit=3, name="search")
docs = add_materialize_doc(flow, source=refs, doc_type=Doc, name="resolve")


async def answer(context: Context, doc: Artifact[Doc]) -> Answer:
    sources = context.related(doc.id, "materialized_from")
    return Answer(
        text=doc.data.text.strip(),
        sources=[s.data.locator for s in sources],
    )


answers = flow.node(answer, inputs={"doc": docs}, name="answer")
flow.output(answers)
app = flow.compile(validate=False)


def main():
    resources = RuntimeResources(
        # dict key and source_id= must match — that's how a SourceRef
        # finds its way back to the source that produced it
        sources={
            "docs": FileSystemSource(
                "./docs", source_id="docs", scorer=keyword_score
            )
        },
    )
    ctx = Context(resources=resources)
    ctx.create(Question(text="what is your refunds policy?"))
    app.run_context(ctx)
    a = ctx.latest(Answer)
    print("answer:", a.data.text if a else None)
    print("sources:", a.data.sources if a else None)


main()
```

Two gotchas this skeleton avoids: pass `scorer=keyword_score` for stop-word-aware
matching, and make `source_id=` match the dict key in `resources.sources` so
`add_materialize_doc` can resolve a `SourceRef` back to its source.

**Full version**: `examples/knowledge` — file + CSV sources, evidence extraction,
claim verification, deterministic calculations, skills, and session chat.

### When the corpus needs ingestion

`FileSystemSource` is a stateless lexical source over `.md`/`.txt`. For a
maintained corpus (PDF/XLSX/PPTX/XML), incremental state, object stores and a
jobs page use `reactifact.knowledge`:

```bash
uv add "reactifact[knowledge,knowledge-office,knowledge-xml]"
reactifact knowledge sync myapp.knowledge:REGISTRY --source docs \
  --state var/knowledge/state.json --jobs-db var/knowledge/jobs.sqlite3
```

## 3. A session-persisted chat bot

Use `flow.compile().chat(store=...)` for sessions and streaming, or `Chat`
directly around a compiled Flow/Application. Memory policies are configured via
`ChatMemory` (`keep`, `summarize`, `compact_commits`); the low-level builders are
`add_window_pruner` / `add_rolling_digest_summarizer`.

```python
# not-run: illustrative
from reactifact import Chat, SessionStore
from reactifact.chat import ChatMemory
from reactifact.checkpoints import SQLiteKVBackend

store = SessionStore(SQLiteKVBackend("sessions.sqlite3"))
chat = Chat(
    pipeline=flow.compile(validate=False),
    reply=lambda ctx, msg_id: {"reply": latest_text(ctx)},
    store=store,
    memory=ChatMemory(message_type=Message, keep=40, compact_commits=100),
)

async with chat:
    reply = await chat.invoke("hello", session_id="u1")
    async for event in chat.stream("summarize the thread", session_id="u1"):
        ...
    await chat.session("u1")  # read-only .context / checkpoints
```

## Production shape: the FastAPI template

`reactifact new app my-app` gives settings-driven LLM/budget, auth, sessions,
SSE streaming, traces, `/contracts` and `reactifact dev`; `reactifact new daemon`
gives the scheduled runner. Both keep the graph in an importable module and the
runtime configuration in `RunConfig`.

## Where this leaves you

- For the mental model and design argument: [Concepts](concepts.md),
  [Why reactifact](why-reactifact.md).
- For patterns and recipes: [Patterns](patterns.md), [Recipes](recipes.md).
- For production concerns: [Observability](observability.md),
  [Durability](durability.md), [Testing](testing.md), [Evaluation](eval.md).
