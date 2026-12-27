"""reactifact.testing — a scenario-testing harness for agent pipelines.

`ScenarioLab` is the entry point: seed some artifacts, run a set of agents,
assert on what happened (artifacts produced, tools called, agent path,
LLM usage, isolated errors). `lab.fail(...)` injects tool faults;
`lab.fail_resource(...)` injects a fault into any other resource (the LLM,
the embedder, a source); `mode=` on `ScenarioLab` switches the LLM between
live, record, and replay.
"""

from __future__ import annotations

from .assertions import (
    ArtifactAssertions,
    ErrorAssertions,
    LLMAssertions,
    OperationAssertions,
    PathAssertions,
    RelationAssertions,
    ToolAssertions,
)
from .calibration import (
    CalibrationOutcome,
    CalibrationReport,
    CalibrationStatus,
    FixtureAnchor,
    FixtureCase,
    FixtureManifest,
    build_fixture_manifest,
    calibrate_extractor,
    fixture_case,
)
from .client import TestChat, TestPipeline
from .events import EventCallback, ScenarioEvent
from .exceptions import AssertionFailure, ScenarioError, ScenarioSkip
from .fault import ToolCallRecord, ToolCallRecorder, ToolFault
from .golden import (
    GoldenRun,
    assert_golden,
    assert_golden_file,
    capture,
    prompt_hashes,
    replay_resources,
)
from .lab import Scenario, ScenarioLab, ScenarioReport, ScenarioResult, current_result
from .llm import QueueLLM, ScriptedLLM
from .mock import ResourceFault
from .record import Mode, mode_from_env
from .registry import ScenarioCase, collect, scenario
from .runtime import arun_agents, run_agents
from .trace_scenario import TraceScenario, scenario_from_trace

__all__ = [
    "ArtifactAssertions",
    "AssertionFailure",
    "CalibrationOutcome",
    "CalibrationReport",
    "CalibrationStatus",
    "ErrorAssertions",
    "EventCallback",
    "FixtureAnchor",
    "FixtureCase",
    "FixtureManifest",
    "GoldenRun",
    "LLMAssertions",
    "Mode",
    "OperationAssertions",
    "PathAssertions",
    "QueueLLM",
    "RelationAssertions",
    "ResourceFault",
    "Scenario",
    "ScenarioCase",
    "ScenarioError",
    "ScenarioEvent",
    "ScenarioLab",
    "ScenarioReport",
    "ScenarioResult",
    "ScenarioSkip",
    "ScriptedLLM",
    "TestChat",
    "TestPipeline",
    "ToolAssertions",
    "ToolCallRecord",
    "ToolCallRecorder",
    "ToolFault",
    "TraceScenario",
    "assert_golden",
    "assert_golden_file",
    "build_fixture_manifest",
    "calibrate_extractor",
    "capture",
    "collect",
    "current_result",
    "fixture_case",
    "mode_from_env",
    "prompt_hashes",
    "replay_resources",
    "scenario",
    "arun_agents",
    "run_agents",
    "scenario_from_trace",
]
