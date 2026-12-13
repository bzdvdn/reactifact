"""Declarative terminal replies and generic history reconstruction."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel

from ..artifacts import Artifact
from ..context import Context


@dataclass(frozen=True)
class ChatReply:
    """A declarative terminal-reply projection for `Chat`.

    The common chat shape is "find the answer for this turn, render it, attach
    sources/metadata". `ChatReply` is that shape without a hand-written
    `reply(ctx, msg_id)` function:

        reply = ChatReply(
            Answer,
            render=lambda a: mask(a.text),
            extra=lambda artifact: {"sources": artifact.data.sources},
        )
        chat = Chat(..., reply=reply)

    `field` is the model field matched against the turn's message id (default:
    `query_id`). The latest matching artifact wins. `extra` receives the
    artifact, so it can attach ids, sources or domain metadata; `empty`
    overrides the honest fallback payload. A plain callable still works
    unchanged.
    """

    type: type[BaseModel]
    field: str = "query_id"
    render: Callable[[Any], str] | None = None
    extra: Callable[[Artifact[Any]], Mapping[str, Any]] | None = None
    empty: Mapping[str, Any] | None = None

    def build(self, context: Context, msg_id: str) -> dict[str, Any]:
        candidates = [
            artifact
            for artifact in context.list_artifacts(self.type)
            if getattr(artifact.data, self.field, None) == msg_id
        ]
        if not candidates:
            return dict(
                self.empty or {"reply": "No reply assembled.", "waiting": False}
            )
        artifact = max(candidates, key=lambda item: item.created_at)
        text = (
            self.render(artifact.data)
            if self.render is not None
            else str(getattr(artifact.data, "text", ""))
        )
        payload: dict[str, Any] = {"reply": text, "waiting": False}
        if self.extra is not None:
            payload.update(dict(self.extra(artifact)))
        return payload


def default_session_state(
    ctx: Context, *, user_message: type[BaseModel]
) -> dict[str, Any]:
    """Generic history: every artifact with a `text` field, in creation order.

    Artifacts of `user_message`'s type are marked `user`, everything else —
    `assistant`. Apps with richer reply payloads pass their own hook.
    """
    messages: list[dict[str, Any]] = []
    # Insertion order is the true creation order. Do not sort by `created_at`:
    # append-only session replay reconstructs committed artifacts at load time,
    # so their timestamps are newer than the working-tree user messages and a
    # timestamp sort would push all user turns to the front.
    for artifact in ctx.list_artifacts():
        data = artifact.data
        text = getattr(data, "text", None)
        if not isinstance(text, str):
            continue
        role = "user" if isinstance(data, user_message) else "assistant"
        messages.append(
            {
                "role": role,
                "text": text,
                "at": artifact.created_at.isoformat(),
            }
        )
    pending = ctx.latest_pending_question()
    if pending is not None:
        data = pending.data
        messages.append(
            {
                "role": "assistant",
                "text": data.question,
                "waiting": True,
                "question": {
                    "id": pending.id,
                    "kind": data.kind,
                    "question": data.question,
                    "schema": data.resolution_schema,
                    "notes": dict(data.notes),
                },
                "at": pending.created_at.isoformat(),
            }
        )
    return {"messages": messages}


__all__ = ["ChatReply", "default_session_state"]
