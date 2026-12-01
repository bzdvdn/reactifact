"""forklab agents — one per fork strategy, one for the merge."""

from reactifact import Binding, Consume, Pipeline

from ..models import Answer, Evidence, Question, Review, Strategy
from .evaluate import evaluate
from .investigate import investigate

#: Each fork gets its own one-function agent.
InvestigateAgent = Binding(
    steps=[investigate],
    consumes=[
        Consume(
            Strategy,
            condition=lambda artifact: artifact.data.branch == "depth",
        ),
        Consume(
            Strategy,
            condition=lambda artifact: artifact.data.branch == "breadth",
        ),
    ],
    name="investigate",
)

#: Runs on the merged context and produces the final Answer.
EvaluateAgent = Binding(steps=[evaluate], consumes=[Consume(Review)], name="evaluate")

#: The two reusable definitions; each fork and the merged state run one.
INVESTIGATE = Pipeline(
    name="forklab:investigate",
    seed_type=Question,
    answer_type=Answer,
    extra_seed_types=[Strategy],
    extra_terminal_types=[Evidence],
)
INVESTIGATE.mount([InvestigateAgent])
EVALUATE = Pipeline(
    name="forklab:evaluate",
    seed_type=Question,
    answer_type=Answer,
    extra_seed_types=[Evidence, Review],
)
EVALUATE.mount([EvaluateAgent])

__all__ = ["EVALUATE", "INVESTIGATE", "EvaluateAgent", "InvestigateAgent"]
