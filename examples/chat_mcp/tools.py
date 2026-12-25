"""MCP tools exposed by the example; they share the chat catalog."""

from __future__ import annotations

import json

from reactifact.tools import tool

from .catalog import CATALOG


@tool(mutating=False, requires_approval=False)
async def search_catalog(query: str) -> str:
    """Search the demo catalog by item id or description."""
    matches = [
        f"{item_id}: {description}" for item_id, description in CATALOG.search(query)
    ]
    return json.dumps({"query": query, "matches": matches}, ensure_ascii=False)


@tool(mutating=False, requires_approval=False)
async def get_catalog_item(item_id: str) -> str:
    """Return one catalog item, or an application-level `{"error": ...}`."""
    description = CATALOG.get(item_id)
    if description is None:
        return json.dumps({"error": f"unknown item: {item_id}"})
    return json.dumps({"item_id": item_id, "description": description})
