"""recipes.llm_step — a one-shot structured LLM node for typed ``Flow``.

The builder binds a typed source port to a typed output model:

    answer = llm_step(
        flow,
        system="Answer in one short sentence.",
        source=question,
        output=Answer,
        name="answer",
    )
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TypeVar

from pydantic import BaseModel

from ..artifacts import Artifact
from ..context import Context
from ..flow import Flow, FlowStage, Linked, Port
from ..provenance import DERIVED_FROM, RelationName
from ..structured import structured_llm

TIn = TypeVar("TIn", bound=BaseModel)
TOut = TypeVar("TOut", bound=BaseModel)


def _default_prompt(data: BaseModel) -> str:
    text = getattr(data, "text", None)
    return text if isinstance(text, str) else ""


def llm_step(
    flow: Flow | FlowStage,
    *,
    system: str,
    source: Port[TIn],
    output: type[TOut],
    prompt: Callable[[TIn], str] | None = None,
    name: str = "llm",
    attempts: int = 2,
    temperature: float | None = None,
    max_tokens: int | None = None,
    provenance: RelationName | str | bool | None = DERIVED_FROM,
) -> Port[TOut]:
    """Mount a typed structured-output LLM call on ``flow`` and return its port."""
    source_model = source.base_model
    prompt_fn = prompt or _default_prompt

    async def call(
        context: Context,
        source_art: Artifact[TIn],
    ) -> Linked[Artifact[TOut]] | Artifact[TOut] | None:
        body = await structured_llm(
            context.resources.llm,
            schema=output,
            system=system,
            user=prompt_fn(source_art.data),
            attempts=attempts,
            temperature=temperature,
            max_tokens=max_tokens,
        )
        if body is None:
            return None
        artifact_id = f"{output.__name__.lower()}:{source_art.id}"
        if context.get(artifact_id) is not None:
            return None
        artifact = Artifact(body, id=artifact_id)
        if provenance is None or provenance is False:
            return artifact
        relation = str(DERIVED_FROM) if provenance is True else str(provenance)
        return Linked(artifact, links=((relation, source_art),))

    # The node contract is dynamic in ``output``; inject concrete annotations
    # so Flow can register the typed port without runtime re-parsing generics.
    call.__annotations__ = {
        "context": Context,
        "source_art": Artifact[source_model],  # type: ignore[valid-type]
        "return": Linked[Artifact[output]] | Artifact[output] | None,  # type: ignore[valid-type]
    }
    node = flow.node(call, name=name, provenance=None)
    return node.case(output)


__all__ = ["llm_step"]
