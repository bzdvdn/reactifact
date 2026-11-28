"""The `@agent` decorator: a one-function agent, without a Step class."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, overload

from ..context import Context
from ..events import Event
from ..policy import RetryPolicy
from .agent import Agent
from .step.decorator import step


@overload
def agent(func: Callable[..., Any], /) -> Agent: ...


@overload
def agent(
    func: None = None,
    *,
    name: str | None = None,
    reads: Any | None = None,
    produces: Any | None = None,
    retry: RetryPolicy | None = None,
    timeout: float | None = None,
    fallback: Any | None = None,
    priority: int | None = None,
    concurrency_limit: int | None = None,
    capabilities: tuple[str, ...] | None = None,
    wakes: bool | Callable[[Event, Context | None], bool] = True,
    scope: Any | None = None,
    provenance: Any | None = None,
) -> Callable[[Callable[..., Any]], Agent]: ...


def agent(
    func: Callable[..., Any] | None = None,
    *,
    name: str | None = None,
    reads: Any | None = None,
    produces: Any | None = None,
    retry: RetryPolicy | None = None,
    timeout: float | None = None,
    fallback: Any | None = None,
    priority: int | None = None,
    concurrency_limit: int | None = None,
    capabilities: tuple[str, ...] | None = None,
    wakes: bool | Callable[[Event, Context | None], bool] = True,
    scope: Any | None = None,
    provenance: Any | None = None,
) -> Agent | Callable[[Callable[..., Any]], Agent]:
    """Turn one function into an `Agent` with a single step.

    ```python
    @agent
    async def classify(question: Question) -> Route:
        return Route(kind="billing" if ... else "general")

    pipeline = Pipeline(agents=[classify], seed_type=Question)
    ```

    The function's typed parameters are its reads; the return annotation is its
    `produces` (or pass `produces=`). Pass `reads=` when the wake artifact
    differs from a typed input (that input becomes read-only). The agent wakes
    on the union of those reads. When the wake contract needs a condition/`debounce` or differs from
    the reads, bind the agent explicitly with `AgentBinding`/`Flow.bind`.

    For several steps, build the agent explicitly:
    `Agent("answer", steps=[Scout(), Answerer()])` plus a binding.
    """
    if func is not None and not callable(func):
        raise TypeError("@agent must wrap a function")

    def decorate(fn: Callable[..., Any]) -> Agent:
        function_step = step(
            reads=reads,
            produces=produces,
            name=name or fn.__name__,
            scope=scope,
            provenance=provenance,
        )(fn)
        result = Agent(
            name or fn.__name__,
            steps=[function_step],
            retry=retry,
            timeout=timeout,
            fallback=fallback,
            priority=priority,
            concurrency_limit=concurrency_limit,
            capabilities=capabilities,
            wakes=wakes,
        )
        # Keep help()/introspection useful; the returned object is the agent.
        result.__doc__ = fn.__doc__
        return result

    return decorate if func is None else decorate(func)


__all__ = ["agent"]
