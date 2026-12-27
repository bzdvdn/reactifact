# Multi-turn & chat

A conversation is state that persists across turns: the app enters a user
message, nodes react, the reply is read back, and the `Context` is kept under a
`session_id` so the next turn — and the next process — sees it.

## Flow or application

Compile the `Flow` and open chat from the app:

```python
# not-run: illustrative — flow has ConversationMessage input and reply output
from reactifact import RunConfig

app = flow.compile(config=RunConfig(traces=True))
chat = app.chat(store="sessions.db")
```

`app.chat()` shares the app's tracer, trace store and `override()` fakes; an
explicit `config=` replaces the app config. `Chat(..., trace_store=...)` borrows
a store you own and never closes it. For a raw Flow/Application, `Chat`
validates the contract by default (`validate=False` is the escape hatch;
`resource_types=` covers typed resources built by a callable
`RunConfig.resources` factory). `Chat.describe(with_memory=True)` includes
Chat-owned memory agents; `with_memory=False` is the user graph only.

## If you know LangGraph

| LangGraph | reactifact |
| --- | --- |
| `thread_id` + checkpointer | `session_id` + `SessionStore` (`FileKVBackend` / `SQLiteKVBackend` / `PostgreSQLKVBackend`) |
| `MessagesState` + `add_messages` reducer | `Conversation` / `ConversationMessage` (`recipes.conversation`); state is typed artifacts, versioned per change |
| `graph.invoke(input, config)` | `Chat.stream()/invoke()` |
| `interrupt()` / `Command(resume=…)` | `Human[T]` → `PendingQuestion` → `ctx.resume(...)` (typed); `PendingQuestion` + `add_approval_interpreter` for free-text Chat turns |
| `get_state_history` / resume checkpoint | `context.history()` / `context.checkout(v)` / `context.branch()` / `reactifact replay` |
| bound transcript / summarize | `ChatMemory` → `add_window_pruner` / `add_rolling_digest_summarizer`; `Context.compact` for history |
| `store` (cross-thread) | `MemoryStore` recipe (namespaced facts, TTL, `forget_source`) while `SessionStore` remains history |

A reducer merges opaque messages; reactifact keeps **typed, versioned
artifacts**, so provenance, diff and rewind are properties of state itself.

## The canonical chat

`Chat` owns sessions, the turn loop and history; `create_chat_router` mounts it
as SSE on FastAPI. Configure it with a compiled Flow and chat hooks:

```python
from pydantic import BaseModel
from reactifact import Flow, RunConfig, RuntimeResources
from reactifact.recipes.conversation import (
    ConversationMessage, conversation_state, create_turn,
)
from reactifact.session import SessionStore
from reactifact.checkpoints import SQLiteKVBackend


class Answer(BaseModel):
    text: str


async def answer(message: ConversationMessage) -> Answer:
    return Answer(text=f"echo: {message.text}")


flow = Flow("chat")
message = flow.input(ConversationMessage)
out = flow.node(answer, inputs={"message": message}, name="answer")
flow.output(out)

assistant = flow.compile(
    config=RunConfig(resources=RuntimeResources(llm=my_llm))
).chat(
    store=SessionStore(SQLiteKVBackend("./sessions.db")),
    create_message=create_turn,
    reply=lambda ctx, msg_id: {"reply": latest_answer_text(ctx)},
    session_state=conversation_state,
)

await assistant.invoke("what's the refund policy?", session_id="user-1")
await assistant.history(session_id="user-1")
```

`app.chat(store=...)` is the direct form of the same wiring.

The facade mirrors `Application` where it matters:
`app.chat(config=RunConfig(traces=True|path))` opens a `TraceStore`,
`RunConfig(trace_sample=...)` applies sampling, `RunConfig(trace_background=True)`
exports traces off the turn path (flushed by `chat.aclose()` / the app lifespan),
`RunConfig(lifespan=...)` + `async with chat:` owns long-lived resources, and
`await chat.answer(...)` returns the typed `answer_type` instead of the
transport payload.

`status_kinds` selects which progress event kinds become frames; default is
`("status", "tool")`. A `tool` progress event becomes a `tool` frame and
anything else a `status` frame. `status_filter(event)` can filter on
`event.data` before Chat emits the frame.

```python
# not-run: illustrative
async for frame in assistant.stream("hi", session_id="s1"):
    if frame.kind == "tool":
        show_tool_step(frame.message, frame.data)  # {"tool", "phase", "ok", …}
    elif frame.kind == "status":
        show_status(frame.message, frame.data)
```

Tool lifecycle frames come from `create_tool_agent`, `ToolLoop` and
`@tool` progress (`phase="start"`/`"end"`, `tool`, `ok`, `latency_ms`).
`ChatEvent.data` carries original `ProgressEvent.data`; `ChatEvent.source_kind`
keeps the producer's kind (`status`, `agent`, `tool`, or app-defined).

**SSE helpers.** `reactifact.web` exports `sse(event, data, id=, retry=)`,
`SSEEvent`, `sse_stream(events, heartbeat=15)` and
`create_sse_response(events, …)`:

```python
# not-run: illustrative — assistant from above
from reactifact.web import SSEEvent, create_sse_response

async def frames():
    async for frame in assistant.stream(text, session_id=sid):
        yield SSEEvent(frame.kind, {"message": frame.message, "data": frame.data})

return create_sse_response(frames(), done_event="done", heartbeat=15)
```

`create_sse_response` adds `Cache-Control: no-cache` and
`X-Accel-Buffering: no`, emits `: ping` keep-alives while idle (without
cancelling the producer), turns a producer crash into one `error` frame
(`code`/`message`), and does not report client disconnect as error.

`RunConfig.lifespan` and `RunConfig.resources` are not layered. Use `lifespan`
for one app-wide `RuntimeResources` and enter `async with app`; use a per-turn
`resources` factory for fresh clients. For process-level shared services capture
them in the factory closure and close them in the transport lifespan.

**Per-request metadata in `create_message`.** The hook may take `(ctx, text)`,
`(ctx, text, session_id)`, or `(ctx, text, session_id, request)` (detected by
arity). During it `ctx.request` is the same mapping passed to
`stream(..., request=...)`:

```python
# not-run: illustrative
def create_message(ctx, text, session_id):
    return ctx.create(UserQuery(
        text=text,
        session_id=session_id,
        category=ctx.request.get("category", ""),
    )).id

await assistant.invoke("...", session_id="s1", request={"category": "helm"})
```

**Per-request resources.** A `RunConfig.resources` factory receives a
`ResourceContext` (`session_id` plus typed `request`) and builds user/tenant
resources per turn:

```python
config = RunConfig(
    resources=lambda ctx: build_resources(ctx.request.get("user")),
)
```

**Outbound side effects.** If a node returns `Outbox(...)`, pass `dispatcher=`
(and optionally `on_dispatch_error=`) to `app.chat(...)`; committed actions are
delivered once after each generation commit, as in a non-chat run:

```python
# not-run: illustrative
async def dispatch(context, action):
    await send_notification(action.data.payload)

app.chat(..., dispatcher=dispatch)
```

Without it, a recorded `PendingAction` stays `pending` until something drains it
— see [Durability → Outbox](durability.md).

## The conversation recipe

`ConversationMessage` is a canonical `role`/`text`/`turn`/`session_id` artifact.
`Conversation` is generic over **your own** message model (any model with
`role`/`text`):

```python
# not-run: illustrative
from reactifact.recipes.conversation import Conversation, ConversationMessage

conv = Conversation()                 # default ConversationMessage
conv = Conversation(MyMessage)        # your own (role/text + extra fields)

conv.create_turn(ctx, "refund policy?", session_id="s1")
# ...nodes run and write the assistant message...
history = conv.transcript(ctx, window=20)   # list[providers.Message]
```

`transcript` renders oldest first (`window` keeps last N; `0` means empty);
`conversation_state` is the `session_state=` history payload. For separate
per-side models (`Question` + `FinalResponse`, `UserMsg` + `ChatReply`), use the
read-only `Transcript` + `MessageSpec`:

```python
from reactifact.recipes.conversation import MessageSpec, Transcript

view = Transcript([
    MessageSpec(Question, "user"),
    MessageSpec(FinalResponse, "assistant", render=render_answer),
])
history = view.messages(ctx, window=20)
# app.chat(session_state=view.state)
```

`view.entries(ctx)` returns ordered `TranscriptEntry(spec, artifact)` pairs for
nodes needing ids/versions/metadata. `view.history(ctx, before_id=..., limit=...)`
returns the ordered slice before one artifact (with an optional tail limit), so
rewrite/summarize nodes do not scan `list_artifacts()` manually; an unknown
`before_id` raises `KeyError`.

## Bounded memory

`ChatMemory` on `Chat` wires the memory recipes for you:

```python
# not-run: illustrative
from reactifact.chat import ChatMemory
from reactifact.recipes.conversation import ConversationMessage

assistant = flow.compile().chat(
    memory=ChatMemory(
        message_type=ConversationMessage,
        # message_types=[UserQuery, Answer],  # heterogeneous thread / marker base
        keep=20,                 # keep last 20 raw messages (add_window_pruner)
        # or condense instead of dropping:
        # summarize=my_summarize,
        # summary_type=Summary,
        # build_summary=lambda t: Summary(text=t),
        compact_commits=200,     # bound commit log (Context.compact)
    ),
)
```

Use one memory shape or the other, not both: pruning keeps the raw window;
summarizing folds stale messages into a growing digest and deletes them.
`compact_commits` is orthogonal and needs no `message_type`, so
`ChatMemory(compact_commits=…)` is a complete policy on its own (safe when
messages are correlated/typed rather than one role/text log).

For heterogeneous threads pass `message_types=[UserQuery, Answer]` or a marker
base (`ChatMessage`) whose concrete types inherit it; the memory nodes wake on
every listed type (and subclasses for a marker base).

## Three kinds of memory

| What | Where it lives | Lifetime | Use it for |
| --- | --- | --- | --- |
| Conversation history | `SessionStore` + session `Context` | per `session_id` | continue/replay a thread |
| Working window | `ChatMemory` (`add_window_pruner` / `add_rolling_digest_summarizer`), `Context.compact` | live `Context` | bound prompt/history |
| Long-term facts | `MemoryStore` (`recipes`) | per namespace, TTL/`forget_source` | preferences across sessions |
| Operational traces | `TraceStore` | retention policy | debugging/quality monitoring |

## Human-in-the-loop turns

A turn can pause for a human without special machinery: asking is an artifact
and the answer is a patch:

```python
# not-run: illustrative
from pydantic import BaseModel
from reactifact import Human


class Approval(BaseModel):
    approved: bool


def ask(report: Report) -> Human[Approval]:
    return Human("Approve this estimate?", kind="approval")


# later, from your API/handler:
ctx.resume(question_id, {"approved": True})
```

Typed answers are validated at the boundary and resumed with `Chat.respond`:

```python
# not-run: illustrative
payload = await assistant.invoke("ship it", session_id="s1")
# payload["waiting"] is True; payload["question"]["schema"] is the JSON Schema

answer = await assistant.respond(
    "s1",
    payload["question"]["id"],
    {"approved": True},
)
# invalid answer -> AnswerValidationError; unknown question -> LookupError;
# already answered -> ChatConfigError; none of these mutate the session.
```

`respond_stream(...)` is the streaming variant (and `Chat.test_client()`
forwards both). Over HTTP, `create_chat_router` / `Chat.http()` expose
`POST /api/chat/answer` with
`{"session_id": "...", "question_id": "...", "answer": {...}}` (set
`ChatRoutes.answer` to move or omit it): validation failures return `422` with
`{"detail": {"errors": [...]}}`, an unknown question `404`, and an
already-answered one `409`. A question without a schema is free-text (string
answer); a `Human[T]` question expects an object validated against `T`'s JSON
Schema before `Context.resume`. `validate_answer(schema, answer)` is the
dependency-free helper used by both paths. Tool-loop approvals can carry a
schema too: pass `approval_schema=Model` to `create_tool_agent(..., hitl=True)`
(the typed answer must include a boolean `approved` field).

The pending question is state, so it survives restart. See `devops` and `repair`
examples.

## Rewind and resume

- **Continue** an interrupted run: reopen the session and `arun()` — pending
  triggers are restored.
- **Rewind**: `context.checkout(version)` (refused below compaction baseline) or
  `context.branch()` for an alternative without touching the original.
- **Inspect**: `context.diff(v1, v2)` shows changes; `reactifact replay`
  reconstructs why.

## Related

- [Durability & resume](durability.md) — sessions, at-least-once, compaction.
- [Recipes](recipes.md) — memory/conversation recipes.
- [`examples/chat`](https://github.com/bzdvdn/reactifact/tree/master/examples/chat)
- [Quickstart §3](quickstart.md#3-a-session-persisted-chat-bot)
