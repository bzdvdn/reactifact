"""The @step function decorator."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import (
    Any,
    cast,
    get_type_hints,
    overload,
)

from ..artifacts import ArtifactType
from ..consume import Consume
from ..policy import RetryPolicy
from ..provenance import DERIVED_FROM, RelationName
from .annotations import Scope
from .core import (
    Emit,
    Ensure,
    Step,
    _read_only_consume,
    infer_produces,
    return_uses_change_instruction,
)
from .guard import Guard
from .invocation import StepInvocation
from .resolve import invoke_step
from .select import Select


@overload
def step(__func: Callable[..., Any], /) -> Step[Any]: ...


@overload
def step(
    artifact_type: ArtifactType | None = None,
    *,
    produces: ArtifactType | Sequence[ArtifactType] | None = None,
    deletes: ArtifactType | Sequence[ArtifactType] | None = None,
    on: Select | Consume | ArtifactType | Sequence[Any] | None = None,
    reads: Select
    | Consume
    | ArtifactType
    | Sequence[Select | Consume | ArtifactType]
    | None = None,
    needs: Select
    | Consume
    | ArtifactType
    | Sequence[Select | Consume | ArtifactType]
    | None = None,
    guard: Guard | Sequence[Guard] | Callable[..., Any] | None = None,
    timeout: float | None = None,
    provenance: RelationName | str | bool | None = None,
    scope: Scope | str | None = None,
    priority: int | None = None,
    concurrency_limit: int | None = None,
    name: str | None = None,
    retry: RetryPolicy | None = None,
    once: bool | None = None,
) -> Callable[[Callable[..., Any]], Step[Any]]: ...


def step(
    artifact_type: ArtifactType | Callable[..., Any] | None = None,
    *,
    produces: ArtifactType | Sequence[ArtifactType] | None = None,
    deletes: ArtifactType | Sequence[ArtifactType] | None = None,
    on: Select | Consume | ArtifactType | Sequence[Any] | None = None,
    reads: Select
    | Consume
    | ArtifactType
    | Sequence[Select | Consume | ArtifactType]
    | None = None,
    needs: Select
    | Consume
    | ArtifactType
    | Sequence[Select | Consume | ArtifactType]
    | None = None,
    guard: Guard | Sequence[Guard] | Callable[..., Any] | None = None,
    timeout: float | None = None,
    provenance: RelationName | str | bool | None = None,
    scope: Scope | str | None = None,
    priority: int | None = None,
    concurrency_limit: int | None = None,
    name: str | None = None,
    retry: RetryPolicy | None = None,
    once: bool | None = None,
) -> Step[Any] | Callable[[Callable[..., Any]], Step[Any]]:
    """Decorator to create a Step from a function.

    The canonical spellings:

        @step(produces=Answer)
        def answer(question: Question) -> Answer: ...

        @step(produces=(Answer,))
        async def answer(inv: StepInvocation) -> None: ...

    `artifact_type` is the 0.1.x spelling kept for compatibility (the same as a
    one-element `produces`).
    — put extra creates in `produces`; inputs come from the typed signature,
    with `Annotated[T, Select...]` for non-default selection.

    The function may take a typed signature (the canonical form) or one
    low-level `inv: StepInvocation` (any annotated name) — parameter annotations are artifact types (`T`, `list[T]`,
    `Optional[T]`, `Artifact[T]`, `Latest[T]`), plus `Context`, `Effects`,
    `Event`, `inputs`, `trigger`. A single `call` keeps
    `.context`/`.inputs`/`.event`/`.trigger`/`.effects`:

    - ``def f(call): return Model(...)`` — return style: return a model / a
      list of models / a ``Patch`` / ``None``; the runtime writes them into
      the effect slot (create/append) as usual;
    - ``def f(call): call.effects.create(...)`` — effects style: write
      ``call.effects.create/update/delete/link/upsert/...`` and return ``None`` — the
      function behaves exactly like a class step with ``call.effects``.
    """

    if (
        artifact_type is not None
        and not isinstance(artifact_type, type)
        and callable(artifact_type)
    ):
        # Bare `@step`: infer `produces` from the return annotation.
        return step()(artifact_type)

    inferred = produces is None and artifact_type is None
    resolved_produces = (
        produces if produces is not None else cast(ArtifactType | None, artifact_type)
    )

    def decorator(func: Callable[..., Any]) -> Step[Any]:
        inferred_produces = infer_produces(func) if inferred else None
        final_produces = (
            resolved_produces if resolved_produces is not None else inferred_produces
        )
        chosen_provenance = provenance
        if (
            chosen_provenance is None
            and inferred_produces is not None
            and not return_uses_change_instruction(func)
        ):
            chosen_provenance = DERIVED_FROM
        if final_produces is None:
            hint = ""
            try:
                return_hint = get_type_hints(func, include_extras=True).get("return")
            except Exception:  # noqa: BLE001 — best-effort message only
                return_hint = None
            if return_hint in (Emit, Ensure):
                hint = (
                    f" Bare `{return_hint.__name__}` cannot infer `produces`; "
                    f"annotate as `{return_hint.__name__}[Model]` or pass "
                    "produces=..."
                )
            raise TypeError(
                f"@step({func.__name__!r}) needs produces=... or a return "
                "annotation naming a pydantic model / tuple / list / "
                "Emit[T] / Ensure[T] (Edit/Drop/Relate infer no creates)" + hint
            )

        class _FunctionStep(Step[Any]):
            _func: Callable[..., Any]

            async def run(self, call: StepInvocation) -> Any:
                return await invoke_step(self, call)

        instance = _FunctionStep(
            produces=final_produces,
            deletes=deletes,
            on=on,
            _inputs=reads if reads is not None else needs,
            guard=guard,
            timeout=timeout,
            provenance=chosen_provenance,
            scope=scope,
            priority=priority,
            concurrency_limit=concurrency_limit,
            name=name,
            retry=retry,
            once=once if once is not None else bool(inferred_produces),
        )
        # Keep the function for `Step.name` (a readable trace/log label).
        instance._func = func
        existing = instance.wake_specs()
        resolved_consumes: tuple[Any, ...] | None
        if existing is not None:
            resolved_consumes = Step._merge_read_only_consumes(existing, func)
        else:
            resolved_consumes = Step._derive_consumes(func)
        if instance.on and resolved_consumes:
            resolved_consumes = tuple(
                _read_only_consume(consume) for consume in resolved_consumes
            )
        instance.selects = (
            tuple(Select.from_consume(consume) for consume in resolved_consumes)
            if resolved_consumes is not None
            else None
        )
        return instance

    return decorator
