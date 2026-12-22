"""The `examples.tool_loop_policy` demo runs offline and shows loop hooks."""

from __future__ import annotations

import asyncio

from examples.tool_loop_policy import main


def test_tool_loop_policy_example_runs_offline() -> None:
    result = asyncio.run(main())
    assert result["text"] == "README.md is ready; deletion was blocked by policy."
    assert result["last_assistant_text"] == result["text"]
    assert result["tools_used"] == ["read_file", "delete_file"]
    assert result["blocked"] == ["delete_file"]
    assert result["progress"] == ["read_file: ok", "delete_file: error"]
    assert result["rounds"] == 3
    assert result["streamed_deltas"] >= 2
    assert result["folded"] == 1
    assert result["max_tool_calls"] == 2
    assert result["budget_source"] is None
    assert result["tool_events"]
    for event in result["tool_events"]:
        assert event["round"] in {1, 2}
        assert event["call_id"]
        assert event["target_tool"] == ""
