"""Pipeline definitions: wiring plus the static contract.

`Pipeline` is the authoring object and the definition: it owns bindings,
branches, stages and seed/answer models. Construct `Application(pipeline)`
to validate and freeze it and get a runnable app. `Agent` stays pure;
`Binding` carries the `Consume` wiring. Runtime resources live in
`RunConfig`, not on the definition.
"""

from __future__ import annotations

import warnings
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel

from ..agent import Agent, Binding, Step
from .schedule import ReactiveSchedule, Schedule, Stage, StagedSchedule
from .wiring import Branch, WiringMixin, _StageSpec


def _contract_types(
    primary: type[BaseModel] | None,
    extra: Sequence[type | str],
) -> tuple[type | str, ...]:
    """Primary model first, then additional validation types (deduplicated)."""
    values: list[type | str] = [primary] if primary is not None else []
    return tuple(dict.fromkeys([*values, *extra]))


if TYPE_CHECKING:
    from ..budget import Budget
    from ..contracts.report import ContractReport
    from ..validate import ValidationReport


def _unique_agents(agents: Sequence[Agent]) -> list[Agent]:
    """One entry per agent identity, preserving order."""
    seen: set[int] = set()
    unique: list[Agent] = []
    for agent in agents:
        if id(agent) in seen:
            continue
        seen.add(id(agent))
        unique.append(agent)
    return unique


class PipelineDefinition:
    """The static contract shared by a pipeline definition.

    `Pipeline` is the concrete authoring object. `PipelineDefinition` is the
    type `Chat`, `Daemon`, `Runtime(pipeline=...)` and `Application` accept,
    so a custom definition can still be validated and run.
    """

    name: str
    seed_type: type[BaseModel] | None
    seed_field: str
    answer_type: type[BaseModel] | None
    allow_cycles: bool | Sequence[type | str] = False

    @property
    def seed_types(self) -> tuple[type | str, ...]:
        """All declared seeds: the primary ``seed_type`` plus extras."""
        return _contract_types(self.seed_type, ())

    @property
    def terminal_types(self) -> tuple[type | str, ...]:
        """All declared terminals: the primary ``answer_type`` plus extras."""
        return _contract_types(self.answer_type, ())

    @property
    def steps(self) -> list[Step[Any]] | None:
        raise NotImplementedError

    @property
    def bindings(self) -> list[Binding]:
        raise NotImplementedError

    @property
    def agents(self) -> list[Agent]:
        raise NotImplementedError

    @property
    def branches(self) -> tuple[Branch, ...]:
        raise NotImplementedError

    def _reported_agents(self) -> list[Agent]:
        """Agents as they appear in contracts/traces (one entry each)."""
        return self.agents

    def validate(
        self,
        *,
        budget: Budget | None = None,
        extra_seed_types: Sequence[type | str] = (),
        extra_terminal_types: Sequence[type | str] = (),
        resource_types: Sequence[type] = (),
    ) -> ValidationReport:
        """Static contract check for this pipeline (no run, no LLM).

        Seeds and terminal types live on the definition (`seed_type`,
        `answer_type`, `extra_seed_types`, `extra_terminal_types`); the check
        reads bindings, because the wake contract is wiring. ``budget``
        suppresses cycle warnings, and ``allow_cycles`` (set on the pipeline)
        declares expected loops explicitly.
        """
        from ..validate import validate_contracts

        seeds = [*self.seed_types, *extra_seed_types, *resource_types]
        terminal = [*self.terminal_types, *extra_terminal_types]
        return validate_contracts(
            bindings=self.bindings,
            seeds=seeds,
            terminal=terminal,
            budget=budget,
            allow_cycles=self.allow_cycles,
        )

    def describe(self) -> ContractReport:
        """The static contract plus seed/answer JSON Schemas.

        The transport-neutral "OpenAPI": the CLI prints it, the HTTP adapter
        serves it as `/api/contracts`, and MCP/tool adapters read the same
        models. It never runs the pipeline.
        """
        from ..contracts.report import ContractReport, describe_contracts

        base = describe_contracts(self.bindings, branches=self.branches)
        return ContractReport(
            agents=base.agents,
            branches=base.branches,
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
        )

    def mermaid(self, *, with_stages: bool = True) -> str:
        """Render this pipeline's declared agents as a Mermaid flowchart."""
        from ..viz import blueprint

        units = self.bindings if self.branches else self._reported_agents()
        return blueprint(
            units,
            with_stages=with_stages,
            title=self.name,
            branches=self.branches,
        )

    @property
    def turn_schedule(self) -> Schedule:
        """The per-turn strategy (reactive by default)."""
        return ReactiveSchedule()

    def _finalize(
        self,
        *,
        budget: Budget | None = None,
        validate: bool = True,
        strict: bool = False,
        resource_types: Sequence[type] = (),
    ) -> ValidationReport | None:
        """Check the wiring, validate and freeze it for an `Application`."""
        if not self.bindings:
            raise ValueError(f"Pipeline {self.name!r} has no bindings")
        report: ValidationReport | None = None
        if validate:
            from ..validate import ValidationError

            report = self.validate(budget=budget, resource_types=resource_types)
            if strict and report.warnings:
                raise ValidationError(report)
            report.raise_for_errors()
        if hasattr(self, "_frozen"):
            self._frozen = True
        return report

    def schedule(self) -> Schedule:
        """Deprecated alias for `turn_schedule`."""
        warnings.warn(
            "Pipeline.schedule() is deprecated; use turn_schedule",
            DeprecationWarning,
            stacklevel=2,
        )
        return self.turn_schedule


class Pipeline(WiringMixin, PipelineDefinition):
    """A typed, reactive pipeline: author it, then pass it to `Application`.

    ```python
    pipeline = Pipeline(seed_type=Question, answer_type=Answer)
    pipeline.bind(agent, consumes=Question)

    app = Application(pipeline, config=RunConfig(...))
    app.pipeline is pipeline
    ```

    A pipeline can be flat (`bind`/`mount`/`branch`) or staged; stages are
    execution barriers. Constructing an `Application` validates the contract
    and freezes the wiring, so a built app cannot drift from its definition.
    """

    def __init__(
        self,
        *,
        name: str | None = None,
        seed_type: type[BaseModel] | None = None,
        seed_field: str = "text",
        answer_type: type[BaseModel] | None = None,
        extra_seed_types: Sequence[type | str] = (),
        extra_terminal_types: Sequence[type | str] = (),
        allow_cycles: bool | Sequence[type | str] = False,
    ):
        self._bindings: list[Binding] = []
        self._stages: list[_StageSpec] = []
        self._branches: list[Branch] = []
        self._current_stage: _StageSpec | None = None
        self._frozen = False
        self.name = name or "pipeline"
        self.seed_type = seed_type
        self.seed_field = seed_field
        self.answer_type = answer_type
        self._extra_seed_types = tuple(extra_seed_types)
        self._extra_terminal_types = tuple(extra_terminal_types)
        self.allow_cycles = allow_cycles

    @property
    def seed_types(self) -> tuple[type | str, ...]:
        return _contract_types(self.seed_type, self._extra_seed_types)

    @property
    def terminal_types(self) -> tuple[type | str, ...]:
        return _contract_types(self.answer_type, self._extra_terminal_types)

    @property
    def steps(self) -> list[Step[Any]] | None:
        return None

    @property
    def bindings(self) -> list[Binding]:
        if self._stages:
            return [binding for stage in self._stages for binding in stage.bindings]
        return list(self._bindings)

    @property
    def agents(self) -> list[Agent]:
        return _unique_agents([binding.agent for binding in self.bindings])

    @property
    def branches(self) -> tuple[Branch, ...]:
        """The declared conditional routing groups, for introspection."""
        return tuple(self._branches)

    @property
    def stages(self) -> tuple[Stage, ...]:
        """The declared stages as immutable `Stage` values."""
        return tuple(
            Stage(
                spec.name,
                spec.bindings,
                reopen=spec.reopen,
                wake=spec.wake,
            )
            for spec in self._stages
        )

    @property
    def turn_schedule(self) -> Schedule:
        if self._stages:
            return StagedSchedule(self.stages)
        return ReactiveSchedule()

    def validate(
        self,
        *,
        budget: Budget | None = None,
        extra_seed_types: Sequence[type | str] = (),
        extra_terminal_types: Sequence[type | str] = (),
        resource_types: Sequence[type] = (),
    ) -> ValidationReport:
        from ..validate import _scratch_issues, _staged_issues

        report = super().validate(
            budget=budget,
            extra_seed_types=extra_seed_types,
            extra_terminal_types=extra_terminal_types,
            resource_types=resource_types,
        )
        _staged_issues(
            report,
            self.stages,
            terminal=[*self.terminal_types, *extra_terminal_types],
            bindings=self.bindings,
        )
        _scratch_issues(report, self.bindings)
        return report

    def _finalize(
        self,
        *,
        budget: Budget | None = None,
        validate: bool = True,
        strict: bool = False,
        resource_types: Sequence[type] = (),
    ) -> ValidationReport | None:
        if self._stages:
            empty = [spec.name for spec in self._stages if not spec.bindings]
            if empty:
                raise ValueError(
                    f"Pipeline {self.name!r}: stage(s) "
                    f"{', '.join(empty)} have no bindings"
                )
        return super()._finalize(
            budget=budget,
            validate=validate,
            strict=strict,
            resource_types=resource_types,
        )


__all__ = [
    "Pipeline",
    "PipelineDefinition",
]
