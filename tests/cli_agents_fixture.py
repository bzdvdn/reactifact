"""Units used by the CLI `graph --check` test."""

from __future__ import annotations

from pydantic import BaseModel
from reactifact import Flow


class In(BaseModel):
    text: str


class Out(BaseModel):
    text: str


async def make(item: In) -> Out:
    return Out(text=item.text)


_flow = Flow("cli")
_in = _flow.input(In)
_out = _flow.node(make, inputs={"item": _in}, name="make")
_flow.output(_out)

FLOW = _flow
GROUPS = _flow.groups
