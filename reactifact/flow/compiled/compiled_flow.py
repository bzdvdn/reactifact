"""Compiled flow definition and its validation/describe surface."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any, cast

from pydantic import BaseModel

from ...expectations import (
    AggregateExpectation,
    Expectation,
    ExpectationManifest,
    ExpectationStageAck,
    ExpectationWaiver,
    ExpectationWaiverPolicy,
    stage_ack_matches,
)
from ...expectations.stages import stage_ack_summary


class CompiledFlow:
    """Compiled typed Flow: a pipeline definition backed by compiled groups."""

    def __init__(
        self,
        *,
        name: str,
        seed_type: type[BaseModel] | None,
        answer_type: type[BaseModel] | None,
        allow_cycles: bool | Sequence[type | str] = False,
        extra_seed_types: Sequence[type | str] = (),
        extra_terminal_types: Sequence[type | str] = (),
        groups: Sequence[Any],
        stages: Sequence[Any] = (),
        expectation_manifest: ExpectationManifest | None = None,
        expectation_waivers: Sequence[ExpectationWaiver] = (),
        expectation_stage_acks: Sequence[ExpectationStageAck] = (),
        waiver_policy: ExpectationWaiverPolicy | None = None,
    ) -> None:
        self.name = name
        self.seed_type = seed_type
        self.seed_field = "text"
        self.answer_type = answer_type
        self.allow_cycles = allow_cycles
        self._extra_seed_types = tuple(extra_seed_types)
        self._extra_terminal_types = tuple(extra_terminal_types)
        self._groups = list(groups)
        self._groups_view: list[Any] | None = None
        self._stages = tuple(stages)
        self.expectation_manifest = expectation_manifest or ExpectationManifest()
        self.expectation_waivers = tuple(expectation_waivers)
        self.expectation_stage_acks = tuple(expectation_stage_acks)
        self.waiver_policy = waiver_policy or ExpectationWaiverPolicy()
        from ...runtime.schedule import ReactiveSchedule, StagedSchedule

        self._turn_schedule: Any = (
            StagedSchedule(self._stages) if self._stages else ReactiveSchedule()
        )
        self._frozen = False
        self._wiring_cache: Any = None

    @property
    def steps(self) -> None:
        return None

    @property
    def groups(self) -> list[Any]:
        if self._groups_view is None:
            seen: set[int] = set()
            out: list[Any] = []
            for group in self._groups:
                if id(group) in seen:
                    continue
                seen.add(id(group))
                out.append(group)
            self._groups_view = out
        return self._groups_view

    @property
    def branches(self) -> tuple[Any, ...]:
        return ()

    @property
    def seed_types(self) -> tuple[type | str, ...]:
        values: list[type | str] = (
            [self.seed_type] if self.seed_type is not None else []
        )
        return tuple(dict.fromkeys([*values, *self._extra_seed_types]))

    @property
    def terminal_types(self) -> tuple[type | str, ...]:
        values: list[type | str] = (
            [self.answer_type] if self.answer_type is not None else []
        )
        return tuple(dict.fromkeys([*values, *self._extra_terminal_types]))

    @property
    def stages(self) -> tuple[Any, ...]:
        return self._stages

    @property
    def turn_schedule(self) -> Any:
        return self._turn_schedule

    def _reported_groups(self) -> list[Any]:
        return self.groups

    def validate(
        self,
        *,
        budget: Any = None,
        extra_seed_types: Sequence[type | str] = (),
        extra_terminal_types: Sequence[type | str] = (),
        resource_types: Sequence[type] = (),
        allow_cycles: bool | Sequence[type | str] | None = None,
    ) -> Any:
        from ...validate import validate_contracts

        seeds = [*self.seed_types, *extra_seed_types, *resource_types]
        terminal = [*self.terminal_types, *extra_terminal_types]
        report = validate_contracts(
            groups=self.groups,
            seeds=seeds,
            terminal=terminal,
            resource_types=resource_types,
            budget=budget,
            allow_cycles=(self.allow_cycles if allow_cycles is None else allow_cycles),
            expectation_waivers=self.expectation_waivers,
            expectation_stage_acks=self.expectation_stage_acks,
            waiver_policy=self.waiver_policy,
        )
        if self._stages:
            from ...validate import _staged_issues

            _staged_issues(
                report,
                self._stages,
                terminal=terminal,
                agents=self.groups,
            )
        return report

    def describe(self) -> Any:
        from ...contracts.models import ContractReport, ExpectationContract
        from ...contracts.report import describe_contracts

        base = describe_contracts(
            self.groups, branches=self.branches, stages=self.stages
        )
        now = datetime.now(UTC)
        expectation_rows: list[ExpectationContract] = []
        expectations: list[Expectation | AggregateExpectation] = []
        expectations.extend(self.expectation_manifest.expectations)
        expectations.extend(self.expectation_manifest.aggregates)
        for expectation in expectations:
            acknowledged = any(
                stage_ack_matches(ack, expectation) and ack.is_active(now=now)
                for ack in self.expectation_stage_acks
            )
            is_aggregate = isinstance(expectation, AggregateExpectation)
            aggregate_name = (
                expectation.aggregate.value
                if isinstance(expectation, AggregateExpectation)
                else ""
            )
            expectation_rows.append(
                ExpectationContract(
                    id=expectation.id,
                    kind="aggregate" if is_aggregate else "artifact",
                    artifact_type=cast(str, expectation.artifact_type),
                    artifact_type_id=expectation.artifact_type_id,
                    aggregate=aggregate_name,
                    severity=expectation.severity,
                    effective_severity=expectation.effective_severity(now=now),
                    warn_until=(
                        expectation.warn_until.isoformat()
                        if expectation.warn_until is not None
                        else ""
                    ),
                    owner=expectation.owner,
                    promoted=expectation.is_promoted(now=now),
                    acknowledged=acknowledged,
                )
            )
        return ContractReport(
            agents=base.agents,
            branches=base.branches,
            wiring=self.wiring(validate=True),
            stages=base.stages,
            seed_schema=(
                self.seed_type.model_json_schema()
                if self.seed_type is not None
                else None
            ),
            answer_schema=(
                self.answer_type.model_json_schema()
                if self.answer_type is not None
                else None
            ),
            expectation_waivers=self.expectation_waivers,
            expectation_manifest_sha256=(
                self.expectation_manifest.manifest_sha256
                if self.expectation_manifest.expectations
                or self.expectation_manifest.aggregates
                else ""
            ),
            waiver_policy=self.waiver_policy,
            expectations=tuple(expectation_rows),
            expectation_stage_acks=self.expectation_stage_acks,
            expectation_stage_ack_summary=stage_ack_summary(
                self.expectation_stage_acks, now=now
            ),
        )

    def wiring(self, *, validate: bool = True) -> Any:
        from ...contracts.wiring import build_wiring

        if (
            validate
            and getattr(self, "_frozen", False)
            and self._wiring_cache is not None
        ):
            return self._wiring_cache
        report = self.validate() if validate else None
        result = build_wiring(
            self.groups,
            seeds=self.seed_types,
            terminal=self.terminal_types,
            validation=report,
        )
        if validate and getattr(self, "_frozen", False):
            self._wiring_cache = result
        return result

    def artifacts(self) -> tuple[Any, ...]:
        return cast(tuple[Any, ...], self.wiring(validate=False).artifacts)

    def artifact_mermaid(self) -> str:
        return cast(str, self.wiring(validate=False).to_mermaid())

    def mermaid(self, *, with_stages: bool = True) -> str:
        from ...viz import blueprint

        return blueprint(
            self.groups,
            with_stages=with_stages,
            title=self.name,
            branches=self.branches,
        )

    def _finalize(
        self,
        *,
        budget: Any = None,
        validate: bool = True,
        strict: bool = False,
        resource_types: Sequence[type] = (),
    ) -> Any:
        if not self.groups:
            raise ValueError(f"Pipeline {self.name!r} has no groups")
        report: Any = None
        if validate:
            from ...validate import ValidationError

            report = self.validate(budget=budget, resource_types=resource_types)
            if strict and report.warnings:
                raise ValidationError(report)
            report.raise_for_errors()
        self._frozen = True
        return report

    def to_application(self, config: Any | None = None, **kwargs: Any) -> Any:
        from ...application import Application

        return Application(self, config, **kwargs)
