"""Compare two finished traces (`reactifact trace --against`)."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Any

from .models import RunTrace


def _steps(trace: RunTrace) -> Counter[str]:
    out: Counter[str] = Counter()
    for span in trace.spans:
        for step in span.produces:
            out[step.name] += 1
    return out


def _spans(trace: RunTrace) -> Counter[str]:
    return Counter(span.agent for span in trace.spans)


def _calls(trace: RunTrace) -> Counter[str]:
    return Counter(
        f"{call.step or call.agent}:{call.model or call.provider or '-'}"
        for call in trace.llm_calls
    )


def _writes(trace: RunTrace) -> set[tuple[str, str]]:
    return {
        (write.data_type, write.artifact_id)
        for span in trace.spans
        for write in span.writes
    }


def _delta(left: Counter[str], right: Counter[str]) -> tuple[list[str], list[str]]:
    removed = sorted((left - right).elements())
    added = sorted((right - left).elements())
    return added, removed


def _summary(trace: RunTrace) -> dict[str, Any]:
    calls = trace.llm_calls
    return {
        "duration_ms": round(trace.duration_ms, 1),
        "spans": len(trace.spans),
        "llm_calls": len(calls),
        "tool_calls": sum(len(span.tools) for span in trace.spans),
        "errors": sum(1 for span in trace.spans if span.error),
        "prompt_tokens": sum(call.prompt_tokens for call in calls),
        "completion_tokens": sum(call.completion_tokens for call in calls),
        "total_tokens": sum(
            call.prompt_tokens + call.completion_tokens for call in calls
        ),
        "max_span_ms": round(
            max((span.latency_ms for span in trace.spans), default=0.0), 1
        ),
    }


def _agent_rollup(trace: RunTrace) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for span in trace.spans:
        item = out.setdefault(
            span.agent,
            {
                "count": 0,
                "latency_ms": 0.0,
                "max_ms": 0.0,
                "errors": 0,
                "llm_calls": 0,
                "tool_calls": 0,
            },
        )
        item["count"] += 1
        item["latency_ms"] += span.latency_ms
        item["max_ms"] = max(item["max_ms"], span.latency_ms)
        if span.error:
            item["errors"] += 1
        item["llm_calls"] += len(span.llm_calls)
        item["tool_calls"] += len(span.tools)
    for item in out.values():
        item["latency_ms"] = round(item["latency_ms"], 1)
        item["max_ms"] = round(item["max_ms"], 1)
    return out


def _artifact_rollup(trace: RunTrace) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for span in trace.spans:
        for role, refs in (("reads", span.reads), ("writes", span.writes)):
            for ref in refs:
                item = out.setdefault(
                    ref.artifact_id,
                    {
                        "artifact_id": ref.artifact_id,
                        "data_type": ref.data_type,
                        "version": ref.version,
                        "data": ref.data,
                        "roles": set(),
                        "ops": set(),
                    },
                )
                if ref.data_type:
                    item["data_type"] = item["data_type"] or ref.data_type
                if ref.version > item["version"]:
                    item["version"] = ref.version
                    item["data"] = ref.data
                item["roles"].add(role)
                if ref.op_type:
                    item["ops"].add(ref.op_type)
    for item in out.values():
        item["roles"] = sorted(item["roles"])
        item["ops"] = sorted(item["ops"])
    return out


def _llm_calls(trace: RunTrace) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for call in trace.llm_calls:
        out.append(
            {
                "agent": call.agent,
                "step": call.step,
                "provider": call.provider,
                "model": call.model,
                "prompt_hash": call.prompt_hash,
                "prompt_tokens": call.prompt_tokens,
                "completion_tokens": call.completion_tokens,
                "latency_ms": round(call.latency_ms, 1),
                "response_preview": (call.response or "")[:500],
                "error": call.error,
            }
        )
    return out


@dataclass(frozen=True)
class TraceDiff:
    """A structural diff of two runs: outcome, cost, spans, steps, writes."""

    left: RunTrace
    right: RunTrace

    @property
    def token_delta(self) -> int:
        def tokens(trace: RunTrace) -> int:
            return sum(
                call.prompt_tokens + call.completion_tokens for call in trace.llm_calls
            )

        return tokens(self.right) - tokens(self.left)

    def to_text(self) -> str:
        lines = [
            f"trace diff {self.left.id[:8]} -> {self.right.id[:8]}",
            f"  outcome   {self.left.outcome or '-'} -> {self.right.outcome or '-'}",
            f"  duration  {self.left.duration_ms:.1f} -> {self.right.duration_ms:.1f} ms"
            f" ({self.right.duration_ms - self.left.duration_ms:+.1f})",
            f"  tokens    {self.token_delta:+d}",
        ]
        for label, left, right in (
            ("spans", _spans(self.left), _spans(self.right)),
            ("steps", _steps(self.left), _steps(self.right)),
            ("llm calls", _calls(self.left), _calls(self.right)),
        ):
            added, removed = _delta(left, right)
            if added:
                lines.append(f"  {label} + {', '.join(added)}")
            if removed:
                lines.append(f"  {label} - {', '.join(removed)}")
        left_writes, right_writes = _writes(self.left), _writes(self.right)
        for label, values in (
            ("writes +", sorted(right_writes - left_writes)),
            ("writes -", sorted(left_writes - right_writes)),
        ):
            for data_type, artifact_id in values:
                lines.append(f"  {label} {data_type} {artifact_id}")
        return "\n".join(lines)

    def to_markdown(self) -> str:
        return f"```text\n{self.to_text()}\n```"

    def to_dict(self) -> dict[str, Any]:
        left_summary = _summary(self.left)
        right_summary = _summary(self.right)
        summary = {
            key: {
                "left": left_summary[key],
                "right": right_summary[key],
                "delta": (
                    round(right_summary[key] - left_summary[key], 1)
                    if isinstance(left_summary[key], (int, float))
                    else None
                ),
            }
            for key in left_summary
        }
        left_agents = _agent_rollup(self.left)
        right_agents = _agent_rollup(self.right)
        agents = []
        for name in sorted(set(left_agents) | set(right_agents)):
            left = left_agents.get(name, {})
            right = right_agents.get(name, {})
            agents.append(
                {
                    "agent": name,
                    "left_count": left.get("count", 0),
                    "right_count": right.get("count", 0),
                    "left_ms": left.get("latency_ms", 0.0),
                    "right_ms": right.get("latency_ms", 0.0),
                    "delta_ms": round(
                        right.get("latency_ms", 0.0) - left.get("latency_ms", 0.0),
                        1,
                    ),
                    "left_errors": left.get("errors", 0),
                    "right_errors": right.get("errors", 0),
                    "status": (
                        "added"
                        if name not in left_agents
                        else "removed"
                        if name not in right_agents
                        else "changed"
                        if any(
                            left.get(k) != right.get(k)
                            for k in (
                                "count",
                                "latency_ms",
                                "errors",
                                "llm_calls",
                                "tool_calls",
                            )
                        )
                        else "same"
                    ),
                }
            )
        left_artifacts = _artifact_rollup(self.left)
        right_artifacts = _artifact_rollup(self.right)
        added_artifacts = [
            {
                "artifact_id": artifact_id,
                "data_type": right_artifacts[artifact_id]["data_type"],
                "version": right_artifacts[artifact_id]["version"],
            }
            for artifact_id in sorted(set(right_artifacts) - set(left_artifacts))
        ]
        removed_artifacts = [
            {
                "artifact_id": artifact_id,
                "data_type": left_artifacts[artifact_id]["data_type"],
                "version": left_artifacts[artifact_id]["version"],
            }
            for artifact_id in sorted(set(left_artifacts) - set(right_artifacts))
        ]
        changed_artifacts = []
        for artifact_id in sorted(set(left_artifacts) & set(right_artifacts)):
            left_item = left_artifacts[artifact_id]
            right_item = right_artifacts[artifact_id]
            if (
                left_item["version"] != right_item["version"]
                or left_item["data"] != right_item["data"]
                or left_item["roles"] != right_item["roles"]
            ):
                changed_artifacts.append(
                    {
                        "artifact_id": artifact_id,
                        "data_type": right_item["data_type"] or left_item["data_type"],
                        "left_version": left_item["version"],
                        "right_version": right_item["version"],
                        "left_data": left_item["data"],
                        "right_data": right_item["data"],
                        "left_roles": left_item["roles"],
                        "right_roles": right_item["roles"],
                    }
                )
        left_calls = _llm_calls(self.left)
        right_calls = _llm_calls(self.right)
        response_changes = [
            {
                "index": index,
                "left_agent": left_calls[index]["agent"],
                "right_agent": right_calls[index]["agent"],
                "left_model": left_calls[index]["model"],
                "right_model": right_calls[index]["model"],
                "left_response": left_calls[index]["response_preview"],
                "right_response": right_calls[index]["response_preview"],
                "left_prompt_hash": left_calls[index]["prompt_hash"],
                "right_prompt_hash": right_calls[index]["prompt_hash"],
            }
            for index in range(min(len(left_calls), len(right_calls)))
            if left_calls[index]["response_preview"]
            != right_calls[index]["response_preview"]
            or left_calls[index]["prompt_hash"] != right_calls[index]["prompt_hash"]
            or left_calls[index]["model"] != right_calls[index]["model"]
        ]
        return {
            "left": self.left.id,
            "right": self.right.id,
            "outcome": [self.left.outcome, self.right.outcome],
            "duration_ms": [self.left.duration_ms, self.right.duration_ms],
            "token_delta": self.token_delta,
            "summary": summary,
            "agents": agents,
            "llm_calls": {
                "left": left_calls,
                "right": right_calls,
                "response_changes": response_changes,
            },
            "artifacts": {
                "added": added_artifacts,
                "removed": removed_artifacts,
                "changed": changed_artifacts,
                "left_count": len(left_artifacts),
                "right_count": len(right_artifacts),
            },
        }


def diff_traces(left: RunTrace, right: RunTrace) -> TraceDiff:
    """Compare `left` (base) with `right` (candidate)."""
    return TraceDiff(left, right)


def _first_divergence(
    baseline: RunTrace,
    others: list[tuple[RunTrace, dict[str, Any]]],
) -> dict[str, Any] | None:
    for trace, data in others:
        if trace.outcome != baseline.outcome:
            return {
                "run_id": trace.id,
                "kind": "outcome",
                "message": (
                    f"outcome differs: {baseline.outcome!r} -> {trace.outcome!r}"
                ),
            }
        changed_metrics = [
            key
            for key, value in data.get("summary", {}).items()
            if value.get("delta") not in (None, 0, 0.0)
        ]
        if changed_metrics:
            return {
                "run_id": trace.id,
                "kind": "metrics",
                "message": "metrics differ: " + ", ".join(changed_metrics),
            }
        changed_agents = [
            item["agent"]
            for item in data.get("agents", [])
            if item.get("status") not in ("same", None)
        ]
        if changed_agents:
            return {
                "run_id": trace.id,
                "kind": "agent",
                "message": "agent work differs: " + ", ".join(changed_agents),
            }
        artifacts = data.get("artifacts", {})
        if (
            artifacts.get("added")
            or artifacts.get("removed")
            or artifacts.get("changed")
        ):
            return {
                "run_id": trace.id,
                "kind": "artifact",
                "message": (
                    f"artifacts differ: +{len(artifacts.get('added', []))} "
                    f"-{len(artifacts.get('removed', []))} "
                    f"~{len(artifacts.get('changed', []))}"
                ),
            }
        changes = data.get("llm_calls", {}).get("response_changes", [])
        if changes:
            return {
                "run_id": trace.id,
                "kind": "llm_call",
                "message": (
                    f"LLM calls {changes[0].get('index')} response/prompt differs"
                ),
            }
    return None


def diff_traces_many(
    traces: list[RunTrace],
    *,
    baseline: str | None = None,
) -> dict[str, Any]:
    """Compare two or more runs against one baseline (default first id).

    Reuses `TraceDiff` per non-baseline run and adds a compact metrics matrix,
    per-run agent rollups and a pointer to the first divergence (outcome →
    metrics → agents → artifacts → LLM calls).
    """
    if len(traces) < 2:
        raise ValueError("diff_traces_many requires at least two traces")
    baseline_id = baseline or traces[0].id
    base_trace = next((t for t in traces if t.id == baseline_id), None)
    if base_trace is None:
        raise ValueError(f"baseline {baseline_id!r} is not in traces")
    others = [
        (trace, diff_traces(base_trace, trace).to_dict())
        for trace in traces
        if trace.id != baseline_id
    ]
    baseline_summary = _summary(base_trace)
    runs = []
    for trace in traces:
        summary = _summary(trace)
        runs.append(
            {
                "id": trace.id,
                "session_id": trace.session_id,
                "scope": trace.scope,
                "outcome": trace.outcome,
                "duration_ms": round(trace.duration_ms, 1),
                "is_baseline": trace.id == baseline_id,
                "summary": summary,
            }
        )
    metrics: dict[str, list[dict[str, Any]]] = {}
    for key, base_value in baseline_summary.items():
        rows = []
        for trace in traces:
            value = _summary(trace)[key]
            rows.append(
                {
                    "run_id": trace.id,
                    "value": value,
                    "baseline": base_value,
                    "delta": (
                        round(value - base_value, 1)
                        if isinstance(value, (int, float))
                        and not isinstance(value, bool)
                        else None
                    ),
                }
            )
        metrics[key] = rows
    agent_names = sorted({span.agent for trace in traces for span in trace.spans})
    agents = []
    for name in agent_names:
        rollups = {trace.id: _agent_rollup(trace).get(name, {}) for trace in traces}
        base_item = rollups[baseline_id]
        agents.append(
            {
                "agent": name,
                "runs": rollups,
                "counts": {
                    run_id: item.get("count", 0) for run_id, item in rollups.items()
                },
                "errors": {
                    run_id: item.get("errors", 0) for run_id, item in rollups.items()
                },
                "delta_ms": {
                    run_id: round(
                        item.get("latency_ms", 0.0) - base_item.get("latency_ms", 0.0),
                        1,
                    )
                    for run_id, item in rollups.items()
                },
            }
        )
    first = _first_divergence(base_trace, others)
    return {
        "ids": [trace.id for trace in traces],
        "baseline": baseline_id,
        "runs": runs,
        "metrics": metrics,
        "agents": agents,
        "pairwise": [{"run_id": trace.id, "diff": data} for trace, data in others],
        "first_divergence": first,
    }


__all__ = ["TraceDiff", "diff_traces", "diff_traces_many"]
