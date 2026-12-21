"""ToolCatalog, selective load_tools, search/invoke built-ins and selectors."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

import pytest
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
    ToolCatalogError,
    ToolFilter,
    ToolSelectionContext,
    begin_tool_runs,
    end_tool_runs,
    tool_runs,
)
from reactifact.tools.use import ToolUse
from reactifact.tools.validation import validate_json_schema


class CapturingNativeLLM(LLMProvider):
    def __init__(self, bodies: list[dict]):
        self.bodies = list(bodies)
        self.tools_seen: list[list[str]] = []
        self.requests: list[LLMRequest] = []

    async def complete(self, request: LLMRequest) -> LLMResponse:
        self.requests.append(request)
        self.tools_seen.append(
            [
                item["function"]["name"]
                for item in request.extra.get("tools", [])
                if isinstance(item, dict)
            ]
        )
        body = (
            self.bodies.pop(0)
            if self.bodies
            else {"choices": [{"message": {"content": "done"}}]}
        )
        message = (body.get("choices") or [{}])[0].get("message", {})
        return LLMResponse(text=message.get("content", "") or "", raw=body)

    async def stream(self, request: LLMRequest) -> AsyncIterator[LLMResponseChunk]:
        yield LLMResponseChunk(text="")


class CapturingJSONLLM(LLMProvider):
    def __init__(self, responses: list[str]):
        self.responses = list(responses)
        self.prompts: list[str] = []

    async def complete(self, request: LLMRequest) -> LLMResponse:
        self.prompts.append(
            "\n".join(str(message.content) for message in request.messages)
        )
        text = (
            self.responses.pop(0)
            if self.responses
            else '{"type":"answer","text":"done"}'
        )
        return LLMResponse(text=text)

    async def stream(self, request: LLMRequest) -> AsyncIterator[LLMResponseChunk]:
        yield LLMResponseChunk(text="")


def _tool_call(call_id: str, name: str, args: dict[str, Any]) -> dict:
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


def _answer(text: str) -> dict:
    return {"choices": [{"message": {"content": text}}]}


def _context(llm: LLMProvider) -> Context:
    return Context(resources=RuntimeResources(llm=llm))


class PaintTool(Tool):
    name = "paint"
    description = "Paint elements."
    title = "Paint elements"
    group = "edit"
    tags = ("revit", "paint")
    keywords = ("colorize", "покрасить")
    when_to_use = "when recoloring elements"
    mutating = True
    requires_approval = True
    schema_version = "1"
    schema = {
        "type": "object",
        "required": ["color"],
        "additionalProperties": False,
        "properties": {
            "color": {"type": "string", "minLength": 1},
            "count": {"type": "integer", "minimum": 1, "default": 1},
        },
    }

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.max_observation_chars = 4

    async def execute(self, args: dict[str, Any]) -> ToolOutput:
        self.calls.append(args)
        return ToolOutput(
            text=f"painted {args['color']} x{args.get('count', 1)}",
            data={"color": args["color"]},
        )

    def compact_for_model(self, data: Any) -> str | None:
        return f"compact:{data.get('color')}"


@tool(
    title="Read elements",
    group="query",
    tags=["revit", "read"],
    keywords=["inspect"],
    when_to_use="when reading elements",
)
async def read_elements(limit: int = 5) -> str:
    """Read elements from the model."""
    return f"read:{limit}"


def _group(loader_calls: list[int]) -> DeferredToolGroup:
    @tool(title="Lazy A", group="lazy", tags=["lazy"], keywords=["alpha"])
    async def lazy_a(q: str) -> str:
        """Lazy tool A."""
        return f"a:{q}"

    @tool(title="Lazy B", group="lazy", tags=["lazy"], keywords=["beta"])
    async def lazy_b(q: str) -> str:
        """Lazy tool B."""
        return f"b:{q}"

    def loader() -> list[Tool]:
        loader_calls.append(1)
        return [lazy_a, lazy_b]

    return DeferredToolGroup(
        group_id="g1",
        display_name="Group 1",
        description="Lazy group",
        title="Lazy group title",
        tool_names=["lazy_a", "lazy_b"],
        loader=loader,
        tags=("lazy",),
        keywords=("deferred",),
        when_to_use="when lazy work is needed",
    )


def test_tool_metadata_on_function_tool_and_defaults() -> None:
    assert read_elements.title == "Read elements"
    assert read_elements.group == "query"
    assert read_elements.tags == ("revit", "read")
    assert read_elements.keywords == ("inspect",)
    assert read_elements.when_to_use == "when reading elements"
    assert read_elements.mutating is False
    assert read_elements.schema_version == ""

    @tool
    async def plain() -> str:
        """Plain tool."""
        return "ok"

    assert plain.title == ""
    assert plain.group == ""
    assert plain.tags == ()
    assert plain.requires_approval is False


def test_catalog_selective_load_tools_and_errors() -> None:
    loader_calls: list[int] = []
    group = _group(loader_calls)
    assert group.title == "Lazy group title"
    assert group.tags == ("lazy",)
    catalog = ToolCatalog(groups=[group])
    assert set(catalog.visible_tools()) == {
        "load_tools",
        "search_tools",
        "invoke_tool",
    }

    load_tool = catalog.visible_tools()["load_tools"]
    search_tool = catalog.visible_tools()["search_tools"]

    out = asyncio.run(load_tool.execute({"group_id": "g1", "tool_names": []}))
    assert out.ok and "No tools activated" in out.text
    assert loader_calls == [1]
    assert catalog.loaded_group_ids == ("g1",)
    assert "lazy_a" not in catalog.visible_tools()
    assert "lazy_b" not in catalog.visible_tools()

    # Loaded pools are searchable even before activation (no schemas yet).
    found = asyncio.run(search_tool.execute({"query": "Lazy"}))
    assert found.data["total"] == 2
    assert all("schema" not in item for item in found.data["items"])

    bad = asyncio.run(load_tool.execute({"group_id": "g1", "tool_names": ["nope"]}))
    assert not bad.ok
    assert bad.error_info is not None
    assert bad.error_info.code == "UNKNOWN_TOOL"
    assert "nope" in bad.error_info.message
    assert "lazy_a" not in catalog.visible_tools()

    first = asyncio.run(load_tool.execute({"group_id": "g1", "tool_names": ["lazy_a"]}))
    assert first.ok and "lazy_a" in first.text and "lazy_b" not in first.text
    assert "lazy_a" in catalog.visible_tools()
    assert "lazy_b" not in catalog.visible_tools()
    assert loader_calls == [1]

    second = asyncio.run(
        load_tool.execute({"group_id": "g1", "tool_names": ["lazy_b"]})
    )
    assert second.ok and "lazy_b" in second.text
    assert {"lazy_a", "lazy_b"} <= set(catalog.visible_tools())
    assert loader_calls == [1]

    with pytest.raises(ToolCatalogError) as exc_info:
        asyncio.run(catalog.load("missing"))
    assert exc_info.value.code == "UNKNOWN_GROUP"

    unknown_group = asyncio.run(load_tool.execute({"group_id": "missing"}))
    assert unknown_group.error_info is not None
    assert unknown_group.error_info.code == "UNKNOWN_GROUP"


def test_catalog_search_ranker_formatter_filters_and_prompt() -> None:
    hidden = PaintTool()
    hidden.name = "secret"
    hidden.llm_visible = False

    seen_queries: list[tuple[str, list[str]]] = []

    def ranker(query: str, candidates: Any) -> list[str]:
        names = [tool.name for tool in candidates]
        seen_queries.append((query, names))
        matched = [
            name for name in names if query.casefold() in name.casefold()
        ] or names
        return list(reversed(matched))

    def formatter(item: dict[str, Any]) -> dict[str, Any]:
        return {**item, "localized": f"RU:{item['name']}"}

    loader_calls: list[int] = []
    group = _group(loader_calls)
    catalog = ToolCatalog(
        tools=[PaintTool(), read_elements, hidden],
        groups=[group],
        ranker=ranker,
        formatter=formatter,
        invoke=False,
    )
    records = catalog.search("paint")
    assert [item["name"] for item in records] == ["paint"]
    record = records[0]
    assert record["title"] == "Paint elements"
    assert record["group"] == "edit"
    assert record["tags"] == ["paint", "revit"]
    assert record["keywords"] == ["colorize", "покрасить"]
    assert record["when_to_use"] == "when recoloring elements"
    assert record["mutating"] is True
    assert record["requires_approval"] is True
    assert record["schema_version"] == "1"
    assert record["localized"] == "RU:paint"
    assert "schema" not in record
    assert seen_queries[-1][0] == "paint"
    assert "paint" in seen_queries[-1][1]
    assert "secret" not in seen_queries[-1][1]

    with_schema = catalog.search("paint", include_schema=True)
    assert with_schema[0]["schema"]["required"] == ["color"]

    # group/tags filters and internal exclusion
    assert [item["name"] for item in catalog.search("", group="edit")] == ["paint"]
    assert catalog.search("", tags=("revit",))[0]["name"] == "read_elements"
    assert all(item["name"] != "secret" for item in catalog.search("secret"))
    assert catalog.search("paint", limit=1)[0]["name"] == "paint"
    assert catalog.search("paint", tags=("nope",)) == []

    # ranker sees group candidates after loading; query/metadata includes group
    asyncio.run(catalog.load("g1"))
    ranked = catalog.search("lazy")
    assert [item["name"] for item in ranked] == ["lazy_b", "lazy_a"]
    assert "lazy_a" in seen_queries[-1][1]
    assert "lazy_b" in seen_queries[-1][1]

    prompt = catalog.render_prompt()
    assert "paint" in prompt and "Paint elements" in prompt
    assert "g1" in prompt and "Lazy group title" in prompt
    assert "lazy_a" in prompt
    assert '"required"' not in prompt


def test_catalog_resolver_invoke_validation_and_lazy_resolution() -> None:
    paint = PaintTool()
    resolved: list[str] = []

    def resolver(name: str) -> Tool | None:
        resolved.append(name)
        return paint if name == "paint" else None

    async def failing_loader() -> list[Tool]:
        raise AssertionError("resolver must win over the lazy group loader")

    shadow_group = DeferredToolGroup(
        group_id="g1",
        display_name="Group",
        description="Group",
        tool_names=["paint"],
        loader=failing_loader,
    )
    catalog = ToolCatalog(
        tools=[],
        groups=[shadow_group],
        resolver=resolver,
        search=False,
        invoke=True,
    )
    invoke = catalog.visible_tools()["invoke_tool"]
    out = asyncio.run(invoke.execute({"name": "paint", "arguments": {"color": "red"}}))
    assert out.ok
    assert out.invoked_tool == "paint"
    assert out.data == {"color": "red"}
    assert out.llm_text == "compact:red"
    assert paint.calls == [{"color": "red"}]
    assert resolved == ["paint"]

    bad = asyncio.run(invoke.execute({"name": "paint", "arguments": {"color": ""}}))
    assert not bad.ok and bad.error_info is not None
    assert bad.error_info.code == "BAD_ARGS"
    assert bad.invoked_tool == "paint"
    assert len(paint.calls) == 1
    extra = asyncio.run(
        invoke.execute(
            {
                "name": "paint",
                "arguments": {"color": "red", "unknown": 1},
            }
        )
    )
    assert extra.error_info is not None
    assert extra.error_info.code == "BAD_ARGS"

    missing = asyncio.run(invoke.execute({"name": "missing"}))
    assert missing.error_info is not None
    assert missing.error_info.code == "UNKNOWN_TOOL"

    # Lazy resolution loads the pool without activating the tool.
    lazy_calls: list[int] = []
    lazy_group = _group(lazy_calls)
    lazy_catalog = ToolCatalog(groups=[lazy_group], invoke=True)
    target = asyncio.run(lazy_catalog.resolve("lazy_a"))
    assert target is not None and target.name == "lazy_a"
    assert lazy_calls == [1]
    assert "lazy_a" not in lazy_catalog.visible_tools()
    lazy_out = asyncio.run(
        lazy_catalog.visible_tools()["invoke_tool"].execute(
            {"name": "lazy_a", "arguments": {"q": "x"}}
        )
    )
    assert lazy_out.invoked_tool == "lazy_a"
    assert lazy_out.text == "a:x"

    # Fresh fork isolates loaded/active state.
    fork = lazy_catalog.fork()
    assert fork.loaded_group_ids == ()
    assert "lazy_a" not in fork.visible_tools()


def test_raw_tool_and_function_tool_argument_validation() -> None:
    paint = PaintTool()
    out = asyncio.run(paint.execute({"color": 123}))
    assert not out.ok and out.error_info is not None
    assert out.error_info.code == "BAD_ARGS"
    assert "color" in out.error_info.message
    assert paint.calls == []

    missing = asyncio.run(paint.execute({}))
    assert missing.error_info is not None
    assert missing.error_info.code == "BAD_ARGS"

    assert asyncio.run(paint.execute({"color": "red"})).ok
    assert paint.calls == [{"color": "red"}]

    fn_bad = asyncio.run(read_elements.execute({"limit": "not-int"}))
    assert not fn_bad.ok and fn_bad.error_info is not None
    assert fn_bad.error_info.code == "BAD_ARGS"
    assert fn_bad.error_info.retryable is False
    assert asyncio.run(read_elements.execute({"limit": 2})).text == "read:2"

    nested_schema = {
        "type": "object",
        "required": ["mode"],
        "additionalProperties": False,
        "properties": {
            "mode": {"enum": ["a", "b"]},
            "nested": {"$ref": "#/$defs/nested"},
            "choice": {"anyOf": [{"type": "integer"}, {"type": "string"}]},
            "items": {"type": "array", "items": {"type": "string"}, "minItems": 1},
            "factor": {"type": "number", "exclusiveMinimum": 0, "multipleOf": 0.5},
        },
        "$defs": {
            "nested": {
                "type": "object",
                "required": ["name"],
                "properties": {"name": {"type": "string", "pattern": "^[a-z]+$"}},
            }
        },
    }
    assert validate_json_schema(nested_schema, {"mode": "a"}) == []
    errors = validate_json_schema(
        nested_schema,
        {
            "mode": "c",
            "nested": {"name": "BAD"},
            "choice": True,
            "items": [],
            "factor": 0,
            "extra": 1,
        },
    )
    joined = "\n".join(errors)
    assert "mode" in joined
    assert "nested.name" in joined
    assert "choice" in joined
    assert "items" in joined
    assert "factor" in joined
    assert "extra" in joined

    class NestedTool(Tool):
        name = "nested"
        description = "Nested schema"
        schema = nested_schema

        async def execute(self, args: dict[str, Any]) -> ToolOutput:
            return ToolOutput(text="ok")

    bad = asyncio.run(NestedTool().execute({"mode": "nope"}))
    assert bad.error_info is not None and bad.error_info.code == "BAD_ARGS"


def test_run_tool_loop_invoke_tool_names_observation_and_trace() -> None:
    paint = PaintTool()
    catalog = ToolCatalog(tools=[paint], invoke=True, search=False)
    llm = CapturingNativeLLM(
        [
            _tool_call(
                "call-paint",
                "invoke_tool",
                {"name": "paint", "arguments": {"color": "red"}},
            ),
            _answer("done"),
        ]
    )
    events: list[tuple[str, dict[str, Any]]] = []

    def on_event(name: str, payload: dict[str, Any]) -> None:
        events.append((name, payload))

    token = begin_tool_runs()
    try:
        result = asyncio.run(
            run_tool_loop(
                _context(llm),
                system="s",
                user="u",
                tools=[],
                catalog=catalog,
                on_event=on_event,
            )
        )
        runs = tool_runs()
    finally:
        end_tool_runs(token)

    assert result.text == "done"
    assert paint.calls == [{"color": "red"}]
    assert result.tools_used == ["paint"]
    observation = result.observations[0]
    assert observation.call.name == "invoke_tool"
    assert observation.call.id == "call-paint"
    assert observation.name == "paint"
    assert observation.target_tool == "paint"
    assert observation.model_output == "compact:red"
    assert observation.output == "painted red x1"
    # target tool's max_observation_chars applies to the model-facing message
    tool_message = next(
        message for message in result.messages if message.get("role") == "tool"
    )
    assert tool_message["tool_call_id"] == "call-paint"
    assert "truncated" in tool_message["content"]
    # exactly one ToolRun, for the real target tool
    assert [(run.tool, run.ok) for run in runs] == [("paint", True)]
    result_events = [payload for name, payload in events if name == "tool_result"]
    assert result_events[0]["tool"] == "paint"
    assert "paint" in llm.tools_seen[0]


def test_run_tool_loop_selective_load_and_selector_per_round() -> None:
    loader_calls: list[int] = []
    group = _group(loader_calls)
    catalog = ToolCatalog(tools=[PaintTool(), read_elements], groups=[group])
    llm = CapturingNativeLLM(
        [
            _tool_call(
                "1",
                "load_tools",
                {"group_id": "g1", "tool_names": ["lazy_a"]},
            ),
            _tool_call("2", "lazy_a", {"q": "x"}),
            _answer("ok"),
        ]
    )
    result = asyncio.run(
        run_tool_loop(
            _context(llm),
            system="s",
            user="do something",
            tools=[],
            catalog=catalog,
        )
    )
    assert result.text == "ok"
    assert result.tools_used == ["load_tools", "lazy_a"]
    assert loader_calls == [1]
    assert "lazy_a" not in llm.tools_seen[0]
    assert "lazy_b" not in llm.tools_seen[0]
    assert "lazy_a" in llm.tools_seen[1]
    assert "lazy_b" not in llm.tools_seen[1]
    assert "lazy_a" in llm.tools_seen[2]
    assert "lazy_b" not in llm.tools_seen[2]

    seen_contexts: list[ToolSelectionContext] = []

    async def selector(ctx: ToolSelectionContext) -> ToolFilter | None:
        seen_contexts.append(ctx)
        if ctx.round == 1:
            return ToolFilter(groups={"edit"}, include_tags={"revit"})
        if ctx.round == 2:
            return ToolFilter(include=("read_elements",))
        return ToolFilter(exclude_tags={"revit"})

    selector_llm = CapturingNativeLLM([_answer("fine"), _answer("fine")])
    selector_result = asyncio.run(
        run_tool_loop(
            _context(selector_llm),
            system="s",
            user="route me",
            tools=[],
            catalog=ToolCatalog(tools=[PaintTool(), read_elements]),
            tool_selector=selector,
        )
    )
    assert selector_result.text == "fine"
    assert [ctx.round for ctx in seen_contexts] == [1]
    assert seen_contexts[0].query == "route me"
    visible_round1 = set(selector_llm.tools_seen[0])
    assert "paint" in visible_round1
    assert "read_elements" not in visible_round1
    assert {"invoke_tool", "search_tools"} <= visible_round1

    # Multi-round selector context carries prior observations and changes tools.
    ctx_rounds: list[ToolSelectionContext] = []
    multi_llm = CapturingNativeLLM(
        [
            _tool_call("1", "read_elements", {"limit": 1}),
            _answer("done"),
        ]
    )

    def multi_selector(ctx: ToolSelectionContext) -> ToolFilter | None:
        ctx_rounds.append(ctx)
        if ctx.round == 1:
            return ToolFilter(include=("read_elements",))
        return ToolFilter(include=("paint",))

    multi = asyncio.run(
        run_tool_loop(
            _context(multi_llm),
            system="s",
            user="go",
            tools=[],
            catalog=ToolCatalog(tools=[PaintTool(), read_elements]),
            tool_selector=multi_selector,
        )
    )
    assert multi.text == "done"
    assert [ctx.round for ctx in ctx_rounds] == [1, 2]
    assert ctx_rounds[1].observations
    assert ctx_rounds[1].observations[0].tool == "read_elements"
    assert ctx_rounds[1].observations[0].result == "read:1"
    assert "read_elements" in multi_llm.tools_seen[0]
    assert "paint" not in multi_llm.tools_seen[0]
    assert "paint" in multi_llm.tools_seen[1]
    assert "read_elements" not in multi_llm.tools_seen[1]


def test_tool_use_json_and_native_use_catalog_and_selector() -> None:
    paint = PaintTool()
    loader_calls: list[int] = []
    group = _group(loader_calls)
    catalog = ToolCatalog(tools=[paint, read_elements], groups=[group])

    json_llm = CapturingJSONLLM(
        [
            '{"type":"tool_call","tool":"load_tools",'
            '"args":{"group_id":"g1","tool_names":["lazy_a"]}}',
            '{"type":"tool_call","tool":"lazy_a","args":{"q":"z"}}',
            '{"type":"answer","text":"catalog done"}',
        ]
    )
    engine = ToolUse("s", [], catalog=catalog)
    context = _context(json_llm)
    out = asyncio.run(engine._catalog_loop(context, "goal"))
    assert out == "catalog done"
    assert loader_calls == [1]
    # round 2 prompt has lazy_a schema but not lazy_b
    assert "- lazy_a:" in json_llm.prompts[1]
    assert "- lazy_b:" not in json_llm.prompts[1]
    assert "- lazy_a:" in json_llm.prompts[2]

    selector_llm = CapturingJSONLLM(['{"type":"answer","text":"filtered"}'])
    selected: list[int] = []

    def selector(ctx: ToolSelectionContext) -> ToolFilter:
        selected.append(ctx.round)
        return ToolFilter(groups={"query"})

    selected_engine = ToolUse(
        "s",
        [],
        catalog=ToolCatalog(tools=[PaintTool(), read_elements]),
        tool_selector=selector,
    )
    assert (
        asyncio.run(selected_engine._catalog_loop(_context(selector_llm), "g"))
        == "filtered"
    )
    assert selected == [1]
    assert "- read_elements:" in selector_llm.prompts[0]
    assert "- paint:" not in selector_llm.prompts[0]

    native_paint = PaintTool()
    native_llm = CapturingNativeLLM(
        [
            _tool_call(
                "n1",
                "invoke_tool",
                {"name": "paint", "arguments": {"color": "blue"}},
            ),
            _answer("native done"),
        ]
    )
    native_engine = ToolUse(
        "s",
        [],
        catalog=ToolCatalog(tools=[native_paint], search=False, invoke=True),
        mode="native",
    )
    assert (
        asyncio.run(native_engine._native_loop(_context(native_llm), "paint it"))
        == "native done"
    )
    assert native_paint.calls == [{"color": "blue"}]


def test_catalog_reserved_names_and_internal_tools_hidden() -> None:
    with pytest.raises(ValueError, match="search_tools"):
        ToolCatalog(tools=[_named_search()], search=True)

    internal = PaintTool()
    internal.name = "internal_paint"
    internal.internal = True
    catalog = ToolCatalog(tools=[internal, read_elements], invoke=True)
    assert "internal_paint" not in catalog.visible_tools()
    assert all(item["name"] != "internal_paint" for item in catalog.search("internal"))
    found = asyncio.run(
        catalog.visible_tools()["invoke_tool"].execute({"name": "internal_paint"})
    )
    assert found.error_info is not None
    assert found.error_info.code == "UNKNOWN_TOOL"


def _named_search() -> Tool:
    @tool(name="search_tools")
    async def search_tools(query: str) -> str:
        """Custom search tool."""
        return query

    return search_tools
