"""Pipeline definitions: wiring plus the static contract.

`Pipeline` is the authoring object and the definition: it owns bindings,
branches, stages and seed/answer models, and `compile()` turns it into a
runnable `CompiledPipeline` app. `Agent` stays pure; `Binding` carries the
`Consume` wiring. Runtime resources live in `RunConfig`, not on the definition.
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
    from .config import RunConfig
    from .runner import CompiledPipeline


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
    type `Chat`, `Daemon` and `Runtime(pipeline=...)` accept, so a custom
    definition can still be validated and compiled.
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
    ) -> ValidationReport:
        """Static contract check for this pipeline (no run, no LLM).

        Seeds and terminal types live on the definition (`seed_type`,
        `answer_type`, `extra_seed_types`, `extra_terminal_types`); the check
        reads bindings, because the wake contract is wiring. ``budget``
        suppresses cycle warnings, and ``allow_cycles`` (set on the pipeline)
        declares expected loops explicitly.
        """
        from ..validate import validate_contracts

        seeds = [*self.seed_types, *extra_seed_types]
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

    def schedule(self) -> Schedule:
        """Deprecated alias for `turn_schedule`."""
        warnings.warn(
            "Pipeline.schedule() is deprecated; use turn_schedule",
            DeprecationWarning,
            stacklevel=2,
        )
        return self.turn_schedule

    def compile(
        self,
        *,
        config: RunConfig | None = None,
        validate: bool = True,
        strict: bool = False,
    ) -> CompiledPipeline:
        """Compile this definition into a runnable `CompiledPipeline` app.

        By default the static contract is checked before the app is built:
        errors raise `ValidationError`; warnings are kept on
        ``app.validation``. ``strict=True`` also fails on warnings, and
        ``validate=False`` skips the check for partial or dynamic pipelines.
        The turn strategy follows the definition: staged when it declares
        stages, reactive otherwise. The returned app exposes `run`/`arun`,
        `run_context`/`arun_context`, `chat()`, `runtime(context)` and the
        transport adapters (`http`, `router`, `as_tool`, `test_client`).
        """
        return _compile(
            self,
            config=config,
            validate=validate,
            strict=strict,
        )


class Pipeline(WiringMixin, PipelineDefinition):
    """A typed, reactive pipeline: author it, then `compile()` it.

    ```python
    pipeline = Pipeline(seed_type=Question, answer_type=Answer)
    pipeline.bind(agent, consumes=Question)

    app = pipeline.compile(config=RunConfig(...))
    app.pipeline is pipeline
    ```

    A pipeline can be flat (`bind`/`mount`/`branch`) or staged; stages are
    execution barriers. `compile()` validates the contract and freezes the
    wiring, so a compiled app cannot drift from its definition.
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

    def compile(
        self,
        *,
        config: RunConfig | None = None,
        validate: bool = True,
        strict: bool = False,
    ) -> CompiledPipeline:
        """Validate the wiring, freeze it, and return the runnable app."""
        if self._stages:
            empty = [spec.name for spec in self._stages if not spec.bindings]
            if empty:
                raise ValueError(
                    f"Pipeline {self.name!r}: stage(s) "
                    f"{', '.join(empty)} have no bindings"
                )
        elif not self._bindings:
            raise ValueError(f"Pipeline {self.name!r} has no bindings")

        app = _compile(
            self,
            config=config,
            validate=validate,
            strict=strict,
        )
        self._frozen = True
        return app


def _compile(
    pipeline: PipelineDefinition,
    *,
    config: RunConfig | None,
    validate: bool,
    strict: bool,
) -> CompiledPipeline:
    from ..validate import ValidationError
    from .runner import CompiledPipeline

    report: ValidationReport | None = None
    if validate:
        report = pipeline.validate(
            budget=config.budget if config is not None else None,
        )
        if strict and report.warnings:
            raise ValidationError(report)
        report.raise_for_errors()
    return CompiledPipeline(pipeline, config=config, validation=report)


__all__ = [
    "Pipeline",
    "PipelineDefinition",
]
