# Multi-turn & chat

A conversation is just state that persists across turns: the app enters a user
message, agents react, the reply is read back, and the whole `Context` is kept
under a `session_id` so the next turn — and the next process — sees it. This
page maps the multi-turn pieces (and the LangGraph equivalents) to reactifact.

## Pipeline or application

Open the chat from the app; `Chat(pipeline=...)` also takes a `Pipeline` or `Application` directly:

```python
from reactifact import Application
app = PIPELINE.to_application(config=RunConfig(traces=True))

chat = app.chat(store="sessions.db")   # app.pipeline + app.config + app.validation
```

`app.chat()` shares the app's tracer, trace store and `override()` fakes; an
explicit `config=` replaces the app config as a whole (and owns its own store).
`Chat(..., trace_store=...)` borrows a store you already own and never closes it. For a raw `Pipeline`, `Chat`
validates the contract by default (`validate=False` is the escape hatch;
`resource_types=` covers typed resources built by a callable `RunConfig.resources`
factory). `Chat.describe(with_memory=True)` includes the Chat-owned memory
agents; pass `with_memory=False` for the pipeline/user wiring only.

## If you know LangGraph

| LangGraph | reactifact |
| --- | --- |
| `thread_id` + checkpointer | `session_id` + `SessionStore` (`FileKVBackend` / `SQLiteKVBackend` / `PostgreSQLKVBackend`) |
| `MessagesState` + `add_messages` reducer | `Conversation` / `ConversationMessage` (`recipes.conversation`); state is typed artifacts, versioned per change |
| `graph.invoke(input, config)` | `Chat.stream()/invoke()`, or `run_message()` for a custom loop |
| `interrupt()` / `Command(resume=…)` | `Ask(...)` → `PendingQuestion` → `Resume(...)` |
| `get_state_history` / resume a checkpoint | `context.history()` / `context.checkout(v)` / `context.branch()` / `reactifact replay` |
| bound the transcript / summarize | `ChatMemory` → `WindowPruner` / `RollingDigestSummarizer`; `Context.compact` for history |
| `store` (long-term, cross-thread memory) | `MemoryStore` recipe (namespaced facts, TTL, `forget_source`); `SessionStore` remains conversation history — see [Recipes](recipes.md#memorystore-namespaced-long-term-memory-27) |

The difference in kind: a reducer merges opaque messages, whereas reactifact
keeps **typed, versioned artifacts** — so a turn's provenance, the ability to
`diff` two turns, and rewind are properties of the state itself.

## The canonical chat

`Chat` owns sessions, the turn loop and history; `create_chat_router`
mounts it as SSE on your FastAPI app. Configure it with a `Pipeline` and hooks:

```python
from reactifact import RuntimeResources, Application
from reactifact._group import Group
from reactifact._pipeline import Pipeline
from reactifact.consume import Consume
from reactifact.checkpoints import SQLiteKVBackend
from reactifact.recipes.conversation import (
    ConversationMessage, conversation_state, create_turn,
)
from reactifact.session import SessionStore

pipeline = Pipeline(seed_type=ConversationMessage)
pipeline.on(ConversationMessage, ANSWER, name="answer")

from reactifact import RunConfig

assistant = Application(
    pipeline,
    config=RunConfig(resources=lambda _ctx: RuntimeResources(llm=my_llm)),
).chat(
    store=SessionStore(SQLiteKVBackend("./sessions.db")),
    create_message=create_turn,          # record the user message as a ConversationMessage
    reply=my_reply,                      # (ctx, msg_id) -> {"reply": ...}
    session_state=conversation_state,    # how history() reconstructs the thread
)

await assistant.invoke("what's the refund policy?", session_id="user-1")
await assistant.history(session_id="user-1")   # the thread so far
```

`app.chat(store=…)` is the direct form of the same wiring; the legacy
`quick.chat_agent(pipeline, store=…)` facade is kept only for compatibility.

The facade mirrors `Application` where it matters:
`app.chat(config=RunConfig(traces=True|path))` opens a `TraceStore`,
`RunConfig(trace_sample=...)` applies the same sampling policy,
`RunConfig(lifespan=...)` + `async with chat:` owns long-lived resources, and
`await chat.answer(...)` returns the typed `answer_type` instead of the
transport payload.

`status_kinds` selects which progress event kinds become frames. The default
is `("status", "tool")`: a `tool` progress event becomes a `tool` frame and
anything else a `status` frame. `status_filter(event)` can additionally filter
on `event.data` (for example one tool name) before Chat emits the frame.

```python
async for frame in assistant.stream("hi", session_id="s1"):
    if frame.kind == "tool":
        show_tool_step(frame.message, frame.data)  # {"tool", "phase", "ok", …}
    elif frame.kind == "status":
        show_status(frame.message, frame.data)     # {"source", "count", …}
```

Tool lifecycle frames come from `ToolUse`, `ToolUseHITL` and `run_tool_loop`
(`phase="start"`/`"end"`, `tool`, `ok`, `latency_ms`), so a UI can render a
step per call without parsing strings. `ChatEvent.data` carries the original
`ProgressEvent.data`; `ChatEvent.source_kind` keeps the producer's kind
(`status`, `agent`, `tool`, or an app-defined one). Upgrading a client from
0.37? See the [0.38 migration guide](migration-0.38.md) for the frame and SSE
changes and the opt-outs.

**SSE helpers.** `reactifact.web` exports `sse(event, data, id=, retry=)`,
`SSEEvent`, `sse_stream(events, heartbeat=15)` and
`create_sse_response(events, …)`:

```python
from reactifact.web import SSEEvent, create_sse_response

async def frames():
    async for frame in assistant.stream(text, session_id=sid):
        yield SSEEvent(frame.kind, {"message": frame.message, "data": frame.data})

return create_sse_response(frames(), done_event="done", heartbeat=15)
```

`create_sse_response` adds `Cache-Control: no-cache` and
`X-Accel-Buffering: no`, emits `: ping` comments while the producer is idle
(without cancelling it), turns a producer crash into one `error` frame
(`code`/`message`), and does not report a client disconnect as an error.

`RunConfig.lifespan` and `RunConfig.resources` are not layered. Use `lifespan`
for one app-wide `RuntimeResources` and enter `async with app`; use a per-turn
`resources` factory for fresh clients. If a process-level service must outlive
turns while clients are per-turn, close it in your transport lifespan and pass
it into the factory closure — do not assign ad-hoc attributes to `Chat`:

```python
@asynccontextmanager
async def lifespan(app: FastAPI):
    knowledge = KnowledgeResources()
    app.state.chat = build_assistant(knowledge_resources=knowledge)
    try:
        yield
    finally:
        await knowledge.aclose()
```

`build_assistant` can capture `knowledge` in its `RunConfig.resources`
factory; that factory still owns and closes each per-turn resource.

**Per-request metadata in `create_message`.** The hook may take `(ctx, text)`,
`(ctx, text, session_id)`, or `(ctx, text, session_id, request)` (detected from
its arity). During it `ctx.request` is the same mapping passed to
`stream(..., request=...)`, so a turn's category/tenant/user can be stamped
onto the user artifact without a `ContextVar` of your own:

```python
def create_message(ctx, text, session_id):
    return ctx.create(UserQuery(
        text=text,
        session_id=session_id,
        category=ctx.request.get("category", ""),
    )).id

await assistant.invoke("...", session_id="s1", request={"category": "helm"})
```

`RunConfig.resources` may be a plain `RuntimeResources` instance when you want
one long-lived provider shared across sessions. A callable
`RunConfig.resources` factory owns the provider: put it in the returned
`RuntimeResources`. Set the app-wide provider once in
`RunConfig(resources=RuntimeResources(llm=...))`; a per-turn factory is the scope
that overrides it. Per-turn budget/deadline/token
tracking and tracing wrappers are installed on a shallow copy, so concurrent
turns never mutate the shared instance.

**Per-request resources.** A `RunConfig.resources` factory receives a
`ResourceContext` (`session_id` plus the typed `request`) and builds
user/tenant-scoped resources per turn instead of sharing one mutable instance:

```python
config = RunConfig(
    resources=lambda ctx: build_resources(ctx.request.get("user")),
)
app = pipeline.to_application(config=config)
```

`request=` is passed through unchanged (no extra keys are injected). If a turn
needs the session id, read it from the request your `request_factory` built or
from the user artifact the chat layer creates (it carries `session_id`).
`history()` is read-only and does not call the factory; a shared
`RuntimeResources` instance is still attached for a custom `session_state`.

**Outbound side effects.** If an agent in the chat records an intent with
`Act(...)`, pass `dispatcher=` (and optionally `on_dispatch_error=`) —
they go straight to the `Runtime` the assistant builds per turn, so committed
actions are delivered once, after each generation's commit, exactly as in a
non-chat run:

```python
async def dispatch(context, action):
    await send_notification(action.data.payload)

app.chat(..., dispatcher=dispatch)
```

Without it, a recorded `PendingAction` stays `pending` (the runtime warns) until
something drains it — see [Durability → Outbox](durability.md#outbox-in-production).

## The conversation recipe

`ConversationMessage` is a canonical `role`/`text`/`turn`/`session_id` artifact,
so you stop hand-rolling `Question`/`Answer` plus a prompt builder. `Conversation`
is generic over **your own** message model — any model with `role`/`text`:

```python
from reactifact.recipes.conversation import Conversation, ConversationMessage

conv = Conversation()                 # the default model
conv = Conversation(MyMessage)        # or your own (role/text/vendor fields)

conv.create_turn(ctx, "refund policy?", session_id="s1")
# ...agents run and write the assistant message...
history = conv.transcript(ctx, window=20)   # list[providers.Message] for a prompt
```

`transcript` renders the thread to provider `Message`s (oldest first, `window`
keeps the last N, `0` means empty); `conversation_state` is the
`session_state=` history payload; `turn` numbers come from the max recorded
turn, so pruning never restarts them. `add`/`create_turn` are app-side hooks;
inside a `Step` use `conv.add_effect(effects, ...)` or return an `Emit`.

**Most real apps have *separate* types for the two sides** (`Question` +
`FinalResponse`, `UserMsg` + `ChatReply`) with a correlation key and a non-text
assistant payload. For those, use the read-only `Transcript` + `MessageSpec`,
which merges several typed turns by role and leaves the artifacts untouched —
the shape the `repair`/`devops`/`knowledge` examples use (each defining a
`Transcript([...])` as its `session_state=`):

```python
from reactifact.recipes.conversation import MessageSpec, Transcript

view = Transcript([
    MessageSpec(Question, "user"),
    MessageSpec(FinalResponse, "assistant", render=render_answer),  # contract JSON → prose
])
history = view.messages(ctx, window=20)      # list[providers.Message]
# app.chat(session_state=view.state)
```

`view.entries(ctx)` is the lower-level form: it returns the ordered
`TranscriptEntry(spec, artifact)` pairs, so a step that needs the artifacts
themselves (ids, versions, metadata) does not have to re-scan `Context`.

## Bounded memory

A conversation grows forever unless you bound it. `ChatMemory` on
`Chat` wires the [memory recipes](recipes.md) for you:

```python
from reactifact import Application
from reactifact.chat import ChatMemory

assistant = PIPELINE.to_application().chat(
    memory=ChatMemory(
        message_type=ConversationMessage,
        # message_types=[UserQuery, Answer],  # heterogeneous thread / marker base
        keep=20,                 # keep the last 20 raw messages (WindowPruner)
        # or, to condense instead of dropping:
        # summarize=my_summarize,      # (resources, previous_digest, stale) -> str | None
        # summary_type=Summary,        # the digest artifact (needs a `text` field,
        # build_summary=lambda t: Summary(text=t),   # or pass a builder)
        compact_commits=200,     # also bound the commit log (Context.compact)
    ),
)
```

Use one shape or the other, not both: pruning keeps the raw window;
summarizing folds what falls out of it into a growing digest and deletes the
source messages. `compact_commits` is orthogonal — it bounds the *history*
(see [Durability & resume](durability.md)), not the working set, and needs no
`message_type`, so `ChatMemory(compact_commits=…)` is a complete policy on its
own (the safe choice when messages are correlated/typed rather than a plain
role/text log, e.g. separate `Question`/`Answer` artifact types).

When the thread really is more than one artifact type, pass
`message_types=[UserQuery, Answer]` — or a marker base (`ChatMessage`) whose
concrete types inherit it. The memory agent wakes on every listed type (and,
for a marker base, on its subclasses), so one window bounds the whole thread;
`message_type` also accepts a sequence for the same effect.

## Three kinds of memory

These are different lifecycles, not alternatives:

| What | Where it lives | Lifetime | Use it for |
| --- | --- | --- | --- |
| Conversation history | `SessionStore` + the session `Context` | per `session_id`, until deleted | continue/replay a thread; `history()` |
| Working window | `ChatMemory` (`WindowPruner` / `RollingDigestSummarizer`), `Context.compact` | the live `Context` | bound the prompt/history without growing forever |
| Long-term facts | `MemoryStore` (`recipes`) | per namespace (`user:<id>`), TTL/`forget_source` | preferences and learned facts across sessions |
| Operational traces | `TraceStore` | retention policy | debugging/quality monitoring, not user memory |

`SessionStore` is *what happened in this conversation*; `MemoryStore` is
*what the agent should remember about this user*; `ChatMemory` is *how much of
the transcript to keep in the prompt*. Keep them separate.

## Human-in-the-loop turns

A turn can pause for a human without any special machinery — asking is just an
effect, and the answer is just another patch:

```python
# inside a step
return Ask("Approve this estimate?", kind="approval")
# later, from outside a step (your API/handler), when the human answers:
ctx.resume(question_id, "approved")   # emits an update → agents react
```

The pending question is state, so it survives a restart like everything else —
a client can come back with the answer on a later turn. See the `devops` and
`repair` examples.

## Rewind and resume

- **Continue** an interrupted run: reopen the session and `arun()` — pending
  triggers are restored ([Durability & resume](durability.md)).
- **Rewind** to an earlier point: `context.checkout(version)` (refused below a
  compaction baseline) or `context.branch()` to explore an alternative without
  touching the original.
- **Inspect** a turn: `context.diff(v1, v2)` shows exactly what changed,
  `reactifact replay` reconstructs *why*.

## Related

- [Durability & resume](durability.md) — sessions, at-least-once, compaction.
- [Recipes](recipes.md) — the memory recipes and the conversation recipe.
- [`examples/chat`](https://github.com/bzdvdn/reactifact/tree/master/examples/chat) — the single-model recipe, runnable
  offline.
- [Quickstart](quickstart.md#3-a-session-persisted-chat-bot) — the chat bot in
  a few lines.
