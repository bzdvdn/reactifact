"""Static validation of agent contracts (§24, §69).

The static counterpart of the reactive runtime: before a run, check that
every consumed artifact type has a producer (or is seeded), that outputs are
either consumed or declared terminal, and that agents are reachable. It catches
the common "I wired two agents but nothing wakes the second" bug without
executing anything.

    report = validate_contracts(groups=GROUPS, seeds=[Question], terminal=[Answer])
    report.raise_for_errors()
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal, cast

from .budget import Budget
from .consume import Consume, CorrelatedConsume
from .events import EventType
from .expectations import (
    WAIVER_DISTINCT_APPROVER_REQUIRED,
    WAIVER_SELF_RENEWAL_REPEATED,
    AggregateExpectation,
    Expectation,
    ExpectationAction,
    ExpectationStageAck,
    ExpectationWaiver,
    ExpectationWaiverPolicy,
    stage_ack_matches,
    waiver_renewal_statuses,
)
from .expectations.stages import stage_ack_summary
from .flow.primitives import Deletion
from .provenance import is_known_relation
from .runtime.unit import normalize_groups

Severity = Literal["error", "warning"]


class ValidationError(RuntimeError):
    """Raised by `ValidationReport.raise_for_errors` when an error is present."""

    def __init__(self, report: ValidationReport):
        self.report = report
        super().__init__(report.render())


@dataclass(frozen=True)
class ValidationIssue:
    severity: Severity
    code: str
    message: str
    agents: tuple[str, ...] = ()
    artifact: str = ""
    detail: dict[str, str] = field(default_factory=dict)


@dataclass
class ValidationReport:
    issues: list[ValidationIssue] = field(default_factory=list)
    #: Explicit expectation waivers considered while validating (active and
    #: expired), so validation output can show what was opted out of.
    waivers: list[dict[str, Any]] = field(default_factory=list)
    #: Scoped stage-promotion acknowledgments considered while validating.
    stage_acks: list[dict[str, Any]] = field(default_factory=list)

    def __post_init__(self) -> None:
        self._stage_ack_summary: dict[str, int] = stage_ack_summary(())

    @property
    def errors(self) -> list[ValidationIssue]:
        return [issue for issue in self.issues if issue.severity == "error"]

    @property
    def warnings(self) -> list[ValidationIssue]:
        return [issue for issue in self.issues if issue.severity == "warning"]

    @property
    def ok(self) -> bool:
        return not self.errors

    def raise_for_errors(self) -> ValidationReport:
        if not self.ok:
            raise ValidationError(self)
        return self

    def to_dict(self) -> dict[str, Any]:
        """A machine-readable report for CI and dashboards."""
        return {
            "ok": self.ok,
            "errors": len(self.errors),
            "warnings": len(self.warnings),
            "waivers": list(self.waivers),
            "stage_acks": list(self.stage_acks),
            "stage_ack_summary": dict(self._stage_ack_summary),
            "issues": [
                {
                    "severity": issue.severity,
                    "code": issue.code,
                    "message": issue.message,
                    "agents": list(issue.agents),
                    "artifact": issue.artifact,
                    "detail": dict(issue.detail),
                }
                for issue in self.issues
            ],
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=2)

    def render(self) -> str:
        if not self.issues and not self.waivers and not self.stage_acks:
            return "reactifact validate: ok"
        lines = [
            f"reactifact validate: {len(self.errors)} error(s), "
            f"{len(self.warnings)} warning(s)"
        ]
        for issue in self.issues:
            who = f" [{', '.join(issue.agents)}]" if issue.agents else ""
            suffix = (
                " {"
                + ", ".join(f"{key}={value}" for key, value in issue.detail.items())
                + "}"
                if issue.detail
                else ""
            )
            lines.append(
                f"{issue.severity.upper():<7} {issue.code}: "
                f"{issue.message}{who}{suffix}"
            )
        for waiver in self.waivers:
            lines.append(
                f"WAIVED  {waiver.get('id', '')} "
                f"({waiver.get('status', 'active')}): expectation "
                f"{waiver.get('expectation_id', '')} for "
                f"{waiver.get('consumer', '')}"
            )
        for ack in self.stage_acks:
            lines.append(
                f"ACK     {ack.get('id', '')} ({ack.get('status', 'active')}): "
                f"expectation {ack.get('expectation_id', '')}"
            )
        return "\n".join(lines)


def _name(value: type | str) -> str:
    return value if isinstance(value, str) else value.__name__


def _types_of(specs: Iterable[Consume]) -> set[str]:
    names: set[str] = set()
    for spec in specs:
        if isinstance(spec, CorrelatedConsume):
            names.update(_name(part) for part in spec.require)
        elif spec.artifact_type is not None:
            names.add(_name(spec.artifact_type))
    return names


_EVENT_LABELS: dict[EventType, str] = {
    EventType.ARTIFACT_CREATED: "created",
    EventType.ARTIFACT_UPDATED: "updated",
    EventType.ARTIFACT_DELETED: "deleted",
    EventType.ARTIFACT_STALE: "stale",
}


def _event_label(event: object) -> str:
    if isinstance(event, EventType):
        return _EVENT_LABELS[event]
    return str(event)


def _lifecycle_state(type_name: str, event: object) -> str:
    return f"{type_name}.{_event_label(event)}"


def _consume_lifecycle_states(consume: object) -> set[str]:
    events = getattr(consume, "event_types", None) or (
        EventType.ARTIFACT_CREATED,
        EventType.ARTIFACT_UPDATED,
    )
    if isinstance(consume, CorrelatedConsume):
        names = [_name(part) for part in consume.require]
    else:
        artifact_type = getattr(consume, "artifact_type", None)
        names = [_name(artifact_type)] if artifact_type is not None else []
    return {_lifecycle_state(name, event) for name in names for event in events}


def _step_cycle_states(step: Any) -> set[str]:
    """Lifecycle states that can reach one step through its wake/gate contract."""
    effective = getattr(step, "_effective_consumes", None)
    if effective is not None:
        states: set[str] = set()
        for consume in effective:
            if getattr(consume, "wakes", True):
                states.update(_consume_lifecycle_states(consume))
        return states
    explicit = getattr(step, "_gate_override", None) is not None or getattr(
        step, "_explicit_inputs", False
    )
    reads = step.gate_specs() if explicit else step.wake_specs()
    states = set()
    for consume in reads or ():
        if not explicit and (
            not getattr(consume, "required", True)
            or getattr(consume, "collection", False)
        ):
            continue
        states.update(_consume_lifecycle_states(consume))
    return states


def _step_produce_states(step: Any) -> set[str]:
    """Lifecycle states produced by one step (created/updated/deleted)."""
    events = getattr(step, "return_events", None)
    if events:
        return {_lifecycle_state(_name(model), event) for model, event in events}
    return {
        _lifecycle_state(artifact, event)
        for artifact in _step_produced_types(step)
        for event in (EventType.ARTIFACT_CREATED, EventType.ARTIFACT_UPDATED)
    }


def _agent_wake_states(agent: Any) -> set[str]:
    if agent.consumes:
        states: set[str] = set()
        for consume in agent.consumes:
            if getattr(consume, "wakes", True):
                states.update(_consume_lifecycle_states(consume))
        return states
    states = set()
    for step in agent.steps or ():
        states.update(_step_cycle_states(step))
    return states


def _step_may_run_on_state(step: Any, state: str) -> bool:
    if getattr(step, "_effective_consumes", None) is not None:
        return state in _step_cycle_states(step)
    return _step_may_run_on(step, state.rsplit(".", 1)[0])


def _wake_types(agent: Any) -> set[str]:
    """Types that can wake the agent.

    An agent's explicit `consumes` wins; an agent around a raw agent derives
    the wake set from its steps' reads.
    """
    if agent.consumes:
        return _types_of(consume for consume in agent.consumes if consume.wakes)
    return _types_of(
        consume
        for step in agent.steps or ()
        for consume in (step.gate_specs() or step.wake_specs() or ())
        if consume.wakes
    )


def _read_types(agent: Any) -> set[str]:
    """Every type the agent reads, including read-only inputs.

    Read-only step inputs (`Consume(..., wakes=False)`, or a typed param missing
    from explicit `reads`) are not part of the wake contract, but they are real
    inputs: they must be produced and they keep an artifact from being a dead
    output.
    """
    types = _types_of(
        consume for step in agent.steps or () for consume in (step.wake_specs() or ())
    )
    if agent.consumes:
        types |= _types_of(agent.consumes)
    return types


def _cycle_read_types(agent: Any) -> set[str]:
    """Types that make a real scheduling cycle.

    Optional and collection reads are guards (`read_guard`): they let a step
    inspect an existing artifact without gating on it, so they must not create
    a cycle. Wake/gate types and required scalar reads do.
    """
    types = _wake_types(agent)
    for step in agent.steps or ():
        explicit = getattr(step, "_gate_override", None) is not None or getattr(
            step, "_explicit_inputs", False
        )
        reads = step.gate_specs() if explicit else step.wake_specs()
        for consume in reads or ():
            if consume.artifact_type is None:
                continue
            if not explicit and (
                not getattr(consume, "required", True)
                or getattr(consume, "collection", False)
            ):
                continue
            types.add(_name(consume.artifact_type))
    return types


def _step_cycle_reads(step: Any) -> set[str]:
    """Gated reads of one step, for the step-level cycle graph."""
    explicit = getattr(step, "_gate_override", None) is not None or getattr(
        step, "_explicit_inputs", False
    )
    reads = step.gate_specs() if explicit else step.wake_specs()
    types: set[str] = set()
    for consume in reads or ():
        if not explicit and (
            not getattr(consume, "required", True)
            or getattr(consume, "collection", False)
        ):
            continue
        types.update(_types_of([consume]))
    return types


def _step_may_run_on(step: Any, artifact: str) -> bool:
    """Whether an explicit group wake on `artifact` can reach this step.

    A step with a required typed read different from the event is filtered
    out by ``_resolve_produce_call``. An ungated step (or one whose reads are
    all optional/read-only) runs on any matching group event.
    """
    reads = step.gate_specs()
    if reads is None:
        return True
    explicit = getattr(step, "_gate_override", None) is not None or getattr(
        step, "_explicit_inputs", False
    )
    for consume in reads:
        if artifact in _types_of([consume]):
            return False
    if explicit:
        return False
    required = [
        consume
        for consume in reads
        if getattr(consume, "required", True)
        and not getattr(consume, "collection", False)
    ]
    return not required


def _deleted_types(agent: Any) -> set[str]:
    return {
        _name(artifact_type)
        for step in agent.steps or ()
        for artifact_type in (step.deletes or ())
    }


def _step_produced_types(step: Any) -> set[str]:
    # A declaration of `produces=()` is side-effect-only (StatusMachine,
    # cleanup, delete/link steps); its `artifact_type` is a target, not a
    # create type.
    if step.produces == ():
        return set()
    names = {_name(part) for part in (step.produces or ())}
    if step.artifact_type is not None:
        names.add(_name(step.artifact_type))
    return names


def _produced_types(agent: Any) -> set[str]:
    names: set[str] = set()
    for step in agent.steps or ():
        names.update(_step_produced_types(step))
    return names


def _cycle_types(
    edges: Mapping[str, set[str]],
) -> list[tuple[str, str, frozenset[str]]]:
    """Artifact cycles over explicit producer/consumer edges."""
    nodes = set(edges)
    for targets in edges.values():
        nodes.update(targets)
    cycles: list[tuple[str, str, frozenset[str]]] = []
    visiting: set[str] = set()
    done: set[str] = set()

    def visit(node: str, path: list[str]) -> None:
        if node in done:
            return
        if node in visiting:
            start = path.index(node) if node in path else 0
            cycles.append(
                (
                    path[-1] if path else node,
                    node,
                    frozenset([*path[start:], node]),
                )
            )
            return
        visiting.add(node)
        path.append(node)
        for target in edges.get(node, ()):
            visit(target, path)
        path.pop()
        visiting.discard(node)
        done.add(node)

    for node in nodes:
        visit(node, [])
    return cycles


def _staged_issues(
    report: ValidationReport,
    stages: Iterable[Any],
    *,
    terminal: Iterable[type | str],
    agents: Iterable[Any],
) -> None:
    """Stage-order checks that only a `Pipeline` definition can provide.

    The canonical authoring path is `pipeline.stage(...)`; this helper is
    called by `Pipeline.validate()`, never by user code.
    """
    stage_list = list(stages)
    if not stage_list:
        return
    terminal_names = {_name(item) for item in terminal}
    produced: dict[str, list[int]] = {}
    consumed: dict[str, list[int]] = {}
    reopen: set[int] = set()
    for index, stage in enumerate(stage_list):
        if getattr(stage, "reopen", False):
            reopen.add(index)
        for agent in getattr(stage, "groups", ()) or ():
            for artifact in _produced_types(agent):
                produced.setdefault(artifact, []).append(index)
            for artifact in _wake_types(agent):
                consumed.setdefault(artifact, []).append(index)

    for artifact, producer_indices in sorted(produced.items()):
        if artifact in terminal_names:
            continue
        consumer_indices = consumed.get(artifact)
        if not consumer_indices:
            continue  # `dead_output` already reports this
        for producer_index in producer_indices:
            later = [index for index in consumer_indices if index >= producer_index]
            earlier = [index for index in consumer_indices if index < producer_index]
            if later or any(index in reopen for index in earlier):
                continue
            producer_stage = getattr(stage_list[producer_index], "name", "")
            consumer_stages = ", ".join(
                repr(getattr(stage_list[index], "name", ""))
                for index in sorted(set(consumer_indices))
            )
            report.issues.append(
                ValidationIssue(
                    "warning",
                    "staged_dead_edge",
                    f"artifact type {artifact!r} is produced in stage "
                    f"{producer_stage!r} but only consumed by earlier stage(s) "
                    f"{consumer_stages}; add reopen=True or a later consumer",
                    (producer_stage,),
                    artifact,
                )
            )


def _scratch_issues(report: ValidationReport, agents: Iterable[Any]) -> None:
    """Warn about `scratch=True` artifacts that no step/cleanup deletes."""
    agent_list = list(agents)
    deleted = {artifact for agent in agent_list for artifact in _deleted_types(agent)}
    for agent in agent_list:
        for step in agent.steps or ():
            if not getattr(step, "scratch", False):
                continue
            for artifact in _step_produced_types(step):
                if artifact in deleted:
                    continue
                report.issues.append(
                    ValidationIssue(
                        "warning",
                        "uncleaned_scratch",
                        f"scratch artifact type {artifact!r} is produced but "
                        "nothing deletes it; add deletes=(...) or a CleanupPlan",
                        (agent.name,),
                        artifact,
                    )
                )


def _step_all_read_types(step: Any) -> set[str]:
    """Every type a step reads, including read-only inputs and collections."""
    types: set[str] = set()
    effective = getattr(step, "_effective_consumes", None)
    if effective is not None:
        types.update(_types_of(effective))
    wake = step.wake_specs() if hasattr(step, "wake_specs") else None
    types.update(_types_of(wake or ()))
    gate = step.gate_specs() if hasattr(step, "gate_specs") else None
    types.update(_types_of(gate or ()))
    if getattr(step, "consumes", None):
        types.update(_types_of(step.consumes))
    return types


def _expectation_consumer_issues(
    report: ValidationReport,
    agents: Iterable[Any],
    waivers: Iterable[ExpectationWaiver],
    *,
    now: datetime,
    waiver_policy: ExpectationWaiverPolicy | None = None,
) -> None:
    """Warn when a consumer ignores an upstream FLAG expectation.

    A producer whose failed expectation only records an `ExpectationResult`
    must not silently feed a consumer that never reads that result, unless the
    consumer has an active explicit waiver. Acknowledging is declared by taking
    `ExpectationResult` as a param/input; waivers are immutable records with
    reason/actor/expiry.
    """
    agent_list = list(agents)
    waiver_list = list(waivers)
    statuses = waiver_renewal_statuses(waiver_list, waiver_policy)
    status_by_id = {status.waiver_id: status for status in statuses}
    for waiver in waiver_list:
        status = status_by_id[waiver.id]
        report.waivers.append(
            {
                "id": waiver.id,
                "expectation_id": waiver.expectation_id,
                "consumer": waiver.consumer,
                "actor": waiver.actor,
                "reason": waiver.reason,
                "status": waiver.status(now=now),
                "expires_at": (
                    waiver.expires_at.isoformat()
                    if waiver.expires_at is not None
                    else ""
                ),
                "indefinite": str(waiver.indefinite).lower(),
                "renewal_index": status.renewal_index,
                "self_renewal_streak": status.self_renewal_streak,
                "repeated": status.repeated,
                "requires_distinct_approver": status.requires_distinct_approver,
                "policy_violation": status.policy_violation,
            }
        )
    # Policy issues are reported even if there are no FLAG producers.
    grouped: dict[tuple[str, str], list[Any]] = {}
    for waiver, status in zip(waiver_list, statuses, strict=True):
        grouped.setdefault((waiver.expectation_id, waiver.consumer), []).append(
            (waiver, status)
        )
    for pair, items in grouped.items():
        for waiver, status in items:
            if not status.policy_violation:
                continue
            report.issues.append(
                ValidationIssue(
                    "error",
                    WAIVER_DISTINCT_APPROVER_REQUIRED,
                    f"waiver renewal {waiver.id!r} for expectation {pair[0]!r} "
                    f"on consumer {pair[1]!r} by actor {waiver.actor!r} requires "
                    f"a distinct approver ({status.self_renewal_streak} "
                    f"consecutive self-renewals, threshold "
                    f"{status.threshold}); ask a different actor to approve it",
                    (pair[1],),
                    detail={
                        "waiver_id": waiver.id,
                        "expectation_id": pair[0],
                        "consumer": pair[1],
                        "actor": waiver.actor,
                        "self_renewals": str(status.self_renewal_streak),
                        "threshold": str(status.threshold),
                    },
                )
            )
        latest_waiver, latest_status = items[-1]
        if latest_status.repeated and not latest_status.policy_violation:
            report.issues.append(
                ValidationIssue(
                    "warning",
                    WAIVER_SELF_RENEWAL_REPEATED,
                    f"waiver for expectation {pair[0]!r} on consumer {pair[1]!r} "
                    f"was self-renewed {latest_status.self_renewal_streak} "
                    f"time(s) in a row by {latest_waiver.actor!r} "
                    f"(threshold {latest_status.warning_threshold}); consider "
                    "reviewing or requiring a distinct approver",
                    (pair[1],),
                    detail={
                        "waiver_id": latest_waiver.id,
                        "expectation_id": pair[0],
                        "consumer": pair[1],
                        "actor": latest_waiver.actor,
                        "self_renewals": str(latest_status.self_renewal_streak),
                        "threshold": str(latest_status.warning_threshold),
                    },
                )
            )
    flag_producers: list[tuple[Any, str, str, set[str]]] = []
    for agent in agent_list:
        for step in agent.steps or ():
            if (
                getattr(step, "on_expectation_violation", None)
                is not ExpectationAction.FLAG
            ):
                continue
            produced = _step_produced_types(step)
            for expectation in getattr(step, "expectations", ()) or ():
                types = (
                    {cast(str, expectation.artifact_type)}
                    if expectation.artifact_type
                    else set(produced)
                )
                if types:
                    flag_producers.append((expectation, agent.name, step.name, types))
    if not flag_producers:
        return
    reported: set[tuple[str, str, str, str]] = set()
    for agent in agent_list:
        for step in agent.steps or ():
            reads = _step_all_read_types(step)
            if "ExpectationResult" in reads:
                continue
            for expectation, producer_agent, producer_step, types in flag_producers:
                if (agent.name, step.name) == (producer_agent, producer_step):
                    continue
                for artifact in sorted(types & reads):
                    key = (agent.name, step.name, expectation.id, artifact)
                    if key in reported:
                        continue
                    relevant = [
                        waiver
                        for waiver in waiver_list
                        if waiver.expectation_id == expectation.id
                        and waiver.consumer in {step.name, agent.name, "*"}
                    ]
                    if any(waiver.is_active(now=now) for waiver in relevant):
                        continue
                    reported.add(key)
                    severity = expectation.effective_severity(now=now)
                    if relevant:
                        expired = sorted(
                            relevant, key=lambda w: (w.expires_at is None, w.id)
                        )[-1]
                        report.issues.append(
                            ValidationIssue(
                                severity,
                                "waiver_expired",
                                f"waiver {expired.id!r} for expectation "
                                f"{expectation.id!r} on consumer {step.name!r} "
                                f"expired; {artifact!r} is still consumed "
                                f"without ExpectationResult. Renew with a new "
                                "waiver record or declare ExpectationResult.",
                                (agent.name, step.name),
                                artifact,
                            )
                        )
                    else:
                        report.issues.append(
                            ValidationIssue(
                                severity,
                                "unwaived",
                                f"node {step.name!r} consumes {artifact!r} from "
                                f"{producer_step!r}, which has FLAG expectation "
                                f"{expectation.id!r}, without reading "
                                "ExpectationResult; add an ExpectationResult "
                                "input or call flow.waive_expectation(...)",
                                (agent.name, step.name),
                                artifact,
                            )
                        )


def _expectation_stage_issues(
    report: ValidationReport,
    agents: Iterable[Any],
    acks: Iterable[ExpectationStageAck],
    *,
    now: datetime,
) -> None:
    """Report warning→error promotions even when there are zero violations.

    The issue is a notification (severity `warning`) while the effective gate
    stays `error`. A scoped, active acknowledgment bound to this exact
    expectation config/deadline suppresses the notice; an expired or
    config-stale ack lets it resurface.
    """
    ack_list = list(acks)
    for ack in ack_list:
        report.stage_acks.append(
            {
                "id": ack.id,
                "expectation_id": ack.expectation_id,
                "actor": ack.actor,
                "reason": ack.reason,
                "config_sha256": ack.config_sha256,
                "status": ack.status(now=now),
                "expires_at": (
                    ack.expires_at.isoformat() if ack.expires_at is not None else ""
                ),
                "indefinite": str(ack.indefinite).lower(),
            }
        )
    report._stage_ack_summary = stage_ack_summary(ack_list, now=now)
    seen: set[str] = set()
    for agent in agents:
        for step in agent.steps or ():
            expectations: list[Expectation | AggregateExpectation] = [
                *getattr(step, "expectations", ()),
                *getattr(step, "aggregate_expectations", ()),
            ]
            for expectation in expectations:
                if expectation.id in seen:
                    continue
                seen.add(expectation.id)
                if not expectation.is_promoted(now=now):
                    continue
                matching = [
                    ack for ack in ack_list if stage_ack_matches(ack, expectation)
                ]
                if any(ack.is_active(now=now) for ack in matching):
                    continue
                expired = [ack for ack in matching if not ack.is_active(now=now)]
                deadline = expectation.warn_until
                assert deadline is not None
                deadline_iso = deadline.isoformat()
                owner = expectation.owner or "unassigned"
                if expired:
                    ack = sorted(expired, key=lambda item: item.id)[-1]
                    ack_note = (
                        f"acknowledgment {ack.id!r} expired at "
                        f"{ack.expires_at.isoformat() if ack.expires_at else 'unknown'}"
                    )
                    acknowledged = "expired"
                    ack_id = ack.id
                else:
                    ack_note = "not acknowledged"
                    acknowledged = "missing"
                    ack_id = ""
                report.issues.append(
                    ValidationIssue(
                        "warning",
                        "expectation_stage_promoted",
                        f"expectation {expectation.id!r} auto-promoted from "
                        f"warning to error at {deadline_iso} "
                        f"(owner: {owner}); effective gate is error — {ack_note}",
                        (agent.name, step.name),
                        cast(str, expectation.artifact_type),
                        detail={
                            "expectation_id": expectation.id,
                            "old_stage": "warning",
                            "new_stage": "error",
                            "effective_stage": "error",
                            "warn_until": deadline_iso,
                            "owner": expectation.owner,
                            "config_sha256": expectation.config_digest(),
                            "acknowledged": acknowledged,
                            "ack_id": ack_id,
                        },
                    )
                )


def _relation_issues(report: ValidationReport, agents: Iterable[Any]) -> None:
    """Warn about unregistered provenance relation names on compiled steps.

    This is the static half of relation validation: core `RelationName` values
    and `register_relation(...)` specs pass; unregistered custom strings warn
    (strict validation turns the warning into an error). Dynamic links created
    inside a node are reported at runtime as an `unregistered_relation` trace
    decision; persisted old contexts remain readable.
    """
    for agent in agents:
        for step in agent.steps or ():
            relations: set[str] = set()
            default = getattr(step, "_default_relation", None)
            if isinstance(default, str) and default:
                relations.add(default)
            param_relations = getattr(step, "_param_relations", {}) or {}
            for relation in param_relations.values():
                if isinstance(relation, str) and relation:
                    relations.add(relation)
            for relation in sorted(relations):
                if is_known_relation(relation):
                    continue
                report.issues.append(
                    ValidationIssue(
                        "warning",
                        "unregistered_relation",
                        f"step {step.name!r} uses unregistered provenance "
                        f"relation {relation!r}; register it with "
                        "register_relation(...) or use a core RelationName",
                        (agent.name, step.name),
                        detail={"relation": relation},
                    )
                )


def validate_contracts(
    *,
    steps: Iterable[Any] | None = None,
    groups: Iterable[Any] | None = None,
    seeds: Iterable[type | str] = (),
    terminal: Iterable[type | str] = (),
    resource_types: Iterable[type | str] = (),
    budget: Budget | None = None,
    allow_cycles: bool | Iterable[type | str] = False,
    expectation_waivers: Iterable[ExpectationWaiver] = (),
    expectation_stage_acks: Iterable[ExpectationStageAck] = (),
    waiver_policy: ExpectationWaiverPolicy | None = None,
) -> ValidationReport:
    """Checks artifact-contract reachability without running anything.

    Mirrors `Runtime`: `steps=` accepts raw `Step`s (each is wrapped in an
    implicit group of one) and `groups=` accepts scheduling units. They can be
    passed together.

    - consumed type with no producer and not in `seeds` → **error**
      `unknown_input`;
    - produced type with no consumer and not in `terminal` → **warning**
      `dead_output`;
    - no triggers/consumes → **warning** `never_scheduled`;
    - group whose inputs are never available from seeds/producers → **warning**
      `unreachable`;
    - a step in an explicit group (`consumes`/`on=` set) whose gate can never
      match the group's wake set → **error** `step_unreachable`; the same
      condition in a low-level group without `on=` stays a warning;
    - a `StepReaction` listing types that partly cannot wake the group →
      **warning** `step_gate_not_in_on` (that branch of the reaction is dead);
    - artifact-type cycle with no bounding Budget → **warning** `cycle`.
      A bounded `budget=` suppresses these warnings, as does
      `allow_cycles=True`; pass specific types (`allow_cycles=[Hypothesis, ...]`)
      to allow only loops whose every artifact is declared expected.

    `resource_types=` names injected service types: they are seeds for
    reachability and are not treated as step wake gates.

    Multiple producers of one artifact type are normal in a reactive graph;
    they are not reported as a contract problem.

    `expectation_waivers=` are explicit immutable waiver records. An active
    waiver suppresses the `unwaived` consumer-safety diagnostic; an expired one
    re-enables it as `waiver_expired` at the expectation's effective severity.
    """
    agent_list = normalize_groups(
        steps=list(steps) if steps is not None else None,
        groups=list(groups or ()),
    )
    seed_names = {_name(type_) for type_ in seeds}
    # `Deletion` is the runtime's built-in content-free deletion marker: it is
    # a terminal lifecycle artifact, not an application output to declare.
    terminal_names = {_name(type_) for type_ in terminal} | {_name(Deletion)}
    resource_names = {_name(type_) for type_ in resource_types}
    if allow_cycles is True:
        allowed_cycles: set[str] | None = None
    elif allow_cycles is False:
        allowed_cycles = set()
    else:
        allowed_cycles = {_name(type_) for type_ in allow_cycles}
    report = ValidationReport()

    producers: dict[str, set[str]] = {}
    consumers: dict[str, set[str]] = {}
    cycle_edges: dict[str, set[str]] = {}
    wake_types: dict[str, set[str]] = {}
    seen_names: dict[str, str] = {}
    for agent in agent_list:
        if agent.name in seen_names:
            report.issues.append(
                ValidationIssue(
                    "error",
                    "duplicate_agent",
                    f"agent name {agent.name!r} is used more than once",
                    (agent.name,),
                )
            )
        seen_names[agent.name] = agent.name
        wakes = _wake_types(agent)
        consumed = wakes | _read_types(agent)
        produced = _produced_types(agent)
        wake_types[agent.name] = wakes
        consumers[agent.name] = consumed
        if agent.steps:
            for step in agent.steps:
                produced_states = _step_produce_states(step)
                for read_state in _step_cycle_states(step):
                    cycle_edges.setdefault(read_state, set()).update(produced_states)
        else:
            # Imperative groups have no steps to inspect; fall back to the
            # group-level contract for their cycle edges. Unknown production
            # shapes remain conservative (both created and updated).
            produced_states = {
                _lifecycle_state(artifact, event)
                for artifact in produced
                for event in (
                    EventType.ARTIFACT_CREATED,
                    EventType.ARTIFACT_UPDATED,
                )
            }
            read_states = _agent_wake_states(agent)
            if not read_states:
                read_states = {
                    _lifecycle_state(artifact, event)
                    for artifact in _cycle_read_types(agent)
                    for event in (
                        EventType.ARTIFACT_CREATED,
                        EventType.ARTIFACT_UPDATED,
                    )
                }
            for read_state in read_states:
                cycle_edges.setdefault(read_state, set()).update(produced_states)
        for artifact in produced:
            producers.setdefault(artifact, set()).add(agent.name)
        if not wakes and not agent.triggers:
            report.issues.append(
                ValidationIssue(
                    "warning",
                    "never_scheduled",
                    f"group {agent.name!r} has no consumes/triggers",
                    (agent.name,),
                )
            )
        if wakes:
            for step in agent.steps or ():
                reads = step.gate_specs() or ()
                is_reaction = getattr(step, "_gate_override", None) is not None
                # An explicit reaction gates every listed type. A `select=`
                # list is an input contract: the types outside the wake set
                # are still reads, so only a fully disjoint list is dead. A
                # typed collection/optional read does not gate at all.
                if is_reaction or getattr(step, "_explicit_inputs", False):
                    gated = _types_of(reads)
                else:
                    gated = _types_of(
                        consume
                        for consume in reads
                        if getattr(consume, "required", True)
                    )
                # A typed service parameter is injected, not a wake gate.
                gated -= resource_names
                if gated and not (gated & wakes):
                    # An explicit `on=` is the group's whole wake contract, so
                    # a step gated on other events can never run: that is an
                    # error, not a hint. A low-level group without `on=`
                    # derives its wake set from the steps, so keep it a
                    # warning there.
                    severity: Severity = "error" if agent.consumes else "warning"
                    report.issues.append(
                        ValidationIssue(
                            severity,
                            "step_unreachable",
                            f"step {step.name!r} has gated inputs but none of "
                            f"them can wake agent {agent.name!r}",
                            (agent.name, step.name),
                        )
                    )
                elif gated and agent.consumes and is_reaction:
                    unreachable = gated - wakes
                    if unreachable:
                        report.issues.append(
                            ValidationIssue(
                                "warning",
                                "step_gate_not_in_on",
                                f"step {step.name!r} is also gated on "
                                f"{', '.join(sorted(unreachable))}, which "
                                f"cannot wake agent {agent.name!r}",
                                (agent.name, step.name),
                            )
                        )

    all_consumed = set().union(*consumers.values()) if consumers else set()
    all_produced = set(producers)
    reported_joins: set[tuple[str, str]] = set()
    for agent in agent_list:
        for consume in agent.consumes or ():
            if not isinstance(consume, CorrelatedConsume):
                continue
            for part in consume.require:
                name = _name(part)
                producers_of = sorted(producers.get(name, ()))
                marker = (agent.name, name)
                if len(producers_of) <= 1 or marker in reported_joins:
                    continue
                reported_joins.add(marker)
                report.issues.append(
                    ValidationIssue(
                        "warning",
                        "join_multiple_producers",
                        f"agent {agent.name!r} joins {name!r}, which has "
                        f"multiple declared producers ({', '.join(producers_of)}); "
                        "ensure one artifact per key/type or set an explicit "
                        "on_duplicate=LatestBy/selector policy",
                        (agent.name,),
                        name,
                    )
                )
    for artifact in sorted(all_consumed - all_produced - seed_names - resource_names):
        producers_of_it = sorted(
            agent for agent, types_ in consumers.items() if artifact in types_
        )
        report.issues.append(
            ValidationIssue(
                "error",
                "unknown_input",
                f"artifact type {artifact!r} is consumed but never produced "
                "(add a producer or pass seeds=[...])",
                tuple(producers_of_it),
                artifact,
            )
        )
    for artifact in sorted(all_produced - all_consumed - terminal_names):
        report.issues.append(
            ValidationIssue(
                "warning",
                "dead_output",
                f"artifact type {artifact!r} is produced but never consumed "
                "(declare it in terminal= if it is an output)",
                tuple(sorted(producers[artifact])),
                artifact,
            )
        )

    available = set(seed_names)
    remaining = [agent for agent in agent_list if wake_types.get(agent.name)]
    progressed = True
    while progressed:
        progressed = False
        for agent in list(remaining):
            if wake_types[agent.name] & available:
                available.update(_produced_types(agent))
                remaining.remove(agent)
                progressed = True
    for agent in remaining:
        report.issues.append(
            ValidationIssue(
                "warning",
                "unreachable",
                f"agent {agent.name!r} cannot be reached from the declared seeds",
                (agent.name,),
            )
        )

    cycle_reports = _cycle_types(cycle_edges)
    cycle_members = {node for _, _, cycle in cycle_reports for node in cycle}
    if budget is None or not any(
        value is not None
        for value in (
            budget.max_iterations,
            budget.max_runs,
            budget.max_seconds,
            budget.max_tokens,
            budget.max_cost,
        )
    ):
        for source, target, cycle in cycle_reports:
            if allowed_cycles is None:
                continue
            cycle_types = {state.rsplit(".", 1)[0] for state in cycle}
            if allowed_cycles and cycle_types <= allowed_cycles:
                continue
            artifact = source.rsplit(".", 1)[0]
            report.issues.append(
                ValidationIssue(
                    "warning",
                    "cycle",
                    f"artifact cycle {source!r} -> {target!r} has no bounding "
                    "Budget (max_iterations/max_runs/max_seconds/...)",
                    (),
                    artifact,
                )
            )

    for agent in agent_list:
        if agent.wake_source != "explicit":
            continue
        wake_states = _agent_wake_states(agent)
        if not wake_states:
            continue
        producers_by_state: dict[str, list[str]] = {}
        for step in agent.steps or ():
            for state in wake_states & _step_produce_states(step):
                if _step_may_run_on_state(step, state):
                    producers_by_state.setdefault(state, []).append(step.name)
        for state, names in sorted(producers_by_state.items()):
            if state in cycle_members:
                continue
            if allowed_cycles is None:
                continue
            artifact = state.rsplit(".", 1)[0]
            if allowed_cycles and artifact in allowed_cycles:
                continue
            joined = ", ".join(repr(name) for name in names)
            report.issues.append(
                ValidationIssue(
                    "warning",
                    "self_wake",
                    f"group {agent.name!r} wakes on {state!r} and can "
                    f"produce it from {joined}; add Guard/Ensure or remove "
                    "the self trigger",
                    (agent.name,),
                    artifact,
                )
            )

    _relation_issues(report, agent_list)
    _expectation_stage_issues(
        report,
        agent_list,
        expectation_stage_acks,
        now=datetime.now(UTC),
    )
    _expectation_consumer_issues(
        report,
        agent_list,
        expectation_waivers,
        now=datetime.now(UTC),
        waiver_policy=waiver_policy,
    )
    return report


__all__ = [
    "ValidationError",
    "ValidationIssue",
    "ValidationReport",
    "validate_contracts",
]
