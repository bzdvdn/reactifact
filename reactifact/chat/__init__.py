"""reactifact.chat — the app-facing chat layer (sessions + turns + history).

A thin, transport-agnostic layer on top of the runtime: it owns sessions
(`SessionStore`), the wire-neutral turn loop ("create the user artifact, stream
status events, then the terminal reply") and history reconstruction. It knows
nothing about HTTP/SSE — the web adapter lives in `reactifact.web`.

The package is split by concern:

- `events` — `ChatEvent`, `ChatEventKind` and the terminal fallback payload;
- `reply` — `ChatReply` and `default_session_state`;
- `turn` — `run_message`, the low-level turn loop;
- `memory` — `ChatMemory` / `SummarizeFn`;
- `engine` — `_ChatEngine`, the internal session/turn engine;
- `facade` — `Chat`, the public entry point.

`Chat` is the only public chat entry point; `run_message` /
`default_session_state` are the low-level building blocks for apps whose loop or
transport differs (bots, custom SSE, medic-lab-style steering).
"""

from __future__ import annotations

from .engine import _ChatEngine
from .errors import ChatConfigError
from .events import ChatEvent, ChatEventKind
from .facade import Chat
from .memory import ChatMemory, SummarizeFn
from .reply import ChatReply, default_session_state
from .turn import run_message

__all__ = [
    "Chat",
    "ChatConfigError",
    "ChatReply",
    "ChatEvent",
    "ChatEventKind",
    "ChatMemory",
    "SummarizeFn",
    "default_session_state",
    "run_message",
]
