"""Pipeline definitions: wiring plus the static contract.

`Pipeline` is the authoring object and the definition: it owns groups,
branches, stages and seed/answer models. Call `pipeline.to_application()` to
validate/freeze it and get a runnable `Application`; `Application(pipeline)`
remains the low-level form. Runtime resources live in `RunConfig`, not on the
definition.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import TYPE_CHECKING, Any, cast

from pydantic import BaseModel

from .._group import Group
from .._step import Step
from ..provenance import DERIVED_FROM, RelationName
from .schedule import ReactiveSchedule, Schedule, Stage, StagedSchedule
from .wiring import Branch, WiringMixin, _StageSpec

if TYPE_CHECKING:
    from ..application import Application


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
    from ..contracts.wiring import ArtifactWiring, WiringReport
    from ..validate import ValidationReport


def _unique_groups(groups: Sequence[Group]) -> list[Group]:
    """One entry per group identity, preserving order."""
    seen: set[int] = set()
    unique: list[Group] = []
    for group in groups:
        if id(group) in seen:
            continue
        seen.add(id(group))
        unique.append(group)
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
    _wiring_cache: WiringReport | None = None

    @property
    def seed_types(self) -> tuple[type | str, ...]:
        """All declared seeds: the primary ``seed_type`` plus extras."""
        return _contract_types(self.seed_type, ())

    @property
    def terminal_types(self) -> tuple[type | str, ...]:
        """All declared terminals: the primary ``answer_type`` plus extras."""
        return _contract_types(self.answer_type, ())

    @property
    def steps(self) -> list[Step] | None:
        raise NotImplementedError

    @property
    def groups(self) -> list[Group]:
        raise NotImplementedError

    @property
    def branches(self) -> tuple[Branch, ...]:
        raise NotImplementedError

    def _reported_groups(self) -> list[Group]:
        """Groups as they appear in contracts/traces (one entry each)."""
        return self.groups

    def validate(
        self,
        *,
        budget: Budget | None = None,
        extra_seed_types: Sequence[type | str] = (),
        extra_terminal_types: Sequence[type | str] = (),
        resource_types: Sequence[type] = (),
        allow_cycles: bool | Iterable[type | str] | None = None,
    ) -> ValidationReport:
        """Static contract check for this pipeline (no run, no LLM).

        Seeds and terminal types live on the definition (`seed_type`,
        `answer_type`, `extra_seed_types`, `extra_terminal_types`); the check
        reads groups, because the wake contract is wiring. ``budget``
        suppresses cycle warnings, and ``allow_cycles`` (set on the pipeline)
        declares expected loops explicitly. Pass ``allow_cycles=True`` for a
        quick local check or a list of types for intentional loops.
        """
        from ..validate import validate_contracts

        seeds = [*self.seed_types, *extra_seed_types, *resource_types]
        terminal = [*self.terminal_types, *extra_terminal_types]
        return validate_contracts(
            groups=self.groups,
            seeds=seeds,
            terminal=terminal,
            resource_types=resource_types,
            budget=budget,
            allow_cycles=(self.allow_cycles if allow_cycles is None else allow_cycles),
        )

    def describe(self) -> ContractReport:
        """The static contract plus seed/answer JSON Schemas.

        The transport-neutral "OpenAPI": the CLI prints it, the HTTP adapter
        serves it as `/api/contracts`, and MCP/tool adapters read the same
        models. It never runs the pipeline.
        """
        from ..contracts.report import ContractReport, describe_contracts

        base = describe_contracts(self.groups, branches=self.branches)
        return ContractReport(
            agents=base.agents,
            branches=base.branches,
            wiring=self.wiring(validate=True),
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

    def wiring(self, *, validate: bool = True) -> WiringReport:
        """The reading view of the wiring: one row per step plus artifacts.

        Unlike `describe()` (the structured contract), this is meant to be
        read: `step | wake | gate | reads | produces | deletes | scope`, and an
        artifact inventory with `seed`/`internal`/`terminal` roles and the
        groups that produce/consume each type. Derived, never hand-maintained.

        `validate=True` (the default) marks rows and artifacts with `!!`
        errors and `~` warnings from the static contract check; pass
        `validate=False` for the fast, "as declared" view.
        """
        from ..contracts.wiring import build_wiring

        if validate and self._frozen and self._wiring_cache is not None:
            return self._wiring_cache
        report = self.validate() if validate else None
        result = build_wiring(
            self.groups,
            seeds=self.seed_types,
            terminal=self.terminal_types,
            validation=report,
        )
        if validate and self._frozen:
            self._wiring_cache = result
        return result

    def artifacts(self) -> tuple[ArtifactWiring, ...]:
        """Every artifact type in this pipeline, with its producers/consumers."""
        return self.wiring(validate=False).artifacts

    def artifact_mermaid(self) -> str:
        """An artifact-first Mermaid flow derived from `wiring()`."""
        return self.wiring(validate=False).to_mermaid()

    def mermaid(self, *, with_stages: bool = True) -> str:
        """Render this pipeline's declared groups as a Mermaid flowchart."""
        from ..viz import blueprint

        return blueprint(
            self.groups,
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
        if not self.groups:
            raise ValueError(f"Pipeline {self.name!r} has no groups")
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


class _FlowNode:
    """One registered node-first callable (experimental authoring form)."""

    __slots__ = ("callable", "key", "step", "group")

    def __init__(self, callable_obj: Any, key: Any, step: Step, group: Group):
        self.callable = callable_obj
        self.key = key
        self.step = step
        self.group = group


class Pipeline(WiringMixin, PipelineDefinition):
    """A typed, reactive pipeline: author it, then pass it to `Application`.

    ```python
    pipeline = Pipeline(seed_type=Question, answer_type=Answer)
    pipeline.on(Question, group)

    app = Application(pipeline, config=RunConfig(...))
    app.pipeline is pipeline
    ```

    A pipeline can be flat (`on`/`mount`/`branch`) or staged; stages are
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
        self._groups: list[Group] = []
        self._stages: list[_StageSpec] = []
        self._branches: list[Branch] = []
        self._flow_nodes: list[_FlowNode] = []
        self._flow_start: _FlowNode | None = None
        self._flow_finish: _FlowNode | None = None
        self._wiring_cache: WiringReport | None = None
        self._current_stage: _StageSpec | None = None
        self._frozen = False
        self.name = name or "pipeline"
        self.seed_type = seed_type
        self.seed_field = seed_field
        self.answer_type = answer_type
        self._extra_seed_types = tuple(extra_seed_types)
        self._extra_terminal_types = tuple(extra_terminal_types)
        self.allow_cycles = allow_cycles

    def to_application(
        self,
        config: Any | None = None,
        *,
        validate: bool = True,
        strict: bool = False,
        resource_types: Sequence[type] = (),
    ) -> Application:
        """Build a runnable `Application` from this definition.

        This is the canonical boundary between authoring and runtime:
        `Pipeline` owns the definition; `Application` owns resources,
        lifecycle and transports:

            app = pipeline.to_application(config=RunConfig(...))

        `Application(pipeline, ...)` remains the low-level form.
        """
        from ..application import Application

        return Application(
            self,
            config,
            validate=validate,
            strict=strict,
            resource_types=resource_types,
        )

    def _flow_node(self, fn: Any) -> _FlowNode:
        from ..flow.nodes import callable_key

        key = callable_key(fn)
        for item in self._flow_nodes:
            if item.key == key:
                return item
        raise TypeError(
            "Pipeline.start/finish: node callable is not registered; "
            "register it with Pipeline.node(...) first"
        )

    def node(
        self,
        fn: Callable[..., Any] | None = None,
        *,
        name: str | None = None,
        selects: Mapping[str, Any] | None = None,
        provenance: RelationName | str | bool | None = DERIVED_FROM,
        retry: Any = None,
        timeout: float | None = None,
        priority: int | None = None,
        concurrency_limit: int | None = None,
        capabilities: Sequence[str] | None = None,
    ) -> Any:
        """Register one typed callable as an experimental flow node.

        Usable as ``pipeline.node(fn, ...)`` or ``@pipeline.node(...)``. The
        callable's typed parameters declare artifact inputs and injected
        resources; its return annotation declares artifacts/Artifact/Human/
        Linked/Outbox results. ``selects=`` narrows input selection per
        parameter; ``provenance=`` sets the default relation for unmarked gated
        inputs (``None``/``False`` disables automatic links). The original
        callable is returned unchanged, so it stays directly testable.
        """
        from ..flow.nodes import build_node_step, callable_key, make_human_bridge

        if fn is None:

            def decorator(func: Callable[..., Any]) -> Callable[..., Any]:
                return cast(
                    Callable[..., Any],
                    self.node(
                        func,
                        name=name,
                        selects=selects,
                        provenance=provenance,
                        retry=retry,
                        timeout=timeout,
                        priority=priority,
                        concurrency_limit=concurrency_limit,
                        capabilities=capabilities,
                    ),
                )

            return decorator

        self._check_mutable()
        _wrapped, node_step, gates = build_node_step(
            fn, selects=selects, provenance=provenance
        )
        key = callable_key(fn)
        if any(item.key == key for item in self._flow_nodes):
            raise ValueError(
                f"Pipeline {self.name!r}: node callable is already registered"
            )
        group = self.on(
            list(gates),
            node_step,
            name=name,
            retry=retry,
            timeout=timeout,
            priority=priority,
            concurrency_limit=concurrency_limit,
            capabilities=capabilities,
        )
        assert isinstance(group, Group)
        node_step._human_marker_base = (
            f"{self.name}:{group.name}:{len(self._flow_nodes)}"
        )
        self._flow_nodes.append(_FlowNode(fn, key, node_step, group))
        for index, answer_type in enumerate(getattr(node_step, "_human_answers", ())):
            consume, bridge = make_human_bridge(node_step, answer_type, index=index)
            self.on(
                [consume],
                bridge,
                name=f"{group.name}:human:{answer_type.__name__}:{index}",
            )
        return fn

    def start(
        self,
        node: Callable[..., Any],
        *,
        seed: type[BaseModel] | None = None,
    ) -> Pipeline:
        """Mark a registered node as the entry point and infer the seed type."""
        from ..flow.nodes import infer_seed

        self._check_mutable()
        spec = self._flow_node(node)
        seed_type = infer_seed(spec.step, seed)
        if self._flow_start is not None and self._flow_start.key != spec.key:
            raise ValueError(
                f"Pipeline {self.name!r}: start is already set to another node"
            )
        if self.seed_type is not None and self.seed_type is not seed_type:
            raise ValueError(
                f"Pipeline {self.name!r}: start seed {seed_type.__name__} "
                f"conflicts with seed_type={getattr(self.seed_type, '__name__', self.seed_type)!r}"
            )
        self._flow_start = spec
        self.seed_type = seed_type
        self._wiring_cache = None
        return self

    def finish(
        self,
        node: Callable[..., Any],
        *,
        answer: type[BaseModel] | None = None,
    ) -> Pipeline:
        """Mark a registered node as the terminal and infer the answer type."""
        from ..flow.nodes import infer_answer

        self._check_mutable()
        spec = self._flow_node(node)
        answer_type = infer_answer(spec.step, answer)
        if self._flow_finish is not None and self._flow_finish.key != spec.key:
            raise ValueError(
                f"Pipeline {self.name!r}: finish is already set to another node"
            )
        if self.answer_type is not None and self.answer_type is not answer_type:
            raise ValueError(
                f"Pipeline {self.name!r}: finish answer {answer_type.__name__} "
                f"conflicts with answer_type={getattr(self.answer_type, '__name__', self.answer_type)!r}"
            )
        self._flow_finish = spec
        self.answer_type = answer_type
        self._wiring_cache = None
        return self

    @property
    def seed_types(self) -> tuple[type | str, ...]:
        return _contract_types(self.seed_type, self._extra_seed_types)

    @property
    def terminal_types(self) -> tuple[type | str, ...]:
        return _contract_types(self.answer_type, self._extra_terminal_types)

    @property
    def steps(self) -> list[Step] | None:
        return None

    @property
    def groups(self) -> list[Group]:
        """The wiring units, in order (canonical name)."""
        if self._stages:
            return [group for stage in self._stages for group in stage.groups]
        return _unique_groups(list(self._groups))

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
                spec.groups,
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
        allow_cycles: bool | Iterable[type | str] | None = None,
    ) -> ValidationReport:
        from ..validate import _scratch_issues, _staged_issues

        report = super().validate(
            budget=budget,
            extra_seed_types=extra_seed_types,
            extra_terminal_types=extra_terminal_types,
            resource_types=resource_types,
            allow_cycles=allow_cycles,
        )
        _staged_issues(
            report,
            self.stages,
            terminal=[*self.terminal_types, *extra_terminal_types],
            agents=self.groups,
        )
        _scratch_issues(report, self.groups)
        return report

    def _finalize(
        self,
        *,
        budget: Budget | None = None,
        validate: bool = True,
        strict: bool = False,
        resource_types: Sequence[type] = (),
    ) -> ValidationReport | None:
        if self._flow_nodes and (self._flow_start is None or self._flow_finish is None):
            missing = "start(...)" if self._flow_start is None else "finish(...)"
            raise ValueError(
                f"Pipeline {self.name!r} uses node-first authoring; call {missing} "
                "before building an Application"
            )
        if self._stages:
            empty = [spec.name for spec in self._stages if not spec.groups]
            if empty:
                raise ValueError(
                    f"Pipeline {self.name!r}: stage(s) "
                    f"{', '.join(empty)} have no groups"
                )
        report = super()._finalize(
            budget=budget,
            validate=validate,
            strict=strict,
            resource_types=resource_types,
        )
        if report is not None:
            from ..contracts.wiring import build_wiring

            self._wiring_cache = build_wiring(
                self.groups,
                seeds=self.seed_types,
                terminal=self.terminal_types,
                validation=report,
            )
        return report


__all__ = [
    "Pipeline",
    "PipelineDefinition",
]
