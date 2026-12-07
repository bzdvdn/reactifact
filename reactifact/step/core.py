"""The Step base class and its input-contract derivation."""

from __future__ import annotations

import copy
import hashlib
import inspect
import json
import types
import warnings
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import (
    TYPE_CHECKING,
    Annotated,
    Any,
    Generic,
    Union,
    cast,
    get_args,
    get_origin,
    get_type_hints,
)

from pydantic import BaseModel
from typing_extensions import TypeVar

from ..artifacts import Artifact, ArtifactType
from ..consume import Consume, CorrelatedConsume
from ..context import Context
from ..di import from_key_of
from ..effects import Effects, Handle
from ..events import Event
from ..interaction import Act, Ask, Resume
from ..interrupt import PendingAction, PendingQuestion
from ..patches import Patch
from ..policy import RetryPolicy
from ..provenance import DERIVED_FROM, RelationName
from .annotations import Scope, When, is_latest_metadata
from .guard import Guard, normalize_guard
from .invocation import (
    StepInvocation,
    current_step_context,
    current_step_invocation,
)
from .select import Select, _TypedSelect

if TYPE_CHECKING:
    from ..interaction import Progress
    from ..request import CurrentRequest

_T = TypeVar("_T", bound=BaseModel, default=Any)
_S = TypeVar("_S", bound=BaseModel, default=Any)


def _normalize_provenance(
    value: RelationName | str | bool | None,
) -> RelationName | str | None:
    if value is None or value is False:
        return None
    if value is True:
        return DERIVED_FROM
    if isinstance(value, (RelationName, str)):
        return value
    raise TypeError("Step.provenance must be a RelationName/str, bool or None")


def _scope_value(scope: Scope | str | None, trigger: Artifact[Any] | None) -> Any:
    """The correlation key carried by `trigger` (owner-typed artifacts use id)."""
    if scope is None or trigger is None:
        return None
    if isinstance(scope, str):
        return getattr(trigger.data, scope, None)
    if scope.owner is not None and isinstance(trigger.data, scope.owner):
        return trigger.id
    if scope.key is not None:
        return scope.key(trigger.data)
    return _scope_field_value(trigger.data, scope)


def _scope_field_value(data: BaseModel, scope: Scope) -> Any:
    value = getattr(data, scope.field, None)
    if value is not None:
        return value
    for alias in scope.aliases:
        value = getattr(data, alias, None)
        if value is not None:
            warnings.warn(
                f"Scope field {scope.field!r} is missing on "
                f"{type(data).__name__}; using alias {alias!r}",
                UserWarning,
                stacklevel=3,
            )
            return value
    return None


def _scope_matches(
    scope: Scope | str | None, value: Any, artifact: Artifact[Any]
) -> bool:
    """Whether `artifact` belongs to the scope `value`."""
    if scope is None or value is None:
        return True
    if isinstance(scope, Scope) and scope.owner is not None:
        if isinstance(artifact.data, scope.owner):
            return bool(artifact.id == value)
        return bool(_scope_field_value(artifact.data, scope) == value)
    if isinstance(scope, str):
        return bool(getattr(artifact.data, scope, None) == value)
    return bool(_scope_field_value(artifact.data, scope) == value)


@dataclass(frozen=True)
class Emit(Generic[_T]):
    """A return-style instruction: create `data` with an explicit id and links.

    `@step` functions can return a model, but then the runtime picks the id.
    Return `Emit(Model(...), id="answer:42")` when the id must be stable, and
    optionally attach provenance in the same expression:

        return Emit(Answer(text=...), id=f"answer:{q.id}",
                    links=(("supported_by", evidence),))

    With an id that already exists, `Emit` refreshes the artifact (a new
    version) — the return-style equivalent of `Effects.upsert`. Use `Ensure`
    when an existing artifact should be left untouched instead.
    """

    data: _T
    id: str | None = None
    links: tuple[tuple[str, Any], ...] = ()


@dataclass(frozen=True)
class Ensure(Generic[_T]):
    """A return-style idempotent create: create only if the id is absent.

    `Ensure(Model(...), id="answer:42")` mirrors `Effects.create_once`;
    `Ensure(Model(...), source=question)` mirrors `Effects.create_once_from`
    (the id is `f"{prefix or type(data).__name__.lower()}:{source.id}"`).
    Links are applied only when the artifact is actually created; if it already
    exists, the instruction is a no-op (no new version, no links).
    """

    data: _T
    id: str | None = None
    source: Any = None
    prefix: str | None = None
    links: tuple[tuple[str, Any], ...] = ()

    def __post_init__(self) -> None:
        if (self.id is None) == (self.source is None):
            raise ValueError("Ensure needs exactly one of id= or source=")


class Edit(Generic[_T]):
    """A return-style update: change fields of an existing artifact.

    `Edit(ticket, status="closed")` compiles to `effects.update(...)`, so a
    chain of `effects.update` calls is not needed for the common case.
    """

    __slots__ = ("artifact", "fields", "expected_version")

    def __init__(
        self,
        artifact: Artifact[_T] | str,
        *,
        expected_version: int | None = None,
        **fields: Any,
    ):
        self.artifact = artifact
        self.expected_version = expected_version
        self.fields = fields


class Drop(Generic[_T]):
    """A return-style delete: remove an artifact."""

    __slots__ = ("artifact",)

    def __init__(self, artifact: Artifact[_T] | str):
        self.artifact = artifact


class Relate(Generic[_S, _T]):
    """A return-style link: `source —relation→ target`."""

    __slots__ = ("source", "relation", "target")

    def __init__(
        self, source: Artifact[_S] | str, relation: str, target: Artifact[_T] | str
    ):
        self.source = source
        self.relation = relation
        self.target = target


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
    metadata is attached with `Annotated[T, Select...]`; an agent's `consumes`
    decides when the group wakes. `call.trigger` is the artifact behind the
    current event — guaranteed live for CREATED/UPDATED/STALE events; for a
    DELETED event it is `None` (use `call.event`).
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
    #: `policy: Annotated[Doc, Select.by_field(...)]`.
    selects: tuple[Any, ...] | None = None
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
    #: it passes; the agent then fails (and `Agent.retry`, if set, may retry
    #: the whole agent). `Agent.timeout` remains the outer bound.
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
    #: `Runtime(steps=...)`. `Agent` remains for shared retry across steps.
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

    @staticmethod
    def _normalize_types(
        value: ArtifactType | Sequence[ArtifactType] | None,
        *,
        label: str = "types",
    ) -> tuple[ArtifactType, ...] | None:
        if value is None:
            return None
        if isinstance(value, type):
            return (value,)
        try:
            items = tuple(value)
        except TypeError as exc:
            raise TypeError(
                f"{label} must be an artifact type or a sequence of them, got {value!r}"
            ) from exc
        for item in items:
            if not isinstance(item, type):
                raise TypeError(
                    f"{label} must contain artifact types (model classes), "
                    f"got {item!r}. A step may return None without changing "
                    f"{label}; use the model type itself."
                )
        return items

    @staticmethod
    def _normalize_consumes(
        value: Consume | ArtifactType | Sequence[Consume | ArtifactType] | None,
    ) -> tuple[Consume, ...] | None:
        if value is None:
            return None
        if (
            isinstance(value, (Consume, _TypedSelect, type))
            or get_origin(value) is Annotated
        ):
            items: Sequence[Any] = (value,)
        else:
            items = value
        return tuple(_as_consume(item) for item in items)

    @staticmethod
    def _normalize_selects(value: Any) -> tuple[Consume, ...] | None:
        """Normalize `Select`/type/`Annotated`/`Consume` into runtime specs."""
        if value is None:
            return None
        if (
            isinstance(value, (Select, Consume, _TypedSelect, type))
            or get_origin(value) is Annotated
        ):
            items: Sequence[Any] = (value,)
        else:
            items = value
        specs: list[Consume] = []
        for item in items:
            to_consume = getattr(item, "to_consume", None)
            if to_consume is not None:
                specs.append(to_consume())
            else:
                specs.append(_as_consume(item))
        return tuple(specs)

    @staticmethod
    def _normalize_on(value: Any) -> tuple[Consume, ...] | None:
        """Normalize `on=`; a standalone `Select` must name its type."""
        if value is None:
            return None
        if (
            isinstance(value, (Select, Consume, _TypedSelect, type))
            or get_origin(value) is Annotated
        ):
            items: Sequence[Any] = (value,)
        else:
            items = value
        specs: list[Consume] = []
        for item in items:
            if isinstance(item, Select):
                if item.artifact_type is None:
                    raise TypeError(
                        "on= needs an explicit artifact type: "
                        "use Select[Doc].by_field(...) or Consume(Doc, ...)"
                    )
                specs.append(item.to_consume())
            else:
                specs.append(_as_consume(item))
        return tuple(specs) or None

    @staticmethod
    def _derive_consumes(target: Callable[..., Any]) -> tuple[Consume, ...] | None:
        """Derive consumes from a typed run()/function signature."""
        try:
            hints = get_type_hints(target, include_extras=True)
            signature = inspect.signature(target)
        except Exception:  # noqa: BLE001 — unresolved annotations -> no derivation
            return None
        skip = {
            "self",
            "call",
            "step_call",
            "context",
            "effects",
            "inputs",
        }
        specs: list[Consume] = []
        for name, param in signature.parameters.items():
            if name in skip:
                continue
            annotation = hints.get(name, param.annotation)
            if from_key_of(annotation) is not None:
                continue
            select = None
            when = None
            latest_meta = is_latest_metadata(annotation)
            if get_origin(annotation) is Annotated:
                args = get_args(annotation)
                annotation = args[0]
                select = next(
                    (meta for meta in args[1:] if isinstance(meta, Select)), None
                )
                when = next((meta for meta in args[1:] if isinstance(meta, When)), None)
            if latest_meta:
                continue
            if select is not None and select.deleted_type is not None:
                specs.append(select.to_consume())
                continue
            if annotation is Event:
                continue
            types_, is_collection, is_optional = _annotation_types(annotation)
            is_union = get_origin(annotation) in (types.UnionType, Union)
            required = (
                not is_collection
                and not is_optional
                and not is_union
                and len(types_) == 1
            )
            for artifact_type in types_:
                if select is not None:
                    consume = select.to_consume(artifact_type)
                    if is_collection and not getattr(consume, "collection", False):
                        consume = copy.copy(consume)
                        consume.collection = True
                    specs.append(consume)
                else:
                    specs.append(
                        Consume(
                            artifact_type,
                            condition=when,
                            required=required,
                            collection=is_collection,
                        )
                    )
        return tuple(specs) or None

    def _class_input_attr(self, name: str) -> Any:
        for cls in type(self).__mro__:
            if cls is Step:
                break
            if name in cls.__dict__:
                return cls.__dict__[name]
        return None

    @staticmethod
    def _merge_read_only_consumes(
        existing: tuple[Consume, ...], target: Callable[..., Any]
    ) -> tuple[Consume, ...]:
        """Add typed artifact params missing from an explicit input list."""
        derived = Step._derive_consumes(target)
        if not derived:
            return existing
        covered = tuple(
            consume.artifact_type
            for consume in existing
            if consume.artifact_type is not None
        )
        seen = set(covered)
        extras: list[Consume] = []
        for spec in derived:
            artifact_type = spec.artifact_type
            if artifact_type is None or artifact_type in seen:
                continue
            if any(
                isinstance(covered_type, type)
                and issubclass(artifact_type, covered_type)
                for covered_type in covered
            ):
                continue
            seen.add(artifact_type)
            extras.append(
                Consume(
                    artifact_type,
                    condition=spec.condition,
                    event_types=spec.event_types,
                    wakes=False,
                )
            )
        if not extras:
            return existing
        return (*existing, *extras)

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

        supplied = [value for value in (select, _inputs) if value is not None]
        if len(supplied) > 1:
            raise TypeError(
                "Step takes one input contract: select= or the internal _inputs=, "
                "not both"
            )
        raw_inputs = select if select is not None else _inputs
        explicit = self._normalize_selects(raw_inputs)
        if explicit is None:
            explicit = self._normalize_selects(self._class_input_attr("selects"))
        if explicit is None:
            explicit = self._normalize_selects(self._class_input_attr("select"))
        resolved_consumes: tuple[Consume, ...] | None
        self._explicit_inputs = explicit is not None
        if explicit is not None:
            # Explicit `selects`/`reads` are wake/selection contracts; the
            # resolved input list may legitimately be empty, so they do not
            # require an artifact merely to let the step run.
            explicit = tuple(_not_required(consume) for consume in explicit)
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

    def input_specs(self) -> tuple[Any, ...]:
        """Stable descriptions of the step's inputs (contracts/UIs)."""
        return tuple(select.describe() for select in self.inputs)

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
        return clone

    def join_spec(self, artifact_type: type | None = None) -> CorrelatedConsume | None:
        """The correlated AND contract in `on` (optionally for one part type)."""
        for consume in self.gate_specs() or ():
            if not isinstance(consume, CorrelatedConsume):
                continue
            if artifact_type is None or artifact_type in consume.require:
                return consume
        return None

    def read_specs(self) -> tuple[Consume, ...] | None:
        """Deprecated alias for `Step.wake_specs()`."""
        warnings.warn(
            "Step.read_specs() is deprecated; use Step.wake_specs()",
            DeprecationWarning,
            stacklevel=2,
        )
        return self.wake_specs()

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
        from ..request import current_request

        return current_request()

    @property
    def progress(self) -> Progress:
        """The `Progress` collaborator for the current run.

        A thin view over `Context.announce`; use it from a class step (or a
        custom `ToolUse` subclass) without adding a `progress` parameter:
        `self.progress("Planning…")`.
        """
        from ..interaction import Progress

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


def _read_only_consume(consume: Consume) -> Consume:
    clone = copy.copy(consume)
    clone.wakes = False
    return clone


def _not_required(consume: Consume) -> Consume:
    clone = copy.copy(consume)
    clone.required = False
    return clone


def _as_consume(item: Any) -> Consume:
    """Normalize type/Select/Consume/Annotated[T, Select] into Consume."""
    if isinstance(item, Select) or hasattr(item, "to_consume"):
        return cast(Consume, item.to_consume())
    origin = get_origin(item)
    if origin is Annotated:
        args = get_args(item)
        base = args[0]
        select = next((meta for meta in args[1:] if isinstance(meta, Select)), None)
        when = next((meta for meta in args[1:] if isinstance(meta, When)), None)
        if select is not None:
            types_, _, _ = _annotation_types(base)
            return select.to_consume(types_[0] if types_ else base)
        return Consume(base, condition=when)
    if isinstance(item, Consume):
        return item
    return Consume(item)


def _return_types(annotation: Any) -> tuple[type[BaseModel], ...] | None:
    """Artifact types created by a return annotation, or None if unclear.

    `()` means "this instruction creates nothing" (`Edit`/`Drop`/`Relate`);
    None means "cannot infer statically" (`Patch`, `None`, bare `Emit`/`Ensure`).
    """
    if annotation is inspect.Parameter.empty or annotation is Any:
        return None
    if annotation is type(None):
        return None
    origin = get_origin(annotation)
    if origin is Annotated:
        return _return_types(get_args(annotation)[0])
    if origin in (types.UnionType, Union):
        found: list[type[BaseModel]] = []
        for part in get_args(annotation):
            if part is type(None):
                continue
            nested = _return_types(part)
            if nested is None:
                return None
            found.extend(nested)
        return tuple(dict.fromkeys(found))
    if origin in (tuple, list, set, frozenset):
        found = []
        for part in get_args(annotation):
            if part is Ellipsis:
                continue
            nested = _return_types(part)
            if nested is None:
                return None
            found.extend(nested)
        return tuple(dict.fromkeys(found))
    if origin in (Emit, Ensure):
        args = get_args(annotation)
        return _return_types(args[0]) if args else None
    if origin is Handle:
        args = get_args(annotation)
        return _return_types(args[0]) if args else None
    if origin in (Edit, Drop, Relate):
        return ()
    if annotation is Ask:
        return (PendingQuestion,)
    if annotation is Act:
        return (PendingAction,)
    if annotation is Resume:
        return ()
    if isinstance(annotation, type):
        if issubclass(annotation, (Edit, Drop, Relate)):
            return ()
        if annotation in (Emit, Ensure, Handle, Patch):
            return None
        if issubclass(annotation, BaseModel):
            return (annotation,)
    return None


def infer_produces(target: Callable[..., Any]) -> tuple[type[BaseModel], ...] | None:
    """Infer the create contract from a step function/method return annotation."""
    try:
        hints = get_type_hints(target, include_extras=True)
        signature = inspect.signature(target)
    except Exception:  # noqa: BLE001 — unresolved annotations need explicit produces
        return None
    return _return_types(hints.get("return", signature.return_annotation))


def _annotation_has_change_instruction(annotation: Any) -> bool:
    origin = get_origin(annotation)
    if origin is Annotated:
        return _annotation_has_change_instruction(get_args(annotation)[0])
    if origin in (types.UnionType, Union):
        return any(
            _annotation_has_change_instruction(part) for part in get_args(annotation)
        )
    if origin in (list, tuple, set, frozenset):
        return any(
            _annotation_has_change_instruction(part) for part in get_args(annotation)
        )
    if origin in (Emit, Ensure, Edit, Drop, Relate, Handle):
        return True
    if annotation in (Ask, Act, Resume):
        return True
    return isinstance(annotation, type) and issubclass(
        annotation, (Emit, Ensure, Edit, Drop, Relate, Handle)
    )


def return_uses_change_instruction(target: Callable[..., Any]) -> bool:
    """Whether the return annotation names a return-style change instruction."""
    try:
        hints = get_type_hints(target, include_extras=True)
        signature = inspect.signature(target)
    except Exception:  # noqa: BLE001 — unresolved annotations: keep the default
        return False
    return _annotation_has_change_instruction(
        hints.get("return", signature.return_annotation)
    )


def _annotation_types(annotation: Any) -> tuple[list[type], bool, bool]:
    """(artifact types, is_list, optional) for a run() parameter annotation."""
    optional = False
    if annotation is inspect.Parameter.empty:
        return [], False, False
    if from_key_of(annotation) is not None:
        return [], False, False
    origin = get_origin(annotation)
    if origin is Annotated:
        return _annotation_types(get_args(annotation)[0])
    if origin is list:
        args = get_args(annotation)
        inner = args[0] if args else Any
        types_, _, _ = _annotation_types(inner)
        return types_, True, False
    if origin in (types.UnionType, Union):
        union_args = [a for a in get_args(annotation) if a is not type(None)]
        optional = len(union_args) != len(get_args(annotation))
        found: list[type] = []
        for arg in union_args:
            sub, _, _ = _annotation_types(arg)
            found.extend(sub)
        return found, False, optional or not union_args
    if origin is Artifact:
        args = get_args(annotation)
        return _annotation_types(args[0] if args else Any)
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return [annotation], False, False
    return [], False, optional
