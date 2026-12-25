"""Deterministic domain shared by the chat flow and the MCP tools."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass


@dataclass(frozen=True)
class Catalog:
    """A tiny in-memory product catalog (no LLM, no external service)."""

    items: Mapping[str, str]

    def search(self, query: str) -> list[tuple[str, str]]:
        needle = query.strip().lower()
        return [
            (item_id, description)
            for item_id, description in self.items.items()
            if needle in item_id.lower() or needle in description.lower()
        ]

    def get(self, item_id: str) -> str | None:
        return self.items.get(item_id.strip().lower())


CATALOG = Catalog(
    {
        "tea": "Green tea, loose leaf, 100 g",
        "mug": "Ceramic mug, 350 ml",
        "kettle": "Gooseneck kettle, 1 l",
        "filter": "Paper filters, 100 pcs",
    }
)
