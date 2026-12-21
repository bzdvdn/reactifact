"""Tools: the \"function + schema\" contract for LLM agents (§46–47, §68).

`@tool` turns an async function into a `FunctionTool` (name, description and JSON
argument schema are derived from the signature). Tool usage — see `reactifact.recipes.create_tool_agent`:
the \"which tool and with which arguments\" decision loop is driven by the LLM, the
framework executes.

Tools are capabilities; they are not part of consume/produce: those bind artifacts.
"""

from __future__ import annotations

import functools
from abc import ABC, abstractmethod
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any, ClassVar, overload

from pydantic import BaseModel, ValidationError

from ..di import from_key_of, optional_base
from ..policy import RetryPolicy
from .contracts import ToolError, ToolOutput
from .runlog import _bound_resources, _execute_instrumented
from .schema import _annotation_kind, _args_model
from .validation import validate_json_schema

if TYPE_CHECKING:
    from ..context import Context
    from ..resources import RuntimeResources


class Tool(ABC):
    """Contract for an external operation: \"Do this operation\" (§46).

    For an LLM agent (`create_tool_agent`) a tool must provide a JSON schema of its
    arguments (`schema`), from which the model picks the operation and arguments.
    `@tool` builds it from the signature automatically.
    """

    name: str
    description: str = ""
    #: Human-readable name for catalogs/UI (falls back to `name` when empty).
    title: str = ""
    #: Logical group for filtering/searching (`""` when ungrouped).
    group: str = ""
    #: Search tags (for `ToolCatalog` filtering, not sent to the model).
    tags: tuple[str, ...] = ()
    #: Extra search keywords/synonyms (helpful for non-English catalogs).
    keywords: tuple[str, ...] = ()
    #: Short search hint shown by catalogs ("use when ...").
    when_to_use: str = ""
    #: Declarative change flags for domain approval layers (`destructive` stays
    #: the tool-use loop's safety gate).
    mutating: bool = False
    requires_approval: bool = False
    #: Optional schema version for catalog/UI consumers.
    schema_version: str = ""
    destructive: bool = False
    schema: dict[str, Any] = {}
    #: Retry a failed attempt (`RetryPolicy`); `None` = fail once.
    retry: RetryPolicy | None = None
    #: Per-attempt deadline in seconds; `None` = no deadline.
    timeout: float | None = None
    #: Optional progress template (`"Looking at {service}"`); the tool loop
    #: formats it with the call arguments after redaction.
    progress: str | None = None
    #: Per-tool cap for the model-facing observation (`None` falls back to the
    #: loop's `max_observation_chars`).
    max_observation_chars: int | None = None
    #: Exclude from LLM tool lists when False (e.g. internal executors).
    llm_visible: bool = True
    #: Alias for `llm_visible=False`; useful for executor-only tools.
    internal: bool = False
    #: Whether this tool may run concurrently with sibling calls in a loop.
    parallel_safe: bool = True
    #: Calls with the same non-None key are serialized in `run_tool_loop`.
    #: May be a callable taking the tool args or a static string key.
    concurrency_key: Callable[[dict[str, Any]], Any] | str | None = None
    _reactifact_instrumented: ClassVar[bool] = False

    @property
    def visible_to_llm(self) -> bool:
        """Whether this tool may be offered to a model."""
        return bool(self.llm_visible) and not bool(self.internal)

    def compact_for_model(self, data: Any) -> str | None:
        """Optional compact representation of `ToolOutput.data` for the LLM.

        Return a string to override both `ToolOutput.text` and JSON `data` in
        model transcripts; return `None` to use the default. The full result
        is still kept in `ToolObservation`/trace.
        """
        return None

    def validate_args(self, args: dict[str, Any]) -> list[str]:
        """Validate raw `args` against `schema`; return error strings.

        `FunctionTool` validates through Pydantic instead and skips this hook.
        The default uses the dependency-free JSON Schema subset in
        `reactifact.tools.validation`; subclasses may override it.
        """
        return validate_json_schema(getattr(self, "schema", None) or {}, args)

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        if cls.__dict__.get("_reactifact_instrumented", False):
            return
        raw = cls.__dict__.get("execute")
        if (
            raw is None
            or getattr(raw, "_reactifact_instrumented", False)
            or getattr(raw, "__isabstractmethod__", False)
        ):
            return

        @functools.wraps(raw)
        async def execute(self: Tool, args: dict[str, Any]) -> ToolOutput:
            return await _execute_instrumented(
                self, lambda call_args: raw(self, call_args), args
            )

        execute._reactifact_instrumented = True  # type: ignore[attr-defined]
        cls.execute = execute  # type: ignore[method-assign]
        cls._raw_execute = raw  # type: ignore[method-assign]
        cls._reactifact_instrumented = True

    async def _raw_execute(self, args: dict[str, Any]) -> ToolOutput:
        """The uninstrumented implementation; set by `__init_subclass__`."""
        raise NotImplementedError

    @abstractmethod
    async def execute(self, args: dict[str, Any]) -> ToolOutput:
        """Execute the operation; failure is an exception or `ToolOutput(error=...)`."""
        ...


def _active_resources() -> RuntimeResources | None:
    resources = _bound_resources.get()
    if resources is not None:
        return resources
    from ..runtime.context import current_step_context

    context: Context | None = current_step_context()
    return context.resources if context is not None else None


class FunctionTool(Tool):
    """Tool from a plain async function: schema is derived from the signature.

    Parameters annotated with a pydantic model/scalar are arguments (the model
    sees them); a plain class annotation is an injected collaborator, resolved
    from `RuntimeResources` like a step parameter:

    Arguments are validated by the derived Pydantic model; a validation error
    is returned as a structured `ToolError(code="BAD_ARGS")` failure.

    ```python
    @tool
    async def get_pod(name: str, k8s: K8sClient) -> Pod:
        return await k8s.get(name)
    ```
    """

    _args_validated_by_pydantic: ClassVar[bool] = True

    def __init__(
        self,
        fn: Callable[..., Any],
        *,
        name: str | None = None,
        destructive: bool = False,
        description: str | None = None,
        title: str = "",
        group: str = "",
        tags: Sequence[str] = (),
        keywords: Sequence[str] = (),
        when_to_use: str = "",
        mutating: bool = False,
        requires_approval: bool = False,
        schema_version: str = "",
        retry: RetryPolicy | None = None,
        timeout: float | None = None,
        progress: str | None = None,
        max_observation_chars: int | None = None,
        llm_visible: bool = True,
        internal: bool = False,
        parallel_safe: bool = True,
        concurrency_key: Callable[[dict[str, Any]], Any] | str | None = None,
        compact_for_model: Callable[[Any], str | None] | None = None,
    ):
        self._fn = fn
        self._injected: dict[str, Any] = {}
        self.args_model = _args_model(fn, self._injected)
        self.name = name or fn.__name__
        self.destructive = destructive
        self.description = description or (fn.__doc__ or "").strip() or fn.__name__
        self.title = title
        self.group = group
        self.tags = tuple(tags)
        self.keywords = tuple(keywords)
        self.when_to_use = when_to_use
        self.mutating = mutating
        self.requires_approval = requires_approval
        self.schema_version = schema_version
        self.schema = self.args_model.model_json_schema()
        self.retry = retry
        self.timeout = timeout
        self.progress = progress
        self.max_observation_chars = max_observation_chars
        self.llm_visible = llm_visible
        self.internal = internal
        self.parallel_safe = parallel_safe
        self.concurrency_key = concurrency_key
        self._compact_for_model = compact_for_model

    def compact_for_model(self, data: Any) -> str | None:
        if self._compact_for_model is None:
            return None
        return self._compact_for_model(data)

    def validate_args(self, args: dict[str, Any]) -> list[str]:
        """Validate through the derived Pydantic model (no execution)."""
        try:
            self.args_model(**args)
        except ValidationError as exc:
            return [str(exc)]
        return []

    def _service(self, tool_name: str, param: str, annotation: Any) -> Any:
        key = from_key_of(annotation)
        # Accept both `Injected[T] | None` and `Injected[T | None]`: unwrap the
        # optional union on either side of the marker.
        base, is_optional = optional_base(annotation)
        base = _annotation_kind(base)
        base, inner_optional = optional_base(base)
        is_optional = is_optional or inner_optional
        resources = _active_resources()
        if resources is None:
            if is_optional:
                return None
            raise RuntimeError(
                f"@tool {tool_name!r} injects {base.__name__!r} for "
                f"parameter {param!r}, but the tool is not running inside a "
                "step; call it from a step or pass resources= to execute_tool()."
            )
        if key is not None:
            try:
                return resources.require(key)
            except LookupError:
                if is_optional:
                    return None
                raise RuntimeError(
                    f"@tool {tool_name!r} needs keyed resource {key!r} for "
                    f"parameter {param!r}; register it on RuntimeResources."
                ) from None
        service = resources.resolve(base)
        if service is None:
            if is_optional:
                return None
            raise RuntimeError(
                f"@tool {tool_name!r} needs {base.__name__!r} for parameter "
                f"{param!r}; register it on RuntimeResources (or set it on the "
                "Pipeline's resources)."
            )
        return service

    async def execute(self, args: dict[str, Any]) -> ToolOutput:
        try:
            validated = self.args_model(**args)
        except ValidationError as exc:
            return ToolOutput.failed(
                ToolError(
                    code="BAD_ARGS",
                    message=f"Invalid arguments for tool '{self.name}': {exc}",
                    retryable=False,
                )
            )
        # Read validated attributes instead of `model_dump()` so a pydantic
        # model argument arrives as a model, not a dict.
        kwargs = {
            name: getattr(validated, name) for name in type(validated).model_fields
        }
        for param, annotation in self._injected.items():
            kwargs[param] = self._service(self.name, param, annotation)
        result = await self._fn(**kwargs)
        if isinstance(result, ToolOutput):
            return result
        if isinstance(result, BaseModel):
            return ToolOutput(data=result.model_dump(mode="json"))
        if (
            isinstance(result, (list, tuple))
            and result
            and all(isinstance(item, BaseModel) for item in result)
        ):
            return ToolOutput(
                data={"items": [item.model_dump(mode="json") for item in result]}
            )
        if isinstance(result, str):
            return ToolOutput(text=result)
        if isinstance(result, dict):
            return ToolOutput(data=result)
        return ToolOutput(text=str(result))


@overload
def tool(
    fn: Callable[..., Any],
    *,
    name: str | None = None,
    destructive: bool = False,
    description: str | None = None,
    title: str = "",
    group: str = "",
    tags: Sequence[str] = (),
    keywords: Sequence[str] = (),
    when_to_use: str = "",
    mutating: bool = False,
    requires_approval: bool = False,
    schema_version: str = "",
    retry: RetryPolicy | None = None,
    timeout: float | None = None,
    progress: str | None = None,
    max_observation_chars: int | None = None,
    llm_visible: bool = True,
    internal: bool = False,
    parallel_safe: bool = True,
    concurrency_key: Callable[[dict[str, Any]], Any] | str | None = None,
    compact_for_model: Callable[[Any], str | None] | None = None,
) -> FunctionTool: ...


@overload
def tool(
    fn: None = None,
    *,
    name: str | None = None,
    destructive: bool = False,
    description: str | None = None,
    title: str = "",
    group: str = "",
    tags: Sequence[str] = (),
    keywords: Sequence[str] = (),
    when_to_use: str = "",
    mutating: bool = False,
    requires_approval: bool = False,
    schema_version: str = "",
    retry: RetryPolicy | None = None,
    timeout: float | None = None,
    progress: str | None = None,
    max_observation_chars: int | None = None,
    llm_visible: bool = True,
    internal: bool = False,
    parallel_safe: bool = True,
    concurrency_key: Callable[[dict[str, Any]], Any] | str | None = None,
    compact_for_model: Callable[[Any], str | None] | None = None,
) -> Callable[[Callable[..., Any]], FunctionTool]: ...


def tool(
    fn: Callable[..., Any] | None = None,
    *,
    name: str | None = None,
    destructive: bool = False,
    description: str | None = None,
    title: str = "",
    group: str = "",
    tags: Sequence[str] = (),
    keywords: Sequence[str] = (),
    when_to_use: str = "",
    mutating: bool = False,
    requires_approval: bool = False,
    schema_version: str = "",
    retry: RetryPolicy | None = None,
    timeout: float | None = None,
    progress: str | None = None,
    max_observation_chars: int | None = None,
    llm_visible: bool = True,
    internal: bool = False,
    parallel_safe: bool = True,
    concurrency_key: Callable[[dict[str, Any]], Any] | str | None = None,
    compact_for_model: Callable[[Any], str | None] | None = None,
) -> Any:
    """Decorator: turns an async function into a `FunctionTool` (schema from the signature).

    `retry=` retries a failed call (`RetryPolicy`), `timeout=` bounds one attempt.
    `max_observation_chars=`, `compact_for_model=` shape the model-facing result;
    `llm_visible=False`/`internal=True` hide a tool from LLM tool lists;
    `parallel_safe=`/`concurrency_key=` control `run_tool_loop` scheduling.
    `title=`/`group=`/`tags=`/`keywords=`/`when_to_use=`/`mutating=`/
    `requires_approval=`/`schema_version=` are catalog/search metadata.
    """

    def wrap(f: Callable[..., Any]) -> FunctionTool:
        return FunctionTool(
            f,
            name=name,
            destructive=destructive,
            description=description,
            title=title,
            group=group,
            tags=tags,
            keywords=keywords,
            when_to_use=when_to_use,
            mutating=mutating,
            requires_approval=requires_approval,
            schema_version=schema_version,
            retry=retry,
            timeout=timeout,
            progress=progress,
            max_observation_chars=max_observation_chars,
            llm_visible=llm_visible,
            internal=internal,
            parallel_safe=parallel_safe,
            concurrency_key=concurrency_key,
            compact_for_model=compact_for_model,
        )

    return wrap(fn) if fn is not None else wrap


def tool_progress(
    tool: Tool,
    args: dict[str, Any],
    redactor: Any | None = None,
) -> str | None:
    """Formats `tool.progress` with the call arguments, then redacts it."""
    template = getattr(tool, "progress", None)
    if not template:
        return None
    try:
        text = template.format(**args)
    except (KeyError, IndexError, ValueError):
        return None
    if redactor is not None:
        text = redactor.redact(text)
    return str(text)


__all__ = ["FunctionTool", "Tool", "tool", "tool_progress"]
