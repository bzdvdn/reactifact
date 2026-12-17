"""forklab agents — one per fork strategy, one for the merge."""

from reactifact._step import Select
from reactifact.flow.legacy import Flow

from ..models import Answer, Evidence, Question, Review, Strategy
from .evaluate import evaluate
from .investigate import investigate

#: Each fork gets its own one-function agent.
INVESTIGATE_FLOW = Flow(
    name="forklab:investigate",
    extra_seed_types=[Strategy],
    extra_terminal_types=[Evidence],
)
INVESTIGATE_FLOW.node(
    investigate,
    on=[
        Select[Strategy].by_field("branch", "depth"),
        Select[Strategy].by_field("branch", "breadth"),
    ],
    name="investigate",
    provenance=None,
)
INVESTIGATE_FLOW.start(investigate, seed=Question).finish(investigate, answer=Evidence)
InvestigateGroup = INVESTIGATE_FLOW.groups[0]

#: Runs on the merged context and produces the final Answer.
EVALUATE_FLOW = Flow(
    name="forklab:evaluate",
    extra_seed_types=[Evidence, Review],
)
EVALUATE_FLOW.node(evaluate, on=Review, name="evaluate", provenance=None)
EVALUATE_FLOW.start(evaluate, seed=Question).finish(evaluate, answer=Answer)
EvaluateGroup = EVALUATE_FLOW.groups[0]

__all__ = [
    "EVALUATE_FLOW",
    "INVESTIGATE_FLOW",
    "EvaluateGroup",
    "InvestigateGroup",
]
