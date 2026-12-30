"""Lazy tool catalog: groups, search, selective activation and invocation.

`DeferredToolGroup` keeps a group's schemas out of the prompt until the model
asks for them. `ToolCatalog` builds on it with the pieces real multi-tool
apps need:

- **loaded vs active**: loading a group caches its tool pool, but only the
  names explicitly requested via `load_tools(group_id, tool_names=[...])`
  become visible to the model (`tool_names=None` keeps the old "load the
  whole group" behaviour);
- **search**: `search_tools` (or `catalog.search`) matches name/title/
  description/tags/keywords and returns compact records; an app-supplied
  `ranker` can add synonyms, stemming or embeddings;
- **invoke**: `invoke_tool` resolves any active/loaded/lazy/resolver tool by
  name, validates its arguments against the target schema and executes it
  through the regular instrumented tool path (budget, retry, timeout, trace);
- **selection**: a `tool_selector(ToolSelectionContext) -> ToolFilter | None`
  decides which tools are visible each round, keeping domain rules (e.g.
  Russian keyword routing) in the application.

    catalog = ToolCatalog(
        tools=[doc_describe],
        groups=[DeferredToolGroup(...)],
        ranker=my_ranker,
        resolver=my_resolver,
    )
    loop = ToolLoop(system=..., tools=[], catalog=catalog)
    result = await loop.run(context, user=...)
"""

from __future__ import annotations

import inspect
import json
import re
from collections.abc import Awaitable, Callable, Collection, Sequence
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel

from .base import Tool
from .contracts import ToolError, ToolOutput
from .runlog import execute_tool
from .validation import validate_json_schema

ToolLoader = Callable[[], Sequence[Tool] | Awaitable[Sequence[Tool]]]
ToolRanker = Callable[[str, Sequence[Tool]], Sequence[Tool] | Sequence[str]]
ToolResolver = Callable[[str], Tool | Awaitable[Tool | None] | None]
ToolItemFormatter = Callable[[dict[str, Any]], dict[str, Any]]


class DeferredToolGroup(BaseModel):
    """A named group of tools whose schemas stay out of the prompt until loaded.

    `title`/`tags`/`keywords`/`when_to_use` are optional catalog metadata
    (used by search/filtering); `display_name`/`description` remain the
    original required fields.
    """

    model_config = {"arbitrary_types_allowed": True}

    group_id: str
    display_name: str
    description: str
    tool_names: Sequence[str]
    loader: ToolLoader
    title: str = ""
    tags: tuple[str, ...] = ()
    keywords: tuple[str, ...] = ()
    when_to_use: str = ""


class ToolCatalogError(ValueError):
    """Structured catalog failure (`code` mirrors a `ToolError.code`)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _as_str_tuple(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        return (value,) if value else ()
    try:
        return tuple(str(item) for item in value if str(item))
    except TypeError:
        return ()


def _casefold(value: Any) -> str:
    return str(value or "").casefold()


def _tool_tags(tool: Tool, group: DeferredToolGroup | None = None) -> frozenset[str]:
    raw = set(_as_str_tuple(getattr(tool, "tags", ())))
    if group is not None:
        raw.update(_as_str_tuple(group.tags))
    return frozenset(item.casefold() for item in raw if item)


def _tool_keywords(
    tool: Tool, group: DeferredToolGroup | None = None
) -> frozenset[str]:
    raw = set(_as_str_tuple(getattr(tool, "keywords", ())))
    if group is not None:
        raw.update(_as_str_tuple(group.keywords))
    return frozenset(item.casefold() for item in raw if item)


@dataclass(frozen=True)
class ToolFilter:
    """Visibility filter returned by a `tool_selector`.

    Empty fields mean "no restriction". `include` is an allow-list when
    non-empty; `exclude` always removes matching names. Filtering applies to
    catalog-managed content tools; built-ins (`load_tools`, `search_tools`,
    `invoke_tool`) stay visible so the model can still discover and load
    tools.
    """

    groups: Collection[str] = frozenset()
    include_tags: Collection[str] = frozenset()
    exclude_tags: Collection[str] = frozenset()
    include: Sequence[str] = ()
    exclude: Sequence[str] = ()

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "groups",
            frozenset(item for item in _as_str_tuple(self.groups) if item)
            if isinstance(self.groups, str)
            else frozenset(str(item) for item in self.groups),
        )
        object.__setattr__(
            self,
            "include_tags",
            frozenset(str(item) for item in self.include_tags),
        )
        object.__setattr__(
            self,
            "exclude_tags",
            frozenset(str(item) for item in self.exclude_tags),
        )
        object.__setattr__(
            self,
            "include",
            (self.include,) if isinstance(self.include, str) else tuple(self.include),
        )
        object.__setattr__(
            self,
            "exclude",
            (self.exclude,) if isinstance(self.exclude, str) else tuple(self.exclude),
        )


@dataclass(frozen=True)
class ToolSelectionObservation:
    """Compact view of one prior tool call for a `tool_selector`."""

    tool: str
    result: str = ""
    ok: bool = True
    error: str = ""


@dataclass(frozen=True)
class ToolSelectionContext:
    """What a `tool_selector` sees when choosing tools for a round."""

    #: 1-based loop round number.
    round: int
    #: The loop's user prompt/goal (best effort; empty for raw messages).
    query: str = ""
    #: Compact prior tool observations in call order.
    observations: tuple[ToolSelectionObservation, ...] = ()
    #: Names currently active in the catalog (before the filter).
    available: tuple[str, ...] = ()
    #: Group ids already loaded (pool cached).
    loaded_groups: tuple[str, ...] = ()


ToolSelector = Callable[
    [ToolSelectionContext], ToolFilter | None | Awaitable[ToolFilter | None]
]


class ToolCatalog:
    """A per-run lazy catalog over base tools and `DeferredToolGroup`s.

    Instances hold run state (`loaded` pools / `active` tools). Long-lived
    loops fork a fresh instance per run via `fork()`, so a single configured
    catalog object can safely be shared by a `ToolUse` step across concurrent
    produces.
    """

    def __init__(
        self,
        tools: Sequence[Tool] | dict[str, Tool] = (),
        groups: Sequence[DeferredToolGroup] = (),
        *,
        ranker: ToolRanker | None = None,
        resolver: ToolResolver | None = None,
        search: bool = True,
        invoke: bool = True,
        formatter: ToolItemFormatter | None = None,
    ) -> None:
        base = (
            dict(tools)
            if isinstance(tools, dict)
            else {tool.name: tool for tool in tools}
        )
        self._base: dict[str, Tool] = base
        self._groups: list[DeferredToolGroup] = list(groups)
        self._group_by_id: dict[str, DeferredToolGroup] = {}
        for group in self._groups:
            if group.group_id in self._group_by_id:
                raise ValueError(f"ToolCatalog: duplicate group_id {group.group_id!r}")
            self._group_by_id[group.group_id] = group
        self._ranker = ranker
        self._resolver = resolver
        self._formatter = formatter
        self._search_enabled = bool(search)
        self._invoke_enabled = bool(invoke)
        self._loaded: dict[str, dict[str, Tool]] = {}
        self._activated: dict[str, Tool] = {}
        self._activated_groups: dict[str, str] = {}
        self._resolved: dict[str, Tool] = {}
        self._builtins: dict[str, Tool] = {}
        if self._search_enabled:
            self._reserve("search_tools", "search_tools is enabled")
            self._builtins["search_tools"] = _SearchToolsTool(self)
        if self._invoke_enabled:
            self._reserve("invoke_tool", "invoke_tool is enabled")
            self._builtins["invoke_tool"] = _InvokeTool(self)
        if self._groups:
            self._reserve("load_tools", "deferred groups are present")
            self._builtins["load_tools"] = _LoadToolsTool(self)

    def _reserve(self, name: str, reason: str) -> None:
        if name in self._base:
            raise ValueError(
                f"tool name {name!r} is reserved when {reason}; "
                "rename the tool or disable that catalog feature"
            )

    def fork(
        self, *, extra_tools: Sequence[Tool] | dict[str, Tool] = ()
    ) -> ToolCatalog:
        """Fresh-state copy with the same config plus optional base tools."""
        extras = (
            dict(extra_tools)
            if isinstance(extra_tools, dict)
            else {tool.name: tool for tool in extra_tools}
        )
        merged = dict(self._base)
        for name, tool in extras.items():
            if name in merged and merged[name] is not tool:
                raise ValueError(f"ToolCatalog: duplicate tool name {name!r}")
            merged[name] = tool
        return ToolCatalog(
            tools=merged,
            groups=self._groups,
            ranker=self._ranker,
            resolver=self._resolver,
            search=self._search_enabled,
            invoke=self._invoke_enabled,
            formatter=self._formatter,
        )

    # -- inspection -----------------------------------------------------

    @property
    def groups(self) -> tuple[DeferredToolGroup, ...]:
        return tuple(self._groups)

    @property
    def base_tools(self) -> dict[str, Tool]:
        return dict(self._base)

    @property
    def active_tools(self) -> dict[str, Tool]:
        """Base + activated content tools (no catalog built-ins)."""
        merged = {
            name: tool
            for name, tool in self._base.items()
            if getattr(tool, "visible_to_llm", True)
        }
        for name, tool in self._activated.items():
            if getattr(tool, "visible_to_llm", True):
                merged[name] = tool
        return merged

    @property
    def loaded_group_ids(self) -> tuple[str, ...]:
        return tuple(self._loaded)

    @property
    def loaded_tools(self) -> dict[str, Tool]:
        out: dict[str, Tool] = {}
        for pool in self._loaded.values():
            out.update(pool)
        return out

    @property
    def builtin_names(self) -> tuple[str, ...]:
        return tuple(self._builtins)

    def is_loaded(self, group_id: str) -> bool:
        return group_id in self._loaded

    def peek(self, name: str) -> Tool | None:
        """Sync lookup among base, activated, loaded and resolved tools."""
        for source in (self._base, self._activated):
            tool = source.get(name)
            if tool is not None and getattr(tool, "visible_to_llm", True):
                return tool
        for pool in self._loaded.values():
            tool = pool.get(name)
            if tool is not None and getattr(tool, "visible_to_llm", True):
                return tool
        tool = self._resolved.get(name)
        if tool is not None and getattr(tool, "visible_to_llm", True):
            return tool
        return None

    def active_names(self) -> tuple[str, ...]:
        names: set[str] = set(self.active_tools)
        names.update(self._builtins)
        return tuple(sorted(names))

    def known_names(self) -> tuple[str, ...]:
        names = set(self._base)
        names.update(self._activated)
        for pool in self._loaded.values():
            names.update(pool)
        for group in self._groups:
            names.update(str(item) for item in group.tool_names)
        names.update(self._resolved)
        return tuple(sorted(names))

    def unknown_tool_message(self, name: str) -> str:
        known = self.known_names()
        related = [item for item in known if name in item or item in name][:10]
        suffix = f" Similar: {', '.join(related)}." if related else ""
        if not related and known:
            suffix = f" Available: {', '.join(known[:20])}."
        return f"Unknown tool {name!r}.{suffix}"

    def _group_for_tool(self, tool: Tool) -> DeferredToolGroup | None:
        group = getattr(tool, "group", "")
        if isinstance(group, str) and group in self._group_by_id:
            return self._group_by_id[group]
        return None

    def _candidate_entries(self) -> list[tuple[Tool, str]]:
        """Visible content tools with their source group id."""
        entries: dict[str, tuple[Tool, str]] = {}
        for name, tool in self._base.items():
            if getattr(tool, "visible_to_llm", True):
                entries[name] = (tool, str(getattr(tool, "group", "") or ""))
        for group_id, pool in self._loaded.items():
            for name, tool in pool.items():
                if getattr(tool, "visible_to_llm", True) and name not in entries:
                    entries[name] = (tool, group_id)
        for name, tool in self._activated.items():
            if getattr(tool, "visible_to_llm", True):
                entries[name] = (tool, self._activated_groups.get(name, ""))
        for name, tool in self._resolved.items():
            if getattr(tool, "visible_to_llm", True) and name not in entries:
                entries[name] = (tool, str(getattr(tool, "group", "") or ""))
        return list(entries.values())

    def _passes_filter(
        self, tool: Tool, source_group: str, tool_filter: ToolFilter | None
    ) -> bool:
        if tool_filter is None:
            return True
        group_obj = self._group_by_id.get(source_group)
        if tool_filter.groups:
            wanted = {item.casefold() for item in tool_filter.groups if item}
            groups = {
                _casefold(getattr(tool, "group", "")),
                _casefold(source_group),
            }
            if group_obj is not None:
                groups.update(
                    {
                        _casefold(group_obj.group_id),
                        _casefold(group_obj.display_name),
                        _casefold(group_obj.title),
                    }
                )
            groups.discard("")
            if not (wanted & groups):
                return False
        tags = _tool_tags(tool, group_obj)
        include_tags = {item.casefold() for item in tool_filter.include_tags if item}
        if include_tags and not (tags & include_tags):
            return False
        exclude_tags = {item.casefold() for item in tool_filter.exclude_tags if item}
        if exclude_tags and (tags & exclude_tags):
            return False
        if tool_filter.include and tool.name not in tool_filter.include:
            return False
        return not (tool_filter.exclude and tool.name in tool_filter.exclude)

    def visible_tools(self, tool_filter: ToolFilter | None = None) -> dict[str, Tool]:
        """Tools currently visible to the model (built-ins always included)."""
        merged: dict[str, Tool] = {}
        for name, tool in self._base.items():
            source = str(getattr(tool, "group", "") or "")
            if getattr(tool, "visible_to_llm", True) and self._passes_filter(
                tool, source, tool_filter
            ):
                merged[name] = tool
        for name, tool in self._activated.items():
            source = self._activated_groups.get(name, "")
            if getattr(tool, "visible_to_llm", True) and self._passes_filter(
                tool, source, tool_filter
            ):
                merged[name] = tool
        merged.update(self._builtins)
        return merged

    # -- search ---------------------------------------------------------

    def group_counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for group in self._groups:
            counts[group.group_id] = counts.get(group.group_id, 0) + len(
                group.tool_names
            )
        for tool in self._base.values():
            if not getattr(tool, "visible_to_llm", True):
                continue
            group_name = str(getattr(tool, "group", "") or "")
            if group_name:
                counts[group_name] = counts.get(group_name, 0) + 1
        return dict(sorted(counts.items()))

    def _search_haystack(self, tool: Tool, source_group: str) -> str:
        group_obj = self._group_by_id.get(source_group) or self._group_for_tool(tool)
        parts: list[str] = [
            tool.name,
            str(getattr(tool, "title", "") or ""),
            tool.description,
            str(getattr(tool, "when_to_use", "") or ""),
            str(getattr(tool, "group", "") or ""),
            source_group,
            *_tool_tags(tool, group_obj),
            *_tool_keywords(tool, group_obj),
        ]
        if group_obj is not None:
            parts.extend(
                [
                    group_obj.group_id,
                    group_obj.display_name,
                    group_obj.title or "",
                    group_obj.description,
                    group_obj.when_to_use or "",
                    *_as_str_tuple(group_obj.tags),
                    *_as_str_tuple(group_obj.keywords),
                ]
            )
        return _casefold(" ".join(part for part in parts if part))

    def _ranked_entries(
        self,
        query: str,
        group: str | None,
        tags: Sequence[str],
    ) -> list[tuple[Tool, str]]:
        group_key = _casefold(group).strip()
        tag_keys = {str(tag).casefold() for tag in tags if str(tag)}
        filtered: list[tuple[Tool, str]] = []
        for tool, source in self._candidate_entries():
            group_obj = self._group_by_id.get(source) or self._group_for_tool(tool)
            if group_key:
                groups = {
                    _casefold(getattr(tool, "group", "")),
                    _casefold(source),
                }
                if group_obj is not None:
                    groups.update(
                        {
                            _casefold(group_obj.group_id),
                            _casefold(group_obj.display_name),
                            _casefold(group_obj.title),
                        }
                    )
                groups.discard("")
                if group_key not in groups:
                    continue
            if tag_keys:
                tool_tag_keys = _tool_tags(tool, group_obj)
                if not tag_keys <= tool_tag_keys:
                    continue
            filtered.append((tool, source))

        if self._ranker is not None:
            candidates = [tool for tool, _ in filtered]
            ranked = list(self._ranker(query, candidates))
            by_name = {tool.name: (tool, source) for tool, source in filtered}
            result: list[tuple[Tool, str]] = []
            seen: set[str] = set()
            for item in ranked:
                name = item if isinstance(item, str) else getattr(item, "name", "")
                if not name or name in seen or name not in by_name:
                    continue
                seen.add(name)
                result.append(by_name[name])
            return result

        normalized = _casefold(query).strip()
        tokens = [
            token
            for token in re.split(r"[^\w]+", normalized, flags=re.UNICODE)
            if token
        ]
        scored: list[tuple[int, str, Tool, str]] = []
        for tool, source in filtered:
            haystack = self._search_haystack(tool, source)
            if normalized:
                if tokens:
                    hits = sum(1 for token in tokens if token in haystack)
                    if hits == 0:
                        continue
                    score = hits * 10
                    if normalized in haystack:
                        score += 5
                else:
                    if normalized not in haystack:
                        continue
                    score = 5
                name_key = _casefold(tool.name)
                title_key = _casefold(getattr(tool, "title", ""))
                if normalized == name_key:
                    score += 100
                elif normalized in name_key:
                    score += 20
                if title_key and normalized in title_key:
                    score += 10
            else:
                score = 0
            scored.append((score, tool.name, tool, source))
        scored.sort(key=lambda item: (-item[0], item[1]))
        return [(tool, source) for _, _, tool, source in scored]

    def _format_item(
        self, tool: Tool, source_group: str, include_schema: bool
    ) -> dict[str, Any]:
        group_obj = self._group_by_id.get(source_group) or self._group_for_tool(tool)
        group_name = str(getattr(tool, "group", "") or "")
        if not group_name and group_obj is not None:
            group_name = group_obj.group_id
        elif not group_name:
            group_name = source_group
        item: dict[str, Any] = {
            "name": tool.name,
            "title": str(getattr(tool, "title", "") or tool.name),
            "description": tool.description,
            "group": group_name,
            "tags": sorted(_tool_tags(tool, group_obj)),
            "keywords": sorted(_tool_keywords(tool, group_obj)),
            "when_to_use": str(getattr(tool, "when_to_use", "") or ""),
            "mutating": bool(getattr(tool, "mutating", False)),
            "requires_approval": bool(getattr(tool, "requires_approval", False)),
            "schema_version": str(getattr(tool, "schema_version", "") or ""),
            "parallel_safe": bool(getattr(tool, "parallel_safe", True)),
            "has_concurrency_key": getattr(tool, "concurrency_key", None) is not None,
            "timeout": getattr(tool, "timeout", None),
        }
        if include_schema:
            item["schema"] = getattr(tool, "schema", {}) or {}
        if self._formatter is not None:
            item = self._formatter(item)
        return item

    def search_result(
        self,
        query: str = "",
        group: str | None = None,
        tags: Sequence[str] = (),
        include_schema: bool = False,
        limit: int = 10,
    ) -> dict[str, Any]:
        if limit < 1:
            raise ValueError("limit must be >= 1")
        ranked = self._ranked_entries(query, group, tags)
        selected = ranked[:limit]
        items = [
            self._format_item(tool, source, include_schema) for tool, source in selected
        ]
        return {"total": len(ranked), "count": len(items), "items": items}

    def search(
        self,
        query: str = "",
        group: str | None = None,
        tags: Sequence[str] = (),
        include_schema: bool = False,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        """Search compact tool records (no JSON schemas by default)."""
        result = self.search_result(
            query,
            group=group,
            tags=tags,
            include_schema=include_schema,
            limit=limit,
        )
        items = result["items"]
        assert isinstance(items, list)
        return [item for item in items if isinstance(item, dict)]

    # -- loading / resolving -------------------------------------------

    async def _ensure_group_loaded(self, group: DeferredToolGroup) -> None:
        if group.group_id in self._loaded:
            return
        loaded = group.loader()
        if inspect.isawaitable(loaded):
            loaded = await loaded
        pool: dict[str, Tool] = {}
        for tool in loaded:
            if getattr(tool, "visible_to_llm", True):
                pool[tool.name] = tool
        self._loaded[group.group_id] = pool

    async def load(
        self,
        group_id: str,
        tool_names: Sequence[str] | None = None,
    ) -> list[Tool]:
        """Load a group and activate only `tool_names` (all if `None`)."""
        group = self._group_by_id.get(group_id)
        if group is None:
            available = ", ".join(item.group_id for item in self._groups)
            raise ToolCatalogError(
                "UNKNOWN_GROUP",
                f"Unknown tool group {group_id!r}. Available: {available}",
            )
        await self._ensure_group_loaded(group)
        pool = self._loaded[group_id]
        if tool_names is None:
            requested = list(pool)
        else:
            if isinstance(tool_names, str) or not isinstance(tool_names, (list, tuple)):
                raise ToolCatalogError(
                    "BAD_ARGS", "tool_names must be a list of strings"
                )
            requested = []
            for item in tool_names:
                if not isinstance(item, str) or not item:
                    raise ToolCatalogError(
                        "BAD_ARGS",
                        "tool_names must be a list of non-empty strings",
                    )
                requested.append(item)
            unknown = [name for name in requested if name not in pool]
            if unknown:
                names = ", ".join(sorted(pool)) or "(none)"
                raise ToolCatalogError(
                    "UNKNOWN_TOOL",
                    f"Unknown tool(s) {', '.join(unknown)!r} in group "
                    f"{group_id!r}. Available: {names}",
                )
        activated: list[Tool] = []
        for name in requested:
            tool = pool[name]
            self._activated[name] = tool
            self._activated_groups[name] = group_id
            activated.append(tool)
        return activated

    async def resolve(self, name: str) -> Tool | None:
        """Find a tool by name: active/loaded -> resolver -> lazy group."""
        if not name:
            return None
        direct = self.peek(name)
        if direct is not None:
            return direct
        if self._resolver is not None:
            resolved = self._resolver(name)
            if inspect.isawaitable(resolved):
                resolved = await resolved
            if resolved is not None and getattr(resolved, "visible_to_llm", True):
                self._resolved[name] = resolved
                return resolved
        for group in self._groups:
            if name in group.tool_names:
                await self._ensure_group_loaded(group)
                tool = self._loaded[group.group_id].get(name)
                if tool is not None and getattr(tool, "visible_to_llm", True):
                    return tool
        return None

    # -- prompt rendering ----------------------------------------------

    def render_groups(self) -> str:
        if not self._groups:
            return ""
        lines = [
            "Tool groups available on demand (schemas hidden until loaded, "
            "to save context):"
        ]
        for group in self._groups:
            label = group.title or group.display_name
            when = f" — {group.when_to_use}" if group.when_to_use else ""
            tags = (
                f" [tags: {', '.join(group.tags)}]" if _as_str_tuple(group.tags) else ""
            )
            loaded = " [loaded]" if self.is_loaded(group.group_id) else ""
            lines.append(
                f"- {group.group_id} — {label}: {group.description}"
                f"{when}{tags} ({len(group.tool_names)} tools: "
                f"{', '.join(str(name) for name in group.tool_names)}){loaded}"
            )
        return "\n".join(lines)

    def render_prompt(self) -> str:
        """Compact catalog block for a system prompt (no schemas)."""
        parts: list[str] = []
        active = self.active_tools
        if active:
            lines = ["Active tools:"]
            for name in sorted(active):
                tool = active[name]
                title = str(getattr(tool, "title", "") or name)
                group = str(getattr(tool, "group", "") or "")
                suffix = f" [{group}]" if group else ""
                hint = str(
                    getattr(tool, "when_to_use", "") or getattr(tool, "description", "")
                )
                lines.append(
                    f"- {name}{suffix}: {title}" + (f" — {hint}" if hint else "")
                )
            parts.append("\n".join(lines))
        groups_block = self.render_groups()
        if groups_block:
            parts.append(groups_block)
        return "\n".join(parts)


class _SearchToolsTool(Tool):
    """Built-in `search_tools` bridge for a `ToolCatalog`."""

    def __init__(self, catalog: ToolCatalog) -> None:
        self._catalog = catalog
        self.name = "search_tools"
        self.title = "Search tools"
        self.description = (
            "Search tools in the catalog by name, title, description, tags, "
            "keywords or when_to_use. Returns compact records; pass "
            "include_schema=true to get argument JSON Schemas."
        )
        self.group = "catalog"
        self.tags = ("catalog",)
        self.schema = {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Search query over tool metadata.",
                },
                "group": {
                    "type": "string",
                    "description": "Optional group filter.",
                },
                "tags": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional required tags.",
                },
                "include_schema": {
                    "type": "boolean",
                    "description": "Include the argument JSON Schema per match.",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 100,
                    "description": "Maximum number of matches (default 10).",
                },
            },
        }
        self.destructive = False
        self.parallel_safe = True
        self.progress = "Searching tools"

    async def execute(self, args: dict[str, Any]) -> ToolOutput:
        query = str(args.get("query") or "")
        group_value = args.get("group")
        group = (
            str(group_value) if isinstance(group_value, str) and group_value else None
        )
        raw_tags = args.get("tags") or []
        tags = [raw_tags] if isinstance(raw_tags, str) else list(raw_tags)
        include_schema = bool(args.get("include_schema", False))
        limit = int(args.get("limit", 10))
        page = self._catalog.search_result(
            query,
            group=group,
            tags=tags,
            include_schema=include_schema,
            limit=limit,
        )
        page["groups"] = self._catalog.group_counts()
        return ToolOutput(data=page)


class _LoadToolsTool(Tool):
    """Built-in `load_tools` bridge for deferred groups in a catalog."""

    def __init__(self, catalog: ToolCatalog) -> None:
        self._catalog = catalog
        self.name = "load_tools"
        self.title = "Load tool group"
        self.description = (
            "Load a deferred tool group by group_id to reveal its tool "
            "schemas. Pass tool_names=[...] to activate only the listed "
            "tools (tool_names=[] activates none; omit it to load the whole "
            "group). Available groups: "
            + "; ".join(
                f"{group.group_id} ({group.display_name}: {group.description}; "
                f"tools: {', '.join(str(name) for name in group.tool_names)})"
                for group in catalog.groups
            )
        )
        self.group = "catalog"
        self.tags = ("catalog",)
        self.schema = {
            "type": "object",
            "properties": {
                "group_id": {"type": "string"},
                "tool_names": {
                    "type": "array",
                    "items": {"type": "string"},
                },
            },
            "required": ["group_id"],
        }
        self.destructive = False
        self.parallel_safe = False
        self.progress = "Loading tools {group_id}"

    async def execute(self, args: dict[str, Any]) -> ToolOutput:
        group_id = str(args.get("group_id") or "")
        name_error = ""
        tool_names: list[str] | None = None
        if "tool_names" in args and args.get("tool_names") is not None:
            raw_names = args.get("tool_names")
            if isinstance(raw_names, str) or not isinstance(raw_names, (list, tuple)):
                name_error = "tool_names must be a list of strings"
            else:
                tool_names = [str(name) for name in raw_names]
        if name_error:
            return ToolOutput.failed(
                ToolError(code="BAD_ARGS", message=name_error, retryable=False)
            )
        try:
            activated = await self._catalog.load(group_id, tool_names)
        except ToolCatalogError as exc:
            return ToolOutput.failed(
                ToolError(code=exc.code, message=exc.message, retryable=False)
            )
        if activated:
            lines = [
                f"- {tool.name}: {tool.description}\n"
                f"  args: {json.dumps(tool.schema, ensure_ascii=False)}"
                for tool in activated
            ]
            detail = "Available tools:\n" + "".join(lines)
        elif tool_names is not None:
            detail = "No tools activated."
        else:
            detail = "Available tools:\n(none)"
        return ToolOutput(text=f"Loaded tool group {group_id!r}. {detail}")


class _InvokeTool(Tool):
    """Built-in `invoke_tool`: call any catalog tool by name.

    Not instrumented itself (`_reactifact_instrumented`), so the only
    `ToolRun` recorded is the target tool's real run.
    """

    _reactifact_instrumented = True

    def __init__(self, catalog: ToolCatalog) -> None:
        self._catalog = catalog
        self.name = "invoke_tool"
        self.title = "Invoke tool"
        self.description = (
            "Invoke a tool by name with JSON arguments. Resolves active, "
            "loaded, lazy or resolver-provided tools, validates arguments "
            "against the target schema and executes it through the normal "
            "tool path."
        )
        self.group = "catalog"
        self.tags = ("catalog",)
        self.schema = {
            "type": "object",
            "additionalProperties": False,
            "required": ["name"],
            "properties": {
                "name": {"type": "string", "minLength": 1},
                "arguments": {"type": "object"},
            },
        }
        self.destructive = False
        self.parallel_safe = False
        self.progress = "Calling tool {name}"

    async def execute(self, args: dict[str, Any]) -> ToolOutput:
        errors = validate_json_schema(self.schema, args)
        if errors:
            return ToolOutput.failed(
                ToolError(
                    code="BAD_ARGS",
                    message="Invalid arguments for tool 'invoke_tool': "
                    + "; ".join(errors),
                    retryable=False,
                )
            )
        name = args.get("name")
        if not isinstance(name, str) or not name:
            return ToolOutput.failed(
                ToolError(
                    code="BAD_ARGS",
                    message="'name' must be a non-empty string",
                    retryable=False,
                )
            )
        arguments = args.get("arguments", {})
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            return ToolOutput.failed(
                ToolError(
                    code="BAD_ARGS",
                    message="'arguments' must be an object",
                    retryable=False,
                )
            )
        target = await self._catalog.resolve(name)
        if target is None:
            return ToolOutput.failed(
                ToolError(
                    code="UNKNOWN_TOOL",
                    message=self._catalog.unknown_tool_message(name),
                    retryable=False,
                )
            )
        try:
            output = await execute_tool(target, dict(arguments))
        except Exception as exc:  # noqa: BLE001 — a tool failure is an observation
            return ToolOutput(
                error=f"{type(exc).__name__}: {exc}",
                invoked_tool=target.name,
            )
        update: dict[str, Any] = {"invoked_tool": target.name}
        if output.ok and output.llm_text is None and output.llm_data is None:
            compact = getattr(target, "compact_for_model", None)
            if callable(compact):
                compacted = compact(output.data)
                if compacted is not None:
                    update["llm_text"] = str(compacted)
        return output.model_copy(update=update)


__all__ = [
    "DeferredToolGroup",
    "ToolCatalog",
    "ToolCatalogError",
    "ToolFilter",
    "ToolItemFormatter",
    "ToolLoader",
    "ToolRanker",
    "ToolResolver",
    "ToolSelectionContext",
    "ToolSelectionObservation",
    "ToolSelector",
]
