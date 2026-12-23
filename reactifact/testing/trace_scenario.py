"""Turn a `RunTrace` into a rerunnable regression scenario.

A trace records the external inputs it read (artifact reads not produced in the
run), the agents that executed, the tools called and the run outcome. This
module extracts those into a small JSON-serializable `TraceScenario` that can
seed a fresh `ScenarioLab` run and assert the same outcome/agents/tools.

    scenario = scenario_from_trace(trace)
    scenario.save("scenarios/run-123.json")

    # later / in CI:
    scenario = TraceScenario.load("scenarios/run-123.json")
    result = await scenario.verify(ScenarioLab(app))

Or directly: `scenario = ScenarioLab.from_trace(app, trace)` and
`await scenario.verify()`.

Artifact data in `RunTrace.ArtifactRef` is clipped by `TraceLimits`; if the
seed was clipped, pass `seed=` explicitly (the clipped trace cannot recreate
the full input). For deterministic CI replay pair this with `ScenarioLab`'s
other tools (`mode="replay"`, golden outputs, fault injection).
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel

from ..artifacts import Artifact
from ..tracing.models import RunTrace
from .exceptions import AssertionFailure, ScenarioError

if TYPE_CHECKING:
    from .lab import ScenarioLab, ScenarioResult


@dataclass
class TraceScenario:
    """Serializable scenario extracted from a trace (see module docstring)."""

    version: int = 1
    trace_id: str = ""
    outcome: str = ""
    seeds: list[dict[str, Any]] = field(default_factory=list)
    tools: list[str] = field(default_factory=list)
    agents: list[str] = field(default_factory=list)
    request: dict[str, Any] = field(default_factory=dict)
    #: Optional bound lab (excluded from JSON). `ScenarioLab.from_trace`
    #: attaches one so `await scenario.verify()` works without passing `lab=`.
    lab: Any = field(default=None, repr=False, compare=False)

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "trace_id": self.trace_id,
            "outcome": self.outcome,
            "seeds": [dict(item) for item in self.seeds],
            "tools": list(self.tools),
            "agents": list(self.agents),
            "request": dict(self.request),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> TraceScenario:
        return cls(
            version=int(data.get("version", 1)),
            trace_id=str(data.get("trace_id", "")),
            outcome=str(data.get("outcome", "")),
            seeds=[dict(item) for item in data.get("seeds", [])],
            tools=[str(item) for item in data.get("tools", [])],
            agents=[str(item) for item in data.get("agents", [])],
            request=dict(data.get("request", {})),
        )

    def save(self, path: str | Path) -> None:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(self.to_dict(), indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

    @classmethod
    def load(cls, path: str | Path) -> TraceScenario:
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))

    def seed_models(self, application: Any) -> list[BaseModel]:
        """Resolve the stored seed dicts to models using the app's seed types."""
        types: dict[str, type[BaseModel]] = {}
        for value in application.seed_types:
            if isinstance(value, type) and issubclass(value, BaseModel):
                types[value.__name__] = value
        models: list[BaseModel] = []
        for index, item in enumerate(self.seeds):
            type_name = str(item.get("data_type") or "")
            model = types.get(type_name)
            if model is None:
                raise ScenarioError(
                    f"TraceScenario seed #{index} has type {type_name!r}, which is "
                    "not in the application's seed_types; pass a seed explicitly "
                    "to scenario_from_trace(...)"
                )
            data = item.get("data")
            if not isinstance(data, dict):
                raise ScenarioError(
                    f"TraceScenario seed #{index} has no JSON object data; "
                    "pass seed= explicitly when exporting the scenario"
                )
            try:
                models.append(model.model_validate(data))
            except Exception as exc:  # noqa: BLE001 — surface the validation issue
                raise ScenarioError(
                    f"TraceScenario seed #{index} ({type_name}) is invalid: {exc}"
                ) from exc
        if not models:
            raise ScenarioError(
                "TraceScenario has no seeds; pass seed= to scenario_from_trace(...)"
            )
        return models

    async def verify(
        self,
        lab: ScenarioLab | None = None,
        *,
        max_iterations: int = 100,
    ) -> ScenarioResult:
        """Runs `lab` from the stored seed and asserts trace outcome/agents/tools."""
        target = lab if lab is not None else self.lab
        if target is None:
            raise ScenarioError(
                "TraceScenario.verify() needs a ScenarioLab (pass lab= or build "
                "it with ScenarioLab.from_trace(...))"
            )
        seeds = self.seed_models(target.application)
        result = await target.run(
            *seeds,
            max_iterations=max_iterations,
            request=self.request or None,
        )
        trace = result.trace
        if trace is None:
            raise AssertionFailure(
                "TraceScenario.verify: the run produced no trace (is tracing enabled?)"
            )
        if self.outcome and trace.outcome != self.outcome:
            raise AssertionFailure(
                f"TraceScenario outcome drifted: expected {self.outcome!r}, "
                f"got {trace.outcome!r}\n{result.explain()}"
            )
        observed_tools = sorted(run.tool for span in trace.spans for run in span.tools)
        if observed_tools != sorted(self.tools):
            raise AssertionFailure(
                "TraceScenario tools drifted: expected "
                f"{sorted(self.tools)}, got {observed_tools}\n{result.explain()}"
            )
        observed_agents = sorted({span.agent for span in trace.spans})
        if observed_agents != sorted(self.agents):
            raise AssertionFailure(
                "TraceScenario agents drifted: expected "
                f"{sorted(self.agents)}, got {observed_agents}\n{result.explain()}"
            )
        return result


def _seed_records(seed: Any) -> list[dict[str, Any]]:
    if seed is None:
        return []
    if isinstance(seed, (BaseModel, Artifact)):
        values: Sequence[Any] = [seed]
    elif isinstance(seed, Sequence) and not isinstance(seed, (str, bytes)):
        values = seed
    else:
        values = [seed]
    records: list[dict[str, Any]] = []
    for index, item in enumerate(values):
        if isinstance(item, Artifact):
            data = item.data
            artifact_id = item.id
        else:
            data = item
            artifact_id = ""
        if not isinstance(data, BaseModel):
            raise ScenarioError(
                f"TraceScenario seed #{index} must be a Pydantic model or "
                f"Artifact, got {type(data).__name__}"
            )
        records.append(
            {
                "data_type": type(data).__name__,
                "artifact_id": artifact_id,
                "data": data.model_dump(mode="json"),
            }
        )
    return records


def _infer_seed(trace: RunTrace) -> list[dict[str, Any]]:
    written = {
        write.artifact_id
        for span in trace.spans
        for write in span.writes
        if write.artifact_id
    }
    seen: set[str] = set()
    seeds: list[dict[str, Any]] = []
    for span in trace.spans:
        for ref in span.reads:
            if not ref.artifact_id or ref.artifact_id in written:
                continue
            if ref.artifact_id in seen:
                continue
            if not ref.data_type or ref.data is None:
                continue
            raw = ref.data
            if raw.endswith("…"):
                raise ScenarioError(
                    f"TraceScenario: seed artifact {ref.artifact_id!r} "
                    f"({ref.data_type}) was truncated in the trace; pass seed= "
                    "explicitly to scenario_from_trace(...)"
                )
            try:
                data = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(data, dict):
                continue
            seen.add(ref.artifact_id)
            seeds.append(
                {
                    "data_type": ref.data_type,
                    "artifact_id": ref.artifact_id,
                    "data": data,
                }
            )
    if not seeds:
        raise ScenarioError(
            "TraceScenario: could not infer a seed artifact from the trace reads; "
            "pass seed= explicitly to scenario_from_trace(...)"
        )
    return seeds


def scenario_from_trace(
    trace: RunTrace,
    *,
    seed: Any | None = None,
    request: Mapping[str, Any] | None = None,
) -> TraceScenario:
    """Builds a `TraceScenario` from a `RunTrace`.

    Without `seed=`, external input artifacts are inferred from reads not
    written during the run (and must not be truncated in the trace).
    """
    seeds = _seed_records(seed) if seed is not None else _infer_seed(trace)
    return TraceScenario(
        trace_id=trace.id,
        outcome=trace.outcome,
        seeds=seeds,
        tools=[run.tool for span in trace.spans for run in span.tools],
        agents=sorted({span.agent for span in trace.spans}),
        request=dict(request or {}),
    )


__all__ = ["TraceScenario", "scenario_from_trace"]
