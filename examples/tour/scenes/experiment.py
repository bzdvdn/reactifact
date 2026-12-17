"""Experiment/Arena: two variants on one dataset, one winner."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel
from reactifact import Context, Flow
from reactifact.eval.dataset import Dataset
from reactifact.experiments import Experiment


class Question(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


async def upper(question: Question) -> Answer:
    return Answer(text=question.text.upper())


UPPER_FLOW = Flow(name="upper")
_upper_question = UPPER_FLOW.input(Question)
UPPER_FLOW.output(
    UPPER_FLOW.node(
        upper,
        inputs={"question": _upper_question},
        name="upper",
        provenance=None,
    )
)


async def lower(question: Question) -> Answer:
    return Answer(text=question.text.lower())


LOWER_FLOW = Flow(name="lower")
_lower_question = LOWER_FLOW.input(Question)
LOWER_FLOW.output(
    LOWER_FLOW.node(
        lower,
        inputs={"question": _lower_question},
        name="lower",
        provenance=None,
    )
)


def _seed(context: Context, inputs: Mapping[str, Any]) -> None:
    context.create(Question(text=inputs["question"]))


def _exact(eval_input: Any) -> float:
    expected = (eval_input.example.reference_outputs or {}).get("answer")
    return 1.0 if eval_input.outputs.get("answer") == expected else 0.0


async def run_experiment_scene() -> dict[str, Any]:
    dataset = Dataset.from_list(
        [
            {
                "inputs": {"question": "hello"},
                "reference_outputs": {"answer": "HELLO"},
            },
            {
                "inputs": {"question": "world"},
                "reference_outputs": {"answer": "WORLD"},
            },
        ]
    )
    result = await Experiment(
        base=Context(),
        variants={"upper": UPPER_FLOW.groups, "lower": LOWER_FLOW.groups},
        dataset=dataset,
        seed=_seed,
        evaluators=[_exact],
        name="tour",
    ).run()
    return {
        "winner": result.winner,
        "rows": result.table(),
        "table": result.render(),
        "dataset_version": result.dataset_version,
    }
