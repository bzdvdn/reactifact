"""ToolCatalog: metadata, lazy groups, search/invoke and per-round selection."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

from reactifact import Context, RuntimeResources, ToolOutput, tool
from reactifact.providers import (
    LLMProvider,
    LLMRequest,
    LLMResponse,
    LLMResponseChunk,
)
from reactifact.recipes import run_tool_loop
from reactifact.tools import (
    DeferredToolGroup,
    Tool,
    ToolCatalog,
    ToolFilter,
    ToolSelectionContext,
    begin_tool_runs,
    end_tool_runs,
    tool_runs,
)


class ScriptedToolLLM(LLMProvider):
    """Returns canned native tool calls (offline, deterministic)."""

    def __init__(self, bodies: list[dict[str, Any]]) -> None:
        self._bodies = list(bodies)

    async def complete(self, request: LLMRequest) -> LLMResponse:
        del request
        body = (
            self._bodies.pop(0)
            if self._bodies
            else {"choices": [{"message": {"content": "done"}}]}
        )
        message = (body.get("choices") or [{}])[0].get("message", {})
        text = str(message.get("content") or "") if isinstance(message, dict) else ""
        return LLMResponse(text=text, raw=body)

    async def stream(self, request: LLMRequest) -> AsyncIterator[LLMResponseChunk]:
        del request
        yield LLMResponseChunk(text="")


def _tool_call(call_id: str, name: str, args: dict[str, Any]) -> dict[str, Any]:
    return {
        "choices": [
            {
                "message": {
                    "content": "",
                    "tool_calls": [
                        {
                            "id": call_id,
                            "type": "function",
                            "function": {
                                "name": name,
                                "arguments": json.dumps(args),
                            },
                        }
                    ],
                }
            }
        ]
    }


@tool(
    title="Find note",
    group="query",
    tags=("notes", "read"),
    keywords=("search", "lookup"),
    when_to_use="when looking up an existing note",
)
async def find_note(query: str) -> str:
    """Find a note by text."""
    return f"note:{query}"


@tool(group="notify")
async def send_email(to: str) -> str:
    """Send an email (filtered out by the per-round selector)."""
    return f"sent:{to}"


class AddNoteTool(Tool):
    """Raw Tool: its arguments are validated against the JSON Schema."""

    name = "add_note"
    description = "Add a note."
    title = "Add note"
    group = "notes"
    tags = ("notes", "write")
    keywords = ("create", "write")
    when_to_use = "when saving a new note"
    mutating = True
    schema = {
        "type": "object",
        "required": ["text"],
        "additionalProperties": False,
        "properties": {"text": {"type": "string", "minLength": 1}},
    }

    def __init__(self) -> None:
        self.calls: list[str] = []

    async def execute(self, args: dict[str, Any]) -> ToolOutput:
        self.calls.append(str(args["text"]))
        return ToolOutput(
            text=f"added:{args['text']}",
            data={"text": args["text"]},
        )


class DeleteNoteTool(Tool):
    name = "delete_note"
    description = "Delete a note by id."
    title = "Delete note"
    group = "notes"
    tags = ("notes", "write")
    keywords = ("remove", "delete")
    when_to_use = "when removing a note"
    mutating = True
    schema = {
        "type": "object",
        "required": ["note_id"],
        "additionalProperties": False,
        "properties": {"note_id": {"type": "string", "minLength": 1}},
    }

    def __init__(self) -> None:
        self.calls: list[str] = []

    async def execute(self, args: dict[str, Any]) -> ToolOutput:
        self.calls.append(str(args["note_id"]))
        return ToolOutput(
            text=f"deleted:{args['note_id']}",
            data={"deleted": args["note_id"]},
        )


async def run_catalog_scene() -> dict[str, Any]:
    add_note = AddNoteTool()
    delete_note = DeleteNoteTool()
    loader_calls: list[int] = []

    def loader() -> list[Tool]:
        loader_calls.append(1)
        return [add_note, delete_note]

    group = DeferredToolGroup(
        group_id="notes",
        display_name="Notes",
        description="Create and delete notes",
        title="Notes",
        tool_names=["add_note", "delete_note"],
        loader=loader,
        tags=("notes",),
        keywords=("edit", "write"),
        when_to_use="when editing notes",
    )
    catalog = ToolCatalog(tools=[find_note, send_email], groups=[group])
    selector_filter = ToolFilter(groups={"query", "notes"})
    visible_initial = sorted(catalog.visible_tools(selector_filter))

    rounds: list[dict[str, Any]] = []

    def selector(ctx: ToolSelectionContext) -> ToolFilter | None:
        rounds.append(
            {
                "round": ctx.round,
                "available": list(ctx.available),
                "loaded": list(ctx.loaded_groups),
                "observations": len(ctx.observations),
            }
        )
        return selector_filter

    llm = ScriptedToolLLM(
        [
            _tool_call(
                "1",
                "load_tools",
                {"group_id": "notes", "tool_names": ["add_note"]},
            ),
            _tool_call("2", "search_tools", {"query": "note", "limit": 5}),
            _tool_call(
                "3",
                "invoke_tool",
                {"name": "add_note", "arguments": {"text": "hello"}},
            ),
            _tool_call(
                "4",
                "invoke_tool",
                {"name": "delete_note", "arguments": {"note_id": "n1"}},
            ),
            _tool_call(
                "5",
                "invoke_tool",
                {"name": "add_note", "arguments": {"text": 123}},
            ),
            {"choices": [{"message": {"content": "catalog done"}}]},
        ]
    )
    context = Context(resources=RuntimeResources(llm=llm))
    token = begin_tool_runs()
    try:
        result = await run_tool_loop(
            context,
            system="Use search/load/invoke to work with notes.",
            user="add hello and drop n1",
            tools=[],
            catalog=catalog,
            tool_selector=selector,
            max_rounds=8,
        )
        runs = tool_runs()
    finally:
        end_tool_runs(token)

    search_obs = next(
        obs for obs in result.observations if obs.call.name == "search_tools"
    )
    items = (
        search_obs.data.get("items", []) if isinstance(search_obs.data, dict) else []
    )
    search_hits = sorted(str(item["name"]) for item in items if isinstance(item, dict))
    bad_obs = next(obs for obs in result.observations if obs.error_info is not None)
    after_load: dict[str, Any] = next(
        (item for item in rounds if item["round"] == 2),
        {"available": [], "loaded": []},
    )
    activated = sorted(
        name for name in after_load["available"] if name in {"add_note", "delete_note"}
    )
    return {
        "answer": result.text,
        "visible_initial": visible_initial,
        "search_hits": search_hits,
        "loaded_groups": after_load["loaded"],
        "activated": activated,
        "target_names": result.tools_used,
        "call_names": [obs.call.name for obs in result.observations],
        "trace_tools": [run.tool for run in runs],
        "bad_args_code": bad_obs.error_info.code if bad_obs.error_info else "",
        "loader_calls": len(loader_calls),
        "selector_rounds": len(rounds),
        "add_note_calls": add_note.calls,
        "delete_note_calls": delete_note.calls,
        "metadata": {
            "title": add_note.title,
            "group": add_note.group,
            "tags": list(add_note.tags),
            "when_to_use": add_note.when_to_use,
            "mutating": add_note.mutating,
        },
    }
