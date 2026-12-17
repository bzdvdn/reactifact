"""The `Step` base class: output/input contracts and invocation helpers."""

from __future__ import annotations

import copy
import hashlib
import inspect
import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from typing import (
    TYPE_CHECKING,
    Any,
    cast,
    get_type_hints,
)

from ...artifacts import Artifact, ArtifactType
from ...consume import Consume, CorrelatedConsume
from ...context import Context
from ...effects import Effects, Handle
from ...interaction import Act, Ask, Resume
from ...patches import Patch
from ...policy import RetryPolicy
from ...provenance import DERIVED_FROM, RelationName
from ..annotations import Scope
from ..guard import Guard, normalize_guard
from ..invocation import (
    StepInvocation,
    current_step_context,
    current_step_invocation,
)
from ..select import Select, SelectSpec, TypedSelect
from .inputs import (
    _derive_consumes,
    _merge_param_selects,
    _merge_read_only_consumes,
    _normalize_consumes,
    _normalize_on,
    _normalize_param_selects,
    _normalize_selects,
    _param_types,
)
from .instructions import Drop, Edit, Emit, Ensure, Relate
from .produces import _normalize_types, infer_produces
from .scope import _scope_matches, _scope_value

if TYPE_CHECKING:
    from ...interaction import Progress
    from ...request import CurrentRequest


def _normalize_provenance(value: object) -> RelationName | str | None:
    if value is None or value is False:
        return None
    if value is True:
        return DERIVED_FROM
    if isinstance(value, (RelationName, str)):
        return value
    raise TypeError("Step.provenance must be a RelationName/str, bool or None")


class Step:
    """Describes the produced artifact type and how it is created.

    Declare the output with `produces = (Primary, Extra)` or via the return
    annotation of `run()`; the constructor forms `Step(Foo)` and
    `@step(Foo)` remain. `produces=()` is the target-only form (no creates).
    The first entry of `produces` is the primary output used by
    contracts/traces.

    A step that creates more than one artifact type declares all of them in
    `produces`: `produces = (Primary, Extra)` (or the same tuple in the
    constructor / `@step`). `Runtime._validate_patch_types` checks every
    `Create` against the union of `produces` across the group's steps.

    Inputs are the typed parameters of `run`/the `@step` function. Selection
    metadata is attached with `Annotated[T, Select...]` or
    `selects={parameter_name: Select}` (per-parameter, validated against the
    signature); an agent's `consumes` decides when the group wakes.
    `call.trigger` is the artifact behind the current event — guaranteed live
    for CREATED/UPDATED/STALE events; for a DELETED event it is `None` (use
    `call.event`).
    """

    #: Output contract: the artifact types this step may create. The first is
    #: the primary output (used for `.name`, provenance and traces); the rest
    #: are extra creates (what `also_creates` used to declare). `()` is valid
    #: for a side-effect-only step that only deletes/links.
    produces: tuple[ArtifactType, ...] | None = None
    #: Declarative delete contract for side-effect-only steps. Contracts show
    #: it; the runtime does not gate deletes on it.
    deletes: tuple[ArtifactType, ...] = ()
    #: Derived input contract. Public code declares inputs with annotations:
    #: `policy: Annotated[Doc, Select.by_field(...)]`; pass
    #: `selects={name: Select}` to `Step(...)` / `@step(...)` for per-parameter
    #: filters (the class attribute itself stays the derived tuple).
    selects: tuple[Any, ...] | None = None
    #: Per-parameter selections from `selects={name: Select}` (empty otherwise).
    param_selects: dict[str, Select]
    #: Dynamic run condition, evaluated `pre` (before input resolution) and
    #: `post` (after inputs are collected). A denied guard skips the step
    #: without running it or reporting missing inputs.
    guard: Guard | None = None
    #: Correlation scope for same-run lookups, e.g. `scope = "query_id"` or
    #: `scope = Scope("question_id", owner=Question)`. When set, typed inputs
    #: and `related()` are restricted to artifacts in the trigger's scope.
    scope: Scope | str | None = None
    #: Primary-output alias, used by `Step(Foo)`/`@step(Foo)` and 0.1.x code.
    artifact_type: ArtifactType | None = None
    #: Hard per-step deadline, in seconds. The runtime cancels this step when
    #: it passes; the agent then fails (and `Group.retry`, if set, may retry
    #: the whole agent). `Group.timeout` remains the outer bound.
    timeout: float | None = None
    #: Scheduling priority within a generation (lower runs earlier), copied to
    #: the implicit group that `Runtime(steps=...)` creates.
    priority: int = 0
    #: Parallel executions of this step, copied to the implicit group.
    concurrency_limit: int | None = None
    #: Declarative provenance: when set, every artifact this step creates is
    #: linked to the inputs it actually resolved, `created —relation→ input`.
    #: Use `reactifact.provenance` constants (`DERIVED_FROM`, `SUPPORTED_BY`,
    #: …); `True` means `derived_from`, `None`/`False` disables. Custom strings
    #: are allowed.
    provenance: RelationName | str | bool | None = None
    #: Retry policy for this step, copied to the implicit group created by
    #: `Runtime(steps=...)`. `Group` remains for shared retry across steps.
    retry: RetryPolicy | None = None
    #: Stable id for return-style creates: when true, a created model gets
    #: `type:trigger:content-hash` instead of a random id, so a re-trigger
    #: refreshes the same artifact instead of duplicating it. The decorator
    #: turns this on when `produces` is inferred from the return annotation.
    once: bool = False
    #: Set by `bind()` for `@step`-decorated methods; the owner is passed as
    #: the first positional argument by `invoke_step`.
    _owner: Any = None
    #: Per-group gate override, set by `StepReaction`/`Group.step(on=...)`.
    #: `None` means the step gates on its own typed inputs.
    _gate_override: tuple[Consume, ...] | None = None

    def _class_input_attr(self, name: str) -> Any:
        for cls in type(self).__mro__:
            if cls is Step:
                break
            if name in cls.__dict__:
                return cls.__dict__[name]
        return None

    # Compatibility shims: the implementations live in `inputs.py`/`produces.py`.
    _normalize_types = staticmethod(_normalize_types)
    _normalize_consumes = staticmethod(_normalize_consumes)
    _normalize_selects = staticmethod(_normalize_selects)
    _normalize_on = staticmethod(_normalize_on)
    _derive_consumes = staticmethod(_derive_consumes)
    _merge_read_only_consumes = staticmethod(_merge_read_only_consumes)

    def __init__(
        self,
        artifact_type: ArtifactType | None = None,
        *,
        produces: ArtifactType | Sequence[ArtifactType] | None = None,
        deletes: ArtifactType | Sequence[ArtifactType] | None = None,
        select: Select
        | type[Select[Any]]
        | Consume
        | ArtifactType
        | Sequence[Select | type[Select[Any]] | Consume | ArtifactType]
        | None = None,
        selects: Mapping[str, Select | TypedSelect] | None = None,
        _inputs: (
            Select
            | type[Select[Any]]
            | Consume
            | ArtifactType
            | Sequence[Select | type[Select[Any]] | Consume | ArtifactType]
            | None
        ) = None,
        guard: Guard | Sequence[Guard] | Callable[..., Any] | None = None,
        timeout: float | None = None,
        provenance: RelationName | str | bool | None = None,
        scope: Scope | str | None = None,
        priority: int | None = None,
        concurrency_limit: int | None = None,
        name: str | None = None,
        retry: RetryPolicy | None = None,
        once: bool | None = None,
    ):
        removed_attrs = {
            "on": "Pipeline.on(trigger, step)",
            "consumes": "annotations + Pipeline.on(trigger, step)",
            "reacts_to": "Select.on_create/on_update/after_delete",
            "also_creates": "produces=(Primary, Extra)",
        }
        for attr, replacement in removed_attrs.items():
            if attr in type(self).__dict__:
                raise TypeError(
                    f"{type(self).__name__} declares removed `{attr}`; "
                    f"use {replacement} instead."
                )
        resolved_produces = self._normalize_types(produces, label="produces")
        if resolved_produces is None:
            resolved_produces = self._normalize_types(
                getattr(self.__class__, "produces", None), label="produces"
            )
        legacy_type = artifact_type or self.__class__.artifact_type
        if resolved_produces is None and legacy_type is not None:
            resolved_produces = (legacy_type,)
        if resolved_produces is None and type(self).run is not Step.run:
            resolved_produces = infer_produces(type(self).run)
        if resolved_produces is None:
            hint = ""
            target = getattr(self, "_func", None)
            if target is None and type(self).run is not Step.run:
                target = type(self).run
            if target is not None:
                try:
                    return_hint = get_type_hints(target, include_extras=True).get(
                        "return", inspect.Parameter.empty
                    )
                except Exception:  # noqa: BLE001 — best-effort message only
                    return_hint = inspect.Parameter.empty
                if return_hint in (Emit, Ensure):
                    hint = (
                        f" Bare `{return_hint.__name__}` cannot infer `produces`; "
                        f"annotate as `{return_hint.__name__}[Model]` or pass "
                        "produces=..."
                    )
            raise ValueError(
                "produces must be provided (a type, a sequence of types, or "
                "Step(Foo)) or inferred from run()'s return annotation; "
                "use produces=() for a side-effect-only step" + hint
            )
        self.produces = resolved_produces
        self.artifact_type = resolved_produces[0] if resolved_produces else legacy_type
        resolved_deletes = self._normalize_types(deletes, label="deletes")
        if resolved_deletes is None:
            resolved_deletes = self._normalize_types(
                getattr(self.__class__, "deletes", None), label="deletes"
            )
        self.deletes = resolved_deletes or ()

        supplied = [value for value in (select, selects, _inputs) if value is not None]
        if len(supplied) > 1:
            raise TypeError(
                "Step takes one input contract: select=, selects= or the "
                "internal _inputs=, not both"
            )
        class_selects = self._class_input_attr("selects")
        if isinstance(class_selects, Mapping):
            raise TypeError(
                "Step.selects is the derived input contract; pass a "
                "per-parameter mapping as Step(selects={...}) or "
                "@step(selects={...})"
            )
        raw_param_selects = selects
        param_selects = (
            _normalize_param_selects(raw_param_selects)
            if isinstance(raw_param_selects, Mapping)
            else None
        )
        if param_selects is not None and (select is not None or _inputs is not None):
            raise TypeError(
                "Step takes one input contract: select= or selects=, not both"
            )
        resolved_consumes: tuple[Consume, ...] | None
        if param_selects is not None:
            target = type(self).run if type(self).run is not Step.run else None
            if target is None:
                raise TypeError(
                    "selects= needs a Step.run() with typed parameters; "
                    "use @step(selects=...) for a function step"
                )
            _param_types(
                target,
                param_selects,
                step_name=name or type(self).__name__,
            )
            resolved_consumes = _merge_param_selects(target, param_selects)
            self.param_selects = dict(param_selects)
            self._explicit_inputs = True
        else:
            self.param_selects = {}
            raw_inputs = select if select is not None else _inputs
            explicit = self._normalize_selects(raw_inputs)
            if explicit is None:
                explicit = self._normalize_selects(self._class_input_attr("selects"))
            if explicit is None:
                explicit = self._normalize_selects(self._class_input_attr("select"))
            self._explicit_inputs = explicit is not None
            if explicit is not None:
                # Explicit `select`/`selects` are gate/selection contracts; whether
                # an input must exist is `Select.required`, not the declaration
                # style. Presence still does not gate an explicit step.
                resolved_consumes = (
                    self._merge_read_only_consumes(explicit, type(self).run)
                    if type(self).run is not Step.run
                    else explicit
                )
            elif type(self).run is not Step.run:
                resolved_consumes = self._derive_consumes(type(self).run)
            else:
                resolved_consumes = None
        self.selects = (
            tuple(Select.from_consume(consume) for consume in resolved_consumes)
            if resolved_consumes is not None
            else None
        )
        self.guard = normalize_guard(
            guard if guard is not None else getattr(self.__class__, "guard", None)
        )
        self.scope = (
            scope if scope is not None else getattr(self.__class__, "scope", None)
        )
        self.timeout = (
            timeout if timeout is not None else getattr(self.__class__, "timeout", None)
        )
        if self.timeout is not None:
            if not isinstance(self.timeout, (int, float)):
                raise TypeError("Step.timeout must be a number or None")
            if self.timeout <= 0:
                raise ValueError("Step.timeout must be > 0")
        raw_provenance = provenance
        if raw_provenance is None:
            raw_provenance = getattr(self.__class__, "provenance", None)
        self.provenance = _normalize_provenance(raw_provenance)
        self.priority = (
            priority if priority is not None else getattr(self.__class__, "priority", 0)
        )
        if not isinstance(self.priority, int):
            raise TypeError("Step.priority must be an int")
        self.concurrency_limit = (
            concurrency_limit
            if concurrency_limit is not None
            else getattr(self.__class__, "concurrency_limit", None)
        )
        if self.concurrency_limit is not None and self.concurrency_limit <= 0:
            raise ValueError("Step.concurrency_limit must be > 0")
        if name is not None:
            self.name = name
        self.retry = (
            retry if retry is not None else getattr(self.__class__, "retry", None)
        )
        if self.retry is not None and not isinstance(self.retry, RetryPolicy):
            raise TypeError("Step.retry must be a RetryPolicy or None")
        self.once = once if once is not None else getattr(self.__class__, "once", False)
        if not isinstance(self.once, bool):
            raise TypeError("Step.once must be a bool")

    @property
    def inputs(self) -> tuple[Select, ...]:
        """The public input contract: one `Select` per artifact type."""
        return tuple(self.selects or ())

    def _gate_source(self) -> str:
        """Where this step's execution gate comes from."""
        if getattr(self, "_gate_override", None) is not None:
            return "reaction"
        if getattr(self, "_explicit_inputs", False):
            return "select"
        if self.gate_specs():
            return "implicit"
        return ""

    def input_specs(self) -> tuple[SelectSpec, ...]:
        """Stable descriptions of the step's inputs (contracts/UIs)."""
        source = self._gate_source()
        return tuple(
            replace(select.describe(), gate_source=source) for select in self.inputs
        )

    def signature(self) -> str:
        """`name: reads -> produces`, the compact one-line wiring view."""
        reads = ", ".join(
            f"{spec.artifact}({spec.condition})" if spec.condition else spec.artifact
            for spec in self.input_specs()
        )
        produces = ", ".join(
            getattr(item, "__name__", str(item)) for item in (self.produces or ())
        )
        return f"{self.name}: {reads or '—'} -> {produces or '—'}"

    def wake_specs(self) -> tuple[Consume, ...] | None:
        """Runtime view of the step's inputs (collection, not agent wake)."""
        if not self.selects:
            return None
        return tuple(select.to_consume() for select in self.selects)

    def gate_specs(self) -> tuple[Consume, ...] | None:
        """The step's gated typed inputs (its implicit reaction contract)."""
        override = getattr(self, "_gate_override", None)
        if override is not None:
            return cast("tuple[Consume, ...]", override)
        gated = [select for select in (self.selects or ()) if select.gate]
        if not gated:
            return None
        return tuple(select.to_consume() for select in gated)

    def _with_gate(self, specs: tuple[Consume, ...]) -> Step:
        """A copy of this step gated by `specs` instead of its typed inputs.

        Internal: `StepReaction` uses it to attach a per-step wake contract
        inside a group without adding state to the step itself.
        """
        clone = copy.copy(self)
        clone._gate_override = tuple(specs)
        # A reaction is an explicit gate: its specs are an OR, so the step
        # must not require every listed type to be present.
        clone._explicit_inputs = True
        # The typed parameters are reads once a reaction owns the gate. Keep
        # the collected selectors, but expose them as read-only in contracts.
        if clone.selects:
            clone.selects = tuple(
                replace(select, gate=False) for select in clone.selects
            )
        return clone

    def join_spec(self, artifact_type: type | None = None) -> CorrelatedConsume | None:
        """The correlated AND contract in `on` (optionally for one part type)."""
        for consume in self.gate_specs() or ():
            if not isinstance(consume, CorrelatedConsume):
                continue
            if artifact_type is None or artifact_type in consume.require:
                return consume
        return None

    def bind(self, owner: Any) -> Step:
        """Bind a `@step`-decorated method to its owning instance."""
        clone = copy.copy(self)
        if getattr(self, "_func", None) is not None:
            clone._owner = owner
        return clone

    def collect_inputs(self, context: Context) -> list[Artifact[Any]]:
        """Artifacts this step reads, in declaration order."""
        specs = self.wake_specs()
        if not specs:
            return []
        inputs: list[Artifact[Any]] = []
        for consume in specs:
            inputs.extend(consume.collect(context))
        return inputs

    @property
    def context(self) -> Context:
        """The `Context` of the current run (`current_step_context()`).

        Only meaningful inside `run()`; raises outside a runtime execution.
        """
        context = current_step_context()
        if context is None:
            raise RuntimeError(
                "Step.context is only available while the runtime executes "
                "this step — read it inside run(), not before it."
            )
        return context

    @property
    def request(self) -> CurrentRequest:
        """The active turn's per-request payload (`Runtime.arun(request=...)`).

        The same data as `StepInvocation.request` / `current_request()`, as a small
        read-only `CurrentRequest` mapping. Empty outside a request.
        """
        from ...request import current_request

        return current_request()

    @property
    def progress(self) -> Progress:
        """The `Progress` collaborator for the current run.

        A thin view over `Context.announce`; use it from a class step (or a
        custom `ToolUse` subclass) without adding a `progress` parameter:
        `self.progress("Planning…")`.
        """
        from ...interaction import Progress

        return Progress(self.context.announce)

    @property
    def cursor(self) -> dict[type, dict[str, int]]:
        """The input cursor of the current run (type → {artifact id → version})."""
        call = current_step_invocation()
        if call is None:
            return {}
        return {
            artifact_type: dict(vector) for artifact_type, vector in call.cursor.items()
        }

    @property
    def scope_value(self) -> Any:
        """The current run's correlation value (e.g. its `query_id`)."""
        call = current_step_invocation()
        if call is None:
            return None
        if call.scope is not None:
            return call.scope
        if self.scope is None:
            return None
        return _scope_value(self.scope, call.trigger)

    def related_all(self, artifact_type: ArtifactType) -> list[Artifact[Any]]:
        """Artifacts of a type from the current run's scope."""
        artifacts = self.context.list_artifacts(artifact_type)
        if self.scope is None:
            return artifacts
        value = self.scope_value
        if value is None:
            return artifacts
        return [
            artifact
            for artifact in artifacts
            if _scope_matches(self.scope, value, artifact)
        ]

    def related(self, artifact_type: ArtifactType) -> Artifact[Any] | None:
        """The latest same-scope artifact of a type, or `None`."""
        artifacts = self.related_all(artifact_type)
        return artifacts[-1] if artifacts else None

    async def run(self, *args: Any, **kwargs: Any) -> Any:
        """Do this step's work. Override this in new code.

        Declare typed inputs and return the output(s):

            async def run(self, question: Question) -> Answer: ...

        One annotated `StepInvocation` parameter still works for steps that need the raw invocation.
        """
        return None

    #: Explicit display name (set by e.g. tool-use produces); when unset,
    #: `name` derives a readable one from the class/function/artifact type.
    _name: str | None = None

    @property
    def name(self) -> str:
        """A human-readable name for traces/logs.

        Subclass-style produces use their class name; an ``@step``-decorated
        function uses the wrapped function's name; a bare ``Step(Model)``
        (declared only to widen an agent's allowed ``Create`` types) falls back
        to its output artifact type — otherwise every such no-op would show up
        as a generic ``Step``. An explicit ``name`` (e.g. a tool-use produce's)
        always wins.
        """
        explicit = getattr(self, "_name", None)
        if explicit:
            return str(explicit)
        cls = type(self).__name__
        if cls not in ("Step", "_FunctionStep"):
            return cls
        func = getattr(self, "_func", None)
        if func is not None:
            return str(getattr(func, "__name__", cls))
        artifact = getattr(self.artifact_type, "__name__", "")
        return "Step" if artifact else cls

    @name.setter
    def name(self, value: str) -> None:
        self._name = value

    def _return_id(self, data: Any, call: StepInvocation | None) -> str | None:
        """A stable id for a return-style create, when `once` is on."""
        if not self.once or call is None or call.trigger is None:
            return None
        payload = json.dumps(
            data.model_dump(mode="json"), sort_keys=True, default=str
        ).encode("utf-8")
        digest = hashlib.sha256(payload).hexdigest()[:12]
        return f"{type(data).__name__.lower()}:{call.trigger.id}:{digest}"

    def _apply_result(
        self,
        result: Any,
        effects: Effects,
        call: StepInvocation | None = None,
    ) -> None:
        """Writes a `@step`-decorated function's return-style result into
        the effect slot (§24).

        `None` — nothing; a model, a list or a tuple of models — creates;
        a Patch — a legacy escape (its operations are appended to the effects).
        """
        if result is None:
            return
        if isinstance(result, Handle):
            # The handle already points at an effect written by the step.
            return
        if isinstance(result, (Ask, Act, Resume)):
            result.apply(effects)
            return
        # Typed Outbox result from the new Flow model may also be returned by
        # legacy @step callables during migration; map it to the same
        # idempotent PendingAction the flow node handler creates.
        from ...flow.primitives import Outbox

        if isinstance(result, Outbox):
            from ...interrupt import PendingAction

            payload = result.payload
            if not hasattr(payload, "model_dump"):
                raise TypeError("Outbox payload must be a Pydantic model")
            kind = result.kind or type(payload).__name__.lower()
            action = PendingAction(
                kind=kind,
                idempotency_key=result.idempotency_key,
                payload=payload.model_dump(mode="json"),
            )
            effects.create_once(
                action,
                id=result.id or f"action:{result.idempotency_key}",
            )
            return
        if isinstance(result, Emit):
            handle = effects.create(result.data, id=result.id)
            for relation, target in result.links:
                handle.link(relation, target)
            return
        if isinstance(result, Ensure):
            artifact_id = result.id
            if artifact_id is None:
                source = result.source
                source_id = source if isinstance(source, str) else source.id
                artifact_id = (
                    f"{result.prefix or type(result.data).__name__.lower()}:{source_id}"
                )
            ensured = effects.create_once(result.data, id=artifact_id)
            if ensured is None:
                return
            for relation, target in result.links:
                ensured.link(relation, target)
            return
        if isinstance(result, Edit):
            target = (
                result.artifact
                if isinstance(result.artifact, Artifact)
                else effects.context.get(result.artifact)
            )
            if target is None:
                raise ValueError(f"Edit target {result.artifact!r} does not exist")
            effects.update(
                target,
                expected_version=result.expected_version,
                **result.fields,
            )
            return
        if isinstance(result, Drop):
            effects.delete(result.artifact)
            return
        if isinstance(result, Relate):
            effects.link(result.source, result.relation, result.target)
            return
        if isinstance(result, Patch):
            for op in result.operations:
                effects.add(op)
            return
        if isinstance(result, (list, tuple)):
            for item in result:
                self._apply_result(item, effects, call)
        else:
            effects.create(result, id=self._return_id(result, call))
