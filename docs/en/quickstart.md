# Quickstart — three real applications

The [front-page example](index.md) proves the idea (evidence → answer, no
graph wired between the two agents) in the smallest possible shape. This page
bridges the gap to something you'd actually build: three short, runnable
snippets — a tool-calling agent, retrieval over your own docs, and a
session-persisted chat bot — each pointing at the full, production-shaped
example it's trimmed from. Every snippet on this page was run to produce the
output shown; none of it is hypothetical.

## Install and scaffold with uv

```bash
uv init my-agent && cd my-agent
uv add reactifact                 # core + CLI; FastAPI stays optional
uv run reactifact skills install  # teach your coding agent the model
```

Upgrading from 0.39? The [0.40 migration guide](migration-0.40.md) covers the
removed compatibility aliases (`Agent`, `FromKey`, `Pipeline.add`, `agents=`)
before you port a real project.

Or start from the one-file agent template (no web, no API key):

```bash
uvx reactifact new agent my-agent
cd my-agent && uv sync
uv run reactifact run main:pipeline "hello"
uv run reactifact trace
```

`run` writes `.reactifact/traces.db`; `trace` renders the latest run. Use
`--no-trace` to skip it.

The fastest way to see the claim end to end — a computed figure, its
provenance, and a reproducible context hash, with no API key and no files —
is the bundled demo:

```bash
uv run reactifact demo            # ~3 seconds; --plain disables colour
uv run --with "reactifact[web]" reactifact demo --web  # + FastAPI/uvicorn
```

It is the same three-`@step` shape you'll write below, and the whole source is
[`reactifact/demo.py`](https://github.com/bzdvdn/reactifact/blob/master/reactifact/demo.py).
`--web` serves it locally and opens the browser; use `--no-open` in a terminal
you don't want to interrupt.

For a web app, either add the extra yourself or generate the template:

```bash
uv add "reactifact[web]"          # + FastAPI/uvicorn
uv run reactifact new app my-app  # or: uvx reactifact new app my-app
cd my-app && uv sync
cp .env.example .env
uv run reactifact dev
```

`reactifact dev` starts the app with reload and prints the three URLs worth
opening: the app, `/contracts` and `/traces` (when mounted). Pass
`app.main:create_app` explicitly or use `--open /contracts` to open the browser.

`reactifact new app` copies the bundled FastAPI template (auth, sessions, SSE,
traces, settings-driven budgets/LLM). The generated project owns its
`reactifact[web]` dependency; the core package never requires FastAPI.

`reactifact new daemon` generates a scheduled agent loop instead: settings-driven
LLM/budget, traces, graceful shutdown, and `APP_RUN_ONCE=true` for a one-shot
smoke run.

Both scaffolds expose a settings-independent module-level `pipeline`
(`app.agent.pipeline:pipeline`, `app.runner:pipeline`), so `validate`,
`contracts` and `trace --wiring` inspect the same definition the app
runs. The LLM profile is one explicit `APP_LLM_BASE_URL` /
`APP_LLM_MODEL` / `APP_LLM_API_KEY` triple; leaving base URL and model
empty keeps the app offline.

The loop is also available as a library:

```python
import asyncio

from reactifact import Application, RunConfig

app = pipeline.to_application(config=RunConfig(traces=True))


async def serve() -> None:
    async with app:  # closes the resources the app owns
        await app.daemon(
            seed_source=next_tick,   # sync/async: tick index -> seed | None
            interval=60,
        ).serve()


asyncio.run(serve())
# runtime settings (including tracing) live in RunConfig, not in Daemon
```

`reactifact daemon app.pipeline:pipeline --seed app.seeds:next_tick --interval 60`
runs the same thing from the CLI.

## Chat in a few lines

`Chat` is the typed chat facade: build the app and open
it with `app.chat()` — seed/answer types come from the pipeline, sessions are
persisted, and streaming/history are ready.

```python
from reactifact import Application
from reactifact._pipeline import Pipeline

pipeline = Pipeline(seed_type=Question, answer_type=Answer)
pipeline.on(Question, answer, name="answer")

app = pipeline.to_application()
chat = app.chat(store="sessions.db")

reply = await chat.invoke("why is checkout down?", session_id="u1")
async for event in chat.stream("and now?", session_id="u1"):
    ...
```

`seed_factory(text, session_id, request)` supplies app metadata (a category,
tenant, user); `per_turn(text, session_id, request)` is an async context manager
for turn-scoped context vars or resource cleanup. `chat.router()` returns a
ready FastAPI `APIRouter` (SSE + history), and `chat.test_client()` is a copy
with an in-memory store and traces. A pending `PendingQuestion` is reported as
`waiting: true`; with `app.chat(..., resume_pending=True)` the next user message is
its answer, so HITL needs no separate endpoint. Run settings shared with
`Application` (`resources`, `budget`, tracing, lifespan) go into
`pipeline.to_application(config=RunConfig(...))` (or `app.chat(config=...)`);
resources, including a per-turn factory, live in `RunConfig.resources` and are
not a separate `Chat` argument.

For a sessionful HTTP app, `chat.http()` adds the same paths as the DEVOPS-style
API:

```python
from reactifact.web import ChatRoutes

app = chat.http(
    routes=ChatRoutes(
        invoke="/chat",          # POST /api/chat
        stream="/chat/stream",   # POST /api/chat/stream
        history="/chat/history", # GET  /api/chat/history
        clear="/chat/clear",     # POST /api/chat/clear
        clear_method="POST",
        history_messages=True,
    )
)
```

`/docs`, `/api/contracts` and `/api/traces` are mounted too; `reactifact dev`
serves it.

## One definition: `Pipeline` + `Application`

`Pipeline` is both the authoring object and the definition — agents (including a `Pipeline.branch` case set) and seed/answer models.
`Application` owns resources, budget, tracing and execution, and builds a fresh
`Context` per run. Get one with `pipeline.to_application()`; it validates the contract and
exposes the definition as `app.pipeline`.

```python
from reactifact import RunConfig, Application
from reactifact._pipeline import Pipeline

pipeline = Pipeline(seed_type=Question, answer_type=Answer)
pipeline.on(Question, answer, name="answer")

app = pipeline.to_application()
result = app.run(Question(text="what is the Q2 variance?"))

print(result.latest(Answer).data.text)
print(result.sources(result.latest(Answer)))
print(result.hash)
```

Async variants are `arun(seed)` and `astream(seed)`; for a prepared context use
`run_context(ctx)` / `arun_context(ctx)` / `astream_context(ctx)`, or
`app.runtime(ctx, ...)` when you need the engine itself. The low-level `Context`
is still on `result.context` for branch/merge, replay and tests.

Steps can also receive resources by type, and tests can override them without
rebuilding the pipeline:

```python
from reactifact import Application, RunConfig, RuntimeResources
@step()
def answer(question: Question, llm: LLMProvider) -> Answer: ...

pipeline = Pipeline()
pipeline.on(Question, answer, name="answer")
app = pipeline.to_application(config=RunConfig(resources=RuntimeResources(llm=default_llm)))
app.override(LLMProvider, FakeLLM())
```

For long-lived resources (HTTP clients, indexes) use a lifespan, like FastAPI:

```python
from reactifact import Application
@asynccontextmanager
async def lifespan():
    yield build_resources()
    await close_resources()

async with pipeline.to_application(config=RunConfig(lifespan=lifespan)) as app:
    result = await app.arun(Question(text="..."))
```

Tests get an in-memory trace store and isolated overrides:

```python
from reactifact import Application
client = pipeline.to_application().test_client()
client.override(LLMProvider, FakeLLM())
result = client.run(Question(text="..."))
assert asyncio.run(client.traces.query())["total"] >= 1
client.close()
```

## Ordered stages

A `Pipeline` is reactive: any agent whose inputs are ready runs. When the flow
must be genuinely sequential, `Pipeline` puts a quiescence barrier
between stages — agents inside a stage stay reactive, and the next stage starts
only when the current one settles:

```python
from reactifact import Application
from reactifact._group import Group
from reactifact._pipeline import Stage, Pipeline

pipeline = Pipeline(seed_type=Question, answer_type=Answer)
with pipeline.stage("collect"):
    pipeline.on(Question, collect, name="collect")
with pipeline.stage("answer"):
    pipeline.on(Evidence, answer, name="answer")
app = pipeline.to_application()
result = app.run(Question(text="..."))
```

`Stage(reopen=True)` lets a later event re-enter an earlier stage; the turn
strategy is derived from the declared stages and shared by `Chat` and `Daemon`.

## Small steps: `@step`

For one function, the decorator is the shortest path. Typed parameters are the
function's needs; the return annotation is its `produces`:

```python
from pydantic import BaseModel
from reactifact._step import step


class Route(BaseModel):
    kind: str


@step
async def classify(question: Question) -> Route:
    return Route(kind="billing" if "invoice" in question.text else "general")
```

`classify` is a `Step`. A `Group` owns the wake contract; when it needs a
specific `Consume` (`by_field`, `debounce`, an approval event, …), mount the
step with an explicit agent:

```python
from reactifact._group import Group
from reactifact.consume import Consume

AnswerFlow = Group(
    steps=[Scout(), Answerer()],
    on=[Question, Select[Evidence].debounce()],
    name="answer",
)
```

## One command: `check`

`reactifact check` runs the quality loop over a `Pipeline`: static contracts,
registered scenarios and a dataset evaluation, then exits non-zero if any stage
fails.

```bash
uv run reactifact check app.pipeline:pipeline \
  --scenarios app.scenarios \
  --evals evals/qa.json \
  --overall 0.8
```

It prints one line per stage and a final `check: PASSED`/`FAILED` gate; use
`--gate KEY=VALUE` for a metric-specific bar. `reactifact dev` is the server
counterpart: it starts the app and points at `/contracts` and `/traces`.

## HTTP in one line

The web adapter is optional; when you need HTTP, it comes from the same typed
pipeline:

```python
from reactifact import Application
pipeline = Pipeline(seed_type=Question, answer_type=Answer)
pipeline.on(Question, answer, name="answer")

app = pipeline.to_application(config=RunConfig(traces=True))
http = app.http()
```

Pass `invocations=SessionStore(SQLiteKVBackend("kv.db"))` to `app.http()`
to honour an `Idempotency-Key` header on `/run`: a completed key replays the
stored response, a running one gets `409`, a failed one may be retried.

`reactifact dev main:app` then serves `POST /run`, `POST /stream`, `/health`,
interactive `/docs` (OpenAPI generated from `Question`/`Answer`), `/contracts`
and `/traces`. Every response carries `X-Request-ID`; `/run` adds
`X-Reactifact-Run-Id`, and domain errors use
`{"error": {"code", "message", "request_id", "trace_id"}}`. To mount it in an
existing app, use `app.include_router(app.router(prefix="/agent"))`.

## 0. A fast typed LLM step recipe

Most first agents are one structured LLM call, retrieval, tools, or chat. The
recommended on-ramp is a small recipe over the same `Pipeline` primitives — no
second facade, no hidden `Context`:

```python
from pydantic import BaseModel
from reactifact import Application, RunConfig, RuntimeResources
from reactifact._pipeline import Pipeline
from reactifact.recipes import llm_step


class Question(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


pipeline = Pipeline(seed_type=Question, answer_type=Answer, name="qa")
pipeline.on(
    Question,
    llm_step(
        "Answer in one short sentence.",
        consumes=Question,
        produces=Answer,
        prompt=lambda q: q.text,      # omitted -> data.text
    ),
    name="answer",
)
app = pipeline.to_application(
    config=RunConfig(resources=RuntimeResources.from_env()),
)
result = app.run(Question(text="What are the three states of water?"))
print(result.latest(Answer).data.text)
```

`llm_step(...)` returns a real `Step`: it uses `structured_llm` (tolerant JSON
parsing + one repair retry + honest `None` on failure), creates one typed
artifact with a stable `answer:<source-id>` id and a `derived_from` provenance
link, and participates in contracts, budgets, traces and replay like every
other step. `RuntimeResources.from_env()` defaults to the configured provider
and returns `None` offline — no fake answer.

For tools use `ToolUseGroup`/`ToolUse`/`ToolUseHITL` (section 1 below); for a
session-persisted chat use `app.chat(...)`; for retrieval use `recipes`
(`fan_out_sources`, `materialize_doc`) over your `Source`s. The legacy
`reactifact.quick` facade remains importable for compatibility, but new code
should use `llm_step`, the recipes, and explicit `Pipeline`/`Application`
wiring.

## 1. A tool-calling agent (with human-in-the-loop)

`HITLToolGroup` wires an LLM + a `Tool` list into the reactive ask/tool/answer
loop for you — the model decides whether to call a tool, ask the user a
clarifying question, or answer, one step at a time (§60). No manual "if
missing, ask" branch anywhere in your own code:

```python
import asyncio
from pydantic import BaseModel

from reactifact import Context, RuntimeResources, Application
from reactifact._pipeline import Pipeline
from reactifact.consume import Consume
from reactifact._group import HITLToolGroup
from reactifact.tools import tool
from reactifact.tools.use import ToolAnswer


class Ticket(BaseModel):
    text: str


@tool
async def check_status(service: str) -> str:
    """Look up the current status of a service."""
    return f"{service}: healthy, 3 replicas, 12ms p50 latency"


class OpsFlow(HITLToolGroup):
    name = "ops"
    system = "You are an ops assistant. Use check_status to answer questions about services."
    tools = [check_status]


pipeline = Pipeline(seed_type=Ticket, answer_type=ToolAnswer, name="ops")
pipeline.on(Ticket, OpsFlow())
app = pipeline.to_application()


async def main():
    ctx = Context(resources=RuntimeResources.from_env())
    ctx.create(Ticket(text="is checkout-api healthy?"))
    await app.run_context(ctx)

    answer = ctx.latest(ToolAnswer)
    print("answer:", answer.data.text if answer else None)


asyncio.run(main())
```

No API key configured (`RuntimeResources.from_env()` leaves `llm=None`) → the tool loop honestly
says `"Could not reach a decision."` instead of guessing (§59) — that's not a
bug, it's the same honest-fallback contract every generative step in reactifact
follows. With a key in `.env`, the model actually decides to call
`check_status` and answers from its result. To see the full loop run
deterministically offline (no key, no guessing), swap `resources.llm` for a
scripted `LLMProvider` the way `tests/test_tools.py`'s `ScriptedLLM` does, or
reach for `reactifact.testing.ScenarioLab` if you're writing this as a test.

### Tools: injection, policies, typed results

A tool parameter annotated with a plain class is a collaborator, resolved from
`RuntimeResources` exactly like a step parameter — it never enters the model's
JSON schema. Return a pydantic model and it lands in `ToolOutput.data`; add
`retry=`/`timeout=` for transient failures:

```python
from pydantic import BaseModel
from reactifact import RetryPolicy, RuntimeResources, tool


class Pod(BaseModel):
    name: str


class K8sClient:
    async def get(self, name: str) -> str: ...


@tool(retry=RetryPolicy(max_attempts=3, backoff=0.5), timeout=10)
async def get_pod(name: str, k8s: K8sClient) -> Pod:
    """Read one pod."""
    return Pod(name=await k8s.get(name))


resources = RuntimeResources.from_env()
resources.register(K8sClient, K8sClient())
```

`execute_tool(tool, args, resources=...)` injects outside a runtime step (tests,
a web job); inside a step the current `Context` supplies the resources.
`ToolOutput.error_info` (`ToolError(retryable=True)`) is retried by the same
policy; a non-retryable error is returned to the model as data.

**Full version**: `examples/devops` — three specialist agents (k8s/GitLab/
Ansible) behind one router, a trace dashboard, a web UI. Run it:
`.venv/bin/python examples/devops/chat.py`.

## 2. Retrieval over your own docs

Sources are a capability, not a hardcoded RAG pipeline — `FileSystemSource`
here, but `CSVSource`/`WebSource` plug into the exact same `fan_out_sources`
call (§8); vector retrieval uses `reactifact.knowledge` + `IndexSource`.
Provenance is a first-class effect
(`materialize_doc` links the derived `Doc` back to its `SourceRef`), not a
citation string built by hand:

```python
import asyncio
from pydantic import BaseModel

from reactifact import Artifact, Context, RuntimeResources, Application
from reactifact._step import step
from reactifact._group import Group
from reactifact._pipeline import Pipeline
from reactifact.consume import Consume
from reactifact.recipes import fan_out_sources, materialize_doc, find, keyword_score
from reactifact.sources import FileSystemSource, SourceRef


class Question(BaseModel):
    text: str


class Doc(BaseModel):
    text: str


class Answer(BaseModel):
    text: str
    sources: list[str] = []


@step(produces=SourceRef)
async def search(context: Context, question: Artifact[Question]) -> None:
    await fan_out_sources(
        context, question.data.text, owner_id=question.id, limit=3
    )


@step(produces=Doc)
async def resolve(context: Context, ref: Artifact[SourceRef]) -> None:
    await materialize_doc(context, ref, lambda ctx, ref, content: Doc(text=content))


@step
def answer(context: Context, doc: Artifact[Doc]) -> Answer:
    sources = context.related(doc.id, "materialized_from")
    return Answer(text=doc.data.text.strip(), sources=[s.data.locator for s in sources])


pipeline = Pipeline(seed_type=Question, answer_type=Answer)
pipeline.on(Question, search, name="search")
pipeline.on(SourceRef, resolve, name="resolve")
pipeline.on(Doc, answer, name="answer")
app = pipeline.to_application()


async def main():
    resources = RuntimeResources(
        # the dict key and source_id= must match — that's how a SourceRef
        # finds its way back to the source that produced it (resources.get_source)
        sources={"docs": FileSystemSource("./docs", source_id="docs", scorer=keyword_score)},
    )
    ctx = Context(resources=resources)
    ctx.create(Question(text="what is your refunds policy?"))
    await app.run_context(ctx)
    a = ctx.latest(Answer)
    print("answer:", a.data.text if a else None)
    print("sources:", a.data.sources if a else None)


asyncio.run(main())
```

Two easy-to-hit gotchas this snippet already avoids: pass `scorer=keyword_score`
— the plain default scorer has no stop-word filtering, so a query like
"what **is** your refund**s** policy?" can rank a wrong document up on the
word "is" alone; and give `FileSystemSource` a `source_id=` that matches the
dict key you register it under in `resources.sources`, since that's the only
thing that lets a later `materialize_doc` resolve a `SourceRef` back to the
source that produced it.

**Full version**: `examples/knowledge` — file + CSV sources, evidence
extraction, claim verification, deterministic calculation, a keyword-triggered
skill. Run it: `.venv/bin/python examples/knowledge/chat.py`.

### When the corpus needs ingestion, not just search

`FileSystemSource` is a stateless lexical source over `.md`/`.txt`. For a
maintained corpus (PDF/XLSX/PPTX/XML), incremental state, object stores and a
jobs page, use `reactifact.knowledge`:

```bash
uv add "reactifact[knowledge,knowledge-office,knowledge-xml]"
reactifact knowledge sync myapp.knowledge:REGISTRY --source docs \
  --state var/knowledge/state.json --jobs-db var/knowledge/jobs.sqlite3
```

Then register `IndexSource(pipeline, hybrid=True)` in
`RuntimeResources(sources={...})` for agents and mount
`create_knowledge_router(docstore, index=pipeline.index, ledger=ledger)` at
`/knowledge`. The complete wiring (formats/stores extras, `--cron`,
`run_specs_sync`, lifecycle) is in
[Knowledge base: putting it in an app](knowledge.md#putting-it-in-an-app); a
runnable offline version is `examples/knowledge_formats`.

## 3. A session-persisted chat bot

`Chat` owns sessions, the turn loop, and history reconstruction — your app
supplies only the domain models and reply. The same object works as a plain
async call (`invoke`) or, mounted via `reactifact.web.create_chat_router`, as an
SSE endpoint on your own FastAPI app:

```python
import asyncio
from pydantic import BaseModel

from reactifact import Artifact, Chat, RuntimeResources, SessionStore
from reactifact._step import step
from reactifact._group import Group
from reactifact._pipeline import Pipeline
from reactifact.consume import Consume
from reactifact.checkpoints import FileKVBackend


class UserMsg(BaseModel):
    text: str
    session_id: str = ""


class Reply(BaseModel):
    query_id: str
    text: str


@step
def echo(msg: Artifact[UserMsg]) -> Reply:
    return Reply(query_id=msg.id, text=f"you said: {msg.data.text}")


echo_agent = Group(steps=[echo], on=UserMsg, name="echo")


def reply(ctx, msg_id):
    latest = ctx.latest(Reply)
    return {"reply": latest.data.text if latest else ""}


async def main():
    store = SessionStore(FileKVBackend("./sessions"))
    pipeline = Pipeline(seed_type=UserMsg)
    pipeline.mount(echo_agent)
    assistant = Application(
        pipeline,
        config=RunConfig(resources=lambda _ctx: RuntimeResources()),  # fresh per turn
    ).chat(
        store=store,
        reply=reply,
    )
    result = await assistant.invoke("hello there", session_id="demo")
    print(result)                                    # {'reply': 'you said: hello there'}
    print(await assistant.history(session_id="demo"))  # both turns, reconstructed


asyncio.run(main())
```

Reopen the process and call `assistant.invoke(..., session_id="demo")`
again — the conversation resumes exactly where it left off, because
`FileKVBackend` persisted the whole commit chain, not just the latest reply.
To serve this over HTTP instead of calling `invoke` directly:

```python
from fastapi import FastAPI
from reactifact.web import create_chat_router

app = FastAPI()
app.include_router(create_chat_router(assistant))
# POST /api/chat/stream, GET/DELETE /api/runs/{session_id} — see docs/en/api.md
```

**Full version**: `examples/devops` or `examples/knowledge`'s `web.py` — real
agents behind the same two calls, plus a trace dashboard. `RunConfig.resources`
there is a callable (`lambda ctx: build_resources(ctx)`) exactly like this
snippet, for the same reason: `Chat` closes a callable-built
`RuntimeResources` after every turn automatically, so a real provider's HTTP
client never leaks.

## Production shape: the FastAPI template

The snippets above keep the loop small. For a real web app, copy
[`templates/fastapi_chat`](https://github.com/bzdvdn/reactifact/tree/master/reactifact/templates/fastapi_chat): FastAPI `Depends` auth,
scoped sessions, SSE, traces, settings-driven budgets/LLM, tests and Docker.
It depends on `reactifact[web]` itself — the core package still does not pull
FastAPI.

## Where this leaves you

Each snippet above is the smallest *reactive* version of its pattern — no
step of the pipeline calls the next one directly; every step only declares
what it `consumes`/`produces`, and the runtime derives execution from state
changes. That's the same rule the full examples run on, just with more
agents, more sources, more error paths. From here:

- [Patterns](patterns.md) — more shapes (reflection, map-reduce, supervisor, …).
- [Recipes](recipes.md) — the building blocks this page used
  (`fan_out_sources`, `materialize_doc`, `find`) plus the ones it didn't
  (`StatusMachine`, `WindowSummarizer`, `Skill`).
- [Examples](examples.md) — all thirteen, with what each one specifically teaches.
- [Port matrix](port-matrix.md) — if you know LangGraph/CrewAI, which example
  maps to which pattern you already know.
- [Agent skills](skills.md) — the official Agent Skills, installed with
  `python -m reactifact skills install`, so a coding agent (Claude Code, Cursor,
  Codex) can build *with* reactifact.
