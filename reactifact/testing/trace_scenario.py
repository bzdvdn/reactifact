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
    written_types: list[str] = field(default_factory=list)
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
            "written_types": list(self.written_types),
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
            written_types=[str(item) for item in data.get("written_types", [])],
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

    def seed_inputs(self, application: Any) -> list[Any]:
        """Seed models or `Artifact`s, preserving recorded artifact ids.

        Preserving the recorded ids keeps the re-run's `context_hash` stable
        for golden snapshots; `seed_models` remains the model-only accessor.
        """
        models = self.seed_models(application)
        out: list[Any] = []
        for model, item in zip(models, self.seeds, strict=False):
            artifact_id = str(item.get("artifact_id") or "")
            out.append(Artifact(model, id=artifact_id) if artifact_id else model)
        return out

    async def verify(
        self,
        lab: ScenarioLab | None = None,
        *,
        max_iterations: int = 100,
        golden: Any | None = None,
        update_golden: bool | None = None,
    ) -> ScenarioResult:
        """Runs `lab` from the stored seed and asserts trace outcome/agents/tools.

        When `written_types` was exported, the run's written artifact types
        must also match. Pass `golden=` (a `GoldenRun` or path) to run the
        scenario's golden snapshot assertion against the result; `update_golden`
        is forwarded to `assert_golden` (`$REACTIFACT_GOLDEN_UPDATE` also works).
        """
        target = lab if lab is not None else self.lab
        if target is None:
            raise ScenarioError(
                "TraceScenario.verify() needs a ScenarioLab (pass lab= or build "
                "it with ScenarioLab.from_trace(...))"
            )
        seeds = self.seed_inputs(target.application)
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
        if self.written_types:
            observed_types = sorted(
                {
                    ref.data_type
                    for span in trace.spans
                    for ref in span.writes
                    if ref.data_type and ref.op_type != "delete"
                }
            )
            if observed_types != sorted(self.written_types):
                raise AssertionFailure(
                    "TraceScenario written artifact types drifted: expected "
                    f"{sorted(self.written_types)}, got {observed_types}\n"
                    f"{result.explain()}"
                )
        if golden is not None:
            result.assert_golden(golden, update=update_golden)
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


def _sanitize_value(
    value: Any,
    redact_fields: frozenset[str],
    max_string_chars: int | None,
) -> Any:
    if isinstance(value, dict):
        return {
            str(key): (
                "[redacted]"
                if str(key) in redact_fields
                else _sanitize_value(item, redact_fields, max_string_chars)
            )
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [
            _sanitize_value(item, redact_fields, max_string_chars) for item in value
        ]
    if (
        isinstance(value, str)
        and max_string_chars is not None
        and len(value) > max_string_chars
    ):
        return value[:max_string_chars] + "…[truncated]"
    return value


def _written_types(trace: RunTrace) -> list[str]:
    return sorted(
        {
            ref.data_type
            for span in trace.spans
            for ref in span.writes
            if ref.data_type and ref.op_type != "delete"
        }
    )


def scenario_from_trace(
    trace: RunTrace,
    *,
    seed: Any | None = None,
    request: Mapping[str, Any] | None = None,
    include_seed_types: Sequence[str] | None = None,
    exclude_seed_types: Sequence[str] | None = None,
    redact_fields: Sequence[str] = (),
    max_string_chars: int | None = None,
) -> TraceScenario:
    """Builds a `TraceScenario` from a `RunTrace`.

    Without `seed=`, external input artifacts are inferred from reads not
    written during the run (and must not be truncated in the trace).

    Ergonomics for turning a production trace into a committable fixture:
    `include_seed_types`/`exclude_seed_types` keep only selected seed artifact
    types (by display name, e.g. `"Question"`); `redact_fields` recursively
    replaces matching mapping keys with `"[redacted]"` (PII/secrets);
    `max_string_chars` truncates oversized string leaves with an explicit
    `…[truncated]` marker. Written artifact types are exported in
    `TraceScenario.written_types` and checked by `verify()`.
    """
    if max_string_chars is not None and max_string_chars < 0:
        raise ValueError("max_string_chars must be >= 0 or None")
    include = {str(item) for item in (include_seed_types or ()) if str(item)}
    exclude = {str(item) for item in (exclude_seed_types or ()) if str(item)}
    redact = frozenset(str(item) for item in redact_fields if str(item))
    seeds = _seed_records(seed) if seed is not None else _infer_seed(trace)
    if include:
        seeds = [item for item in seeds if str(item.get("data_type")) in include]
    if exclude:
        seeds = [item for item in seeds if str(item.get("data_type")) not in exclude]
    if not seeds:
        raise ScenarioError(
            "TraceScenario: no seed artifacts matched the requested type filters"
        )
    for item in seeds:
        item["data"] = _sanitize_value(item.get("data"), redact, max_string_chars)
    return TraceScenario(
        trace_id=trace.id,
        outcome=trace.outcome,
        seeds=seeds,
        tools=[run.tool for span in trace.spans for run in span.tools],
        agents=sorted({span.agent for span in trace.spans}),
        written_types=_written_types(trace),
        request=dict(request or {}),
    )


__all__ = ["TraceScenario", "scenario_from_trace"]
