"""ToolCatalog over the devops tools: metadata, lazy load, search/invoke, selector.

The HITL chat flow in `agents/` keeps its reactive tool loop; this module shows
the catalog layer on the same domain tools, runnable offline:

    python -m examples.devops.catalog

- tool metadata (`title`, `group`, `tags`, `keywords`, `when_to_use`,
  `mutating`, `requires_approval`) feeds search and per-question selection;
- `tool_selector`-style filtering hides unrelated domains while built-in
  `search_tools`/`invoke_tool` stay available;
- the mutating `kubectl_restart` lives in a deferred group and is loaded
  selectively; its metadata still marks it as requiring approval;
- `invoke_tool` runs `gitlab_pipeline` through the normal instrumented path and
  returns `BAD_ARGS` for invalid arguments.
"""

from __future__ import annotations

import asyncio
from typing import Any

from reactifact import RuntimeResources
from reactifact.tools import (
    DeferredToolGroup,
    Tool,
    ToolCatalog,
    ToolFilter,
    ToolSelectionContext,
    begin_tool_runs,
    end_tool_runs,
    execute_tool,
    tool_runs,
)

from .agents.common import keyword_target
from .tools import (
    ansible_run,
    gitlab_pipeline,
    gitlab_search,
    kubectl_get,
    kubectl_restart,
    register_clients,
)

READ_TOOLS: tuple[Tool, ...] = (
    kubectl_get,
    gitlab_search,
    gitlab_pipeline,
    ansible_run,
)


def selector_for_question(question: str) -> ToolFilter:
    """Visible domain group chosen from the routed question (none → all)."""
    target = keyword_target(question)
    if target in {"k8s", "gitlab", "ansible"}:
        return ToolFilter(groups={target})
    return ToolFilter()


def select_for_context(ctx: ToolSelectionContext) -> ToolFilter:
    """`tool_selector` adapter: filter visible tools from the round's query."""
    return selector_for_question(ctx.query)


def build_devops_catalog() -> ToolCatalog:
    """Catalog of devops tools: read tools + deferred approval-gated restart."""

    def loader() -> list[Tool]:
        return [kubectl_restart]

    mutating = DeferredToolGroup(
        group_id="k8s-mutating",
        display_name="Kubernetes mutations",
        description="Restart deployments (approval-gated)",
        title="Kubernetes mutations",
        tool_names=["kubectl_restart"],
        loader=loader,
        tags=("k8s", "mutating"),
        keywords=("restart", "rollout"),
        when_to_use="when the user explicitly asks to restart a deployment",
    )
    return ToolCatalog(tools=READ_TOOLS, groups=[mutating])


async def run_catalog_demo() -> dict[str, Any]:
    """Offline catalog walkthrough over the devops tool layer."""
    resources = register_clients(RuntimeResources())
    catalog = build_devops_catalog()
    question = "какой статус пайплайна gitlab?"
    selection = selector_for_question(question)
    visible = sorted(catalog.visible_tools(selection))

    token = begin_tool_runs()
    try:
        load_tool = catalog.visible_tools()["load_tools"]
        loaded = await execute_tool(
            load_tool,
            {"group_id": "k8s-mutating", "tool_names": ["kubectl_restart"]},
            resources=resources,
        )
        if not loaded.ok:
            raise RuntimeError(loaded.error or "load_tools failed")

        search_tool = catalog.visible_tools()["search_tools"]
        found = await execute_tool(
            search_tool,
            {"query": "restart", "limit": 5},
            resources=resources,
        )
        items = found.data.get("items", []) if isinstance(found.data, dict) else []
        restart_item = next(
            (
                item
                for item in items
                if isinstance(item, dict) and item.get("name") == "kubectl_restart"
            ),
            {},
        )

        invoke_tool = catalog.visible_tools()["invoke_tool"]
        pipeline_out = await execute_tool(
            invoke_tool,
            {
                "name": "gitlab_pipeline",
                "arguments": {"project": "payments"},
            },
            resources=resources,
        )
        bad_out = await execute_tool(
            invoke_tool,
            {
                "name": "gitlab_pipeline",
                "arguments": {"project": 123},
            },
            resources=resources,
        )
        runs = tool_runs()
    finally:
        end_tool_runs(token)

    pipeline_data = pipeline_out.data if isinstance(pipeline_out.data, dict) else {}
    return {
        "question": question,
        "visible": visible,
        "loaded_groups": list(catalog.loaded_group_ids),
        "search_hits": sorted(
            str(item["name"]) for item in items if isinstance(item, dict)
        ),
        "restart_requires_approval": bool(restart_item.get("requires_approval", False)),
        "restart_mutating": bool(restart_item.get("mutating", False)),
        "restart_visible": "kubectl_restart" in catalog.visible_tools(selection),
        "target_tool": pipeline_out.invoked_tool,
        "pipeline_id": pipeline_data.get("pipeline_id"),
        "pipeline_status": pipeline_data.get("status"),
        "pipeline_stage": pipeline_data.get("stage"),
        "bad_args_code": bad_out.error_info.code if bad_out.error_info else "",
        "trace_tools": [run.tool if run.ok else f"{run.tool}:failed" for run in runs],
    }


def _main() -> int:
    report = asyncio.run(run_catalog_demo())
    print("devops catalog — metadata, lazy load, search/invoke, selector")
    print(f"  visible for question: {', '.join(report['visible'])}")
    print(f"  loaded groups:        {', '.join(report['loaded_groups'])}")
    print(f"  search hits:          {', '.join(report['search_hits'])}")
    print(
        "  restart metadata:     "
        f"mutating={report['restart_mutating']} "
        f"requires_approval={report['restart_requires_approval']} "
        f"visible={report['restart_visible']}"
    )
    print(
        "  invoked pipeline:     "
        f"{report['target_tool']} -> {report['pipeline_id']} "
        f"({report['pipeline_status']} at {report['pipeline_stage']})"
    )
    print(f"  bad args code:        {report['bad_args_code']}")
    print(f"  trace tools:          {', '.join(report['trace_tools'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
