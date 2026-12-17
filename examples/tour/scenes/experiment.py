"""Experiment/Arena: two variants on one dataset, one winner."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel
from reactifact import Context
from reactifact.eval.dataset import Dataset
from reactifact.experiments import Experiment
from reactifact.flow.legacy import Flow


class Question(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


UPPER_FLOW = Flow(name="upper")


@UPPER_FLOW.node(provenance=None, name="upper")
async def upper(question: Question) -> Answer:
    return Answer(text=question.text.upper())


UPPER_FLOW.start(upper).finish(upper)

LOWER_FLOW = Flow(name="lower")


@LOWER_FLOW.node(provenance=None, name="lower")
async def lower(question: Question) -> Answer:
    return Answer(text=question.text.lower())


LOWER_FLOW.start(lower).finish(lower)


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
