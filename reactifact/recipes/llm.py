"""recipes.llm_step — a one-shot structured LLM step as a real `Step`.

This is a small authoring recipe, not a facade: `llm_step(...)` returns an
ordinary `Step` that consumes one typed artifact and produces one typed
artifact through `structured_llm`. It owns no `Context`, no `Runtime` and no
`.ask()` method — wire it with `Pipeline.on(...)`/`Group`, run it with
`Application`/`Runtime`, and it gets contracts, ordering, budgets, traces and
replay from the normal runtime.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Generic, TypeVar

from pydantic import BaseModel

from ..artifacts import Artifact
from ..context import Context
from ..effects import Effects
from ..flow.nodes import BaseNode
from ..provenance import DERIVED_FROM, RelationName
from ..structured import structured_llm

TIn = TypeVar("TIn", bound=BaseModel)
TOut = TypeVar("TOut", bound=BaseModel)


def _default_prompt(data: BaseModel) -> str:
    text = getattr(data, "text", None)
    return text if isinstance(text, str) else ""


class _LLMStep(BaseNode, Generic[TIn, TOut]):
    def __init__(
        self,
        *,
        system: str,
        consumes: type[TIn],
        produces: type[TOut],
        prompt: Callable[[TIn], str] | None,
        name: str,
        attempts: int,
        temperature: float | None,
        max_tokens: int | None,
        provenance: RelationName | str | bool | None,
    ) -> None:
        super().__init__(
            produces=produces,
            select=[consumes],
            name=name,
            provenance=provenance,
        )
        self.system = system
        self.consumes_type = consumes
        self.produces_type = produces
        self.prompt = prompt or _default_prompt
        self.attempts = attempts
        self.temperature = temperature
        self.max_tokens = max_tokens

    def _source(
        self,
        trigger: Artifact[Any] | None,
        inputs: list[Artifact[Any]],
    ) -> Artifact[TIn] | None:
        if trigger is not None and isinstance(trigger.data, self.consumes_type):
            return trigger
        for item in inputs:
            if isinstance(item.data, self.consumes_type):
                return item
        return None

    async def run(
        self,
        context: Context,
        effects: Effects,
        trigger: Artifact[Any] | None,
        inputs: list[Artifact[Any]],
    ) -> None:
        source = self._source(trigger, inputs)
        if source is None:
            return None
        body = await structured_llm(
            context.resources.llm,
            schema=self.produces_type,
            system=self.system,
            user=self.prompt(source.data),
            attempts=self.attempts,
            temperature=self.temperature,
            max_tokens=self.max_tokens,
        )
        if body is None:
            return None
        effects.create_once_from(source, body)
        return None


def llm_step(
    system: str,
    *,
    consumes: type[TIn],
    produces: type[TOut],
    prompt: Callable[[TIn], str] | None = None,
    name: str = "llm",
    attempts: int = 2,
    temperature: float | None = None,
    max_tokens: int | None = None,
    provenance: RelationName | str | bool | None = DERIVED_FROM,
) -> BaseNode:
    """Build a typed structured-output `Step` for one LLM call.

    `consumes` and `produces` are the input/output pydantic models. `prompt`
    renders the input artifact's data into the user message; when omitted it
    reads `data.text` (string models should pass their own `prompt=`).
    `structured_llm` supplies tolerant JSON parsing, one repair retry and the
    honest `None` contract on provider/parse failure. The created artifact gets
    the stable id `f"{produces.__name__.lower()}:{source.id}"` via
    `effects.create_once_from` and, by default, a `derived_from` provenance
    link to its source (`provenance=None` disables it).

        pipeline = Pipeline(seed_type=Question, answer_type=Answer)
        pipeline.on(
            Question,
            llm_step(
                "Answer in one short sentence.",
                consumes=Question,
                produces=Answer,
                prompt=lambda q: q.text,
            ),
            name="answer",
        )
    """
    return _LLMStep(
        system=system,
        consumes=consumes,
        produces=produces,
        prompt=prompt,
        name=name,
        attempts=attempts,
        temperature=temperature,
        max_tokens=max_tokens,
        provenance=provenance,
    )


__all__ = ["llm_step"]
