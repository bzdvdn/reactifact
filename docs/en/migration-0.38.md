> **Historical guide.** This page documents an older reactifact version and is kept for upgrade reference. For current code use the typed `Flow` API — see [Quickstart](quickstart.md) and [Concepts](concepts.md).

# Migrating to reactifact 0.38.0

0.38 adds a first-class `tool` progress kind and small SSE helpers. The chat
wire gained a **fourth frame** (`tool`), tool announcements moved off the
internal `agent` kind, and `create_chat_router` now enables keep-alive comments
and an error frame by default. Nothing changes if you only call
`Chat.invoke` / `Chat.answer` / `Chat.history`; transports and custom clients
have a few things to check.

`CHANGELOG.md` is the complete list; this page is the migration checklist.

## TL;DR

| If you… | Do this |
| --- | --- |
| parse SSE frames yourself | handle or ignore `event: tool`; never send unknown events to `message` |
| forwarded `agent` to show tool calls | add `"tool"` to `status_kinds` (or drop the override) |
| serialize `ChatEvent` | use `model_dump(mode="json")` / `str(kind)` for a plain string kind |
| generate clients from OpenAPI | regenerate: `ChatEvent.kind` now references `ChatEventKind` |
| use a hand-written SSE parser | skip lines starting with `:` (keep-alive comments) |
| want the old wire exactly | see [Keeping the old wire](#keeping-the-old-wire) |

## A fourth frame: `tool`

A tool call is now two frames of its own instead of a generic status:

```text
event: session
data: {"session_id": "s1"}

event: status
data: {"message": "Found 3 matches", "data": {"source": "docs"}, "source_kind": "status"}

event: tool
data: {"message": "Calling tool 'kubectl_get'…", "data": {"tool": "kubectl_get", "phase": "start"}, "source_kind": "tool"}

event: tool
data: {"message": "Tool 'kubectl_get' finished", "data": {"tool": "kubectl_get", "phase": "end", "ok": true, "latency_ms": 12.4}, "source_kind": "tool"}

event: message
data: {"reply": "…", "waiting": false}
```

The frame kinds are `session`, `status`, `tool`, `message` (`ChatEventKind`).
`ChatEvent.data` carries the original `ProgressEvent.data` and
`ChatEvent.source_kind` the producer's kind (`status`, `agent`, `tool`, or an
app-defined string). `Chat` forwards `("status", "tool")` by default, so tool
frames appear without any configuration.

**The one rule:** do not map unknown frame kinds to your terminal reply. A
client that ends with `else { showReply(payload) }` will render a tool call as
an empty answer. Handle `tool` explicitly, or ignore frames you do not know:

```js
if (event === "session") { … }
else if (event === "status" || event === "tool") { showProgress(payload.message); }
else if (event === "message") { showReply(payload.reply); }
// anything else: ignore
```

To keep receiving only the old three frames:

```python
chat = app.chat(..., status_kinds=("status",))
# or filter at the transport:
router = create_chat_router(chat, forward_kinds=("session", "status", "message"))
```

## Tool announcements moved from `agent` to `tool`

`ToolUse`, `ToolUseHITL` and `run_tool_loop` used to publish tool calls with
`kind="agent"` (an internal category). They now publish `kind="tool"`, so an
app that opted into `agent` to see «Calling tool…» must add `"tool"`:

```python
# before
chat = app.chat(..., status_kinds=("status", "agent"))

# after — `agent` still shows internal statuses, `tool` shows the calls
chat = app.chat(..., status_kinds=("status", "agent", "tool"))
```

A `status_filter(event)` that tested `event.kind == "agent"` for tool calls now
sees `event.kind == "tool"`; filter on `event.data["tool"]` if you want one
specific tool.

## `ChatEventKind` is a string enum

`ChatEvent.kind` is `ChatEventKind` (`StrEnum`), not a `Literal`. Runtime
comparisons are unchanged — `event.kind == "status"` and
`event.kind == ChatEventKind.STATUS` both work, and JSON output is the same
string.

Two differences to know:

- `ChatEvent(...).model_dump()["kind"]` is an enum member. Use
  `model_dump(mode="json")` or `str(event.kind)` when you need a plain string.
- The JSON Schema (and the OpenAPI schema published by the chat router) now
  references `$defs/ChatEventKind` instead of an inline enum. Regenerate
  generated clients; the values are the same plus `tool`.

`ChatEvent` also gained `data` and `source_kind` (both default to empty), so
strict serializers of the model itself see two extra keys. The router payload
is additive too: a progress frame keeps `message` and may add `data` and
`source_kind`.

## SSE defaults in `create_chat_router`

The router is now built on `reactifact.web.create_sse_response`:

- **`heartbeat=15.0`** — after 15 seconds of silence the stream sends a
  `: ping` comment. SSE clients ignore comments by spec; a hand-written parser
  must skip lines that start with `:` (and must not `JSON.parse` a frame with no
  `data:` line). Disable with `heartbeat=None`.
- **`error_event="error"`** — a producer crash becomes one frame
  `{"code": "RuntimeError", "message": "…"}` instead of an aborted response.
  Handle it, or disable with `error_event=None`.
- `done_event` is still off by default; pass `done_event="done"` for a terminal
  marker.

The helpers are public if you write your own route:
`SSEEvent`, `sse(..., id=, retry=)`, `sse_stream(events, heartbeat=...)` and
`create_sse_response(events, ...)`. `sse(event, data)` without the new keyword
arguments produces exactly the same bytes as before.

## `reactifact.chat` is a package

The 1.6k-line module is split into `events`, `reply`, `turn`, `memory`,
`engine` and `facade`. The import surface is unchanged:

```python
from reactifact.chat import Chat, ChatEvent, ChatEventKind, ChatMemory, ChatReply
```

`ChatEvent.__module__` and friends now point at the submodule. Pickles written
by 0.37 (they reference `reactifact.chat.ChatEvent`) still load, because the
package re-exports the names; pickles written by 0.38 reference
`reactifact.chat.events` and need 0.38+ to load. Nothing to change unless you
pin module paths in docs or tooling.

## Smaller changes

- `sse()` accepts keyword-only `id` and `retry`; existing calls are unchanged.
- Progress deduplication now compares `(kind, message, data)` instead of the
  message alone, so two announcements with the same text but different `data`
  are both delivered.
- An approved destructive tool (`ToolUseHITL` resume) now emits `tool`
  start/end frames like a regular call.
- `ProgressEvent.kind` is typed `ProgressKind | str`; custom string kinds still
  work and `to_dict()` keeps returning a string.

## Keeping the old wire

If a client cannot be updated yet, restore the 0.37 contract end to end:

```python
chat = app.chat(..., status_kinds=("status",))

router = create_chat_router(
    chat,
    forward_kinds=("session", "status", "message"),
    heartbeat=None,
    error_event=None,
)
```

That drops `tool` frames, keep-alive comments and the error frame. A
`payload_shaper` can drop `data`/`source_kind` if a strict consumer needs the
exact old `{"message": ...}` payload.

## Checklist

- [ ] Custom SSE clients handle `tool`, or ignore unknown frame kinds.
- [ ] `status_kinds` that relied on `agent` for tool calls include `"tool"`.
- [ ] `model_dump()` consumers use `mode="json"` / `str(kind)`.
- [ ] Generated OpenAPI clients regenerated.
- [ ] Hand-written SSE parsers skip `:` keep-alive lines.
- [ ] A crash frame (`event: error`) is handled or `error_event=None`.
- [ ] `from reactifact.chat import …` still works (no action).
