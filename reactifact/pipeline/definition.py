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

if TYPE_CHECKING:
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
        seeds: Sequence[type | str] = (),
        terminal: Sequence[type | str] = (),
    ) -> ValidationReport:
        """Static contract check for this pipeline (no run, no LLM).

        `seed_type`/`answer_type` are used as the default seeds/terminal when
        set; pass `seeds=`/`terminal=` to override them. The check reads
        bindings (not pure agents), because the wake contract is wiring.
        """
        from ..validate import validate_contracts

        inferred_seeds: list[type | str] = list(seeds)
        inferred_terminal: list[type | str] = list(terminal)
        if not inferred_seeds and self.seed_type is not None:
            inferred_seeds.append(self.seed_type)
        if not inferred_terminal and self.answer_type is not None:
            inferred_terminal.append(self.answer_type)
        return validate_contracts(
            bindings=self.bindings,
            seeds=inferred_seeds,
            terminal=inferred_terminal,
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
        seeds: Sequence[type | str] = (),
        terminal: Sequence[type | str] = (),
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
            seeds=seeds,
            terminal=terminal,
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
        seeds: Sequence[type | str] = (),
        terminal: Sequence[type | str] = (),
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
            seeds=seeds,
            terminal=terminal,
        )
        self._frozen = True
        return app


def _compile(
    pipeline: PipelineDefinition,
    *,
    config: RunConfig | None,
    validate: bool,
    strict: bool,
    seeds: Sequence[type | str],
    terminal: Sequence[type | str],
) -> CompiledPipeline:
    from ..validate import ValidationError
    from .runner import CompiledPipeline

    report: ValidationReport | None = None
    if validate:
        report = pipeline.validate(seeds=seeds, terminal=terminal)
        if strict and report.warnings:
            raise ValidationError(report)
        report.raise_for_errors()
    return CompiledPipeline(pipeline, config=config, validation=report)


__all__ = [
    "Pipeline",
    "PipelineDefinition",
]
