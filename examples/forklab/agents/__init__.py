"""forklab agents — one per fork strategy, one for the merge."""

from reactifact import Group, Pipeline, Select

from ..models import Answer, Evidence, Question, Review, Strategy
from .evaluate import evaluate
from .investigate import investigate

#: Each fork gets its own one-function agent.
InvestigateGroup = Group(
    steps=[investigate],
    on=[
        Select[Strategy].by_field("branch", "depth"),
        Select[Strategy].by_field("branch", "breadth"),
    ],
    name="investigate",
)

#: Runs on the merged context and produces the final Answer.
EvaluateGroup = Group(steps=[evaluate], on=Review, name="evaluate")

#: The two reusable definitions; each fork and the merged state run one.
INVESTIGATE = Pipeline(
    name="forklab:investigate",
    seed_type=Question,
    answer_type=Answer,
    extra_seed_types=[Strategy],
    extra_terminal_types=[Evidence],
)
INVESTIGATE.mount([InvestigateGroup])
EVALUATE = Pipeline(
    name="forklab:evaluate",
    seed_type=Question,
    answer_type=Answer,
    extra_seed_types=[Evidence, Review],
)
EVALUATE.mount([EvaluateGroup])

__all__ = ["EVALUATE", "INVESTIGATE", "EvaluateGroup", "InvestigateGroup"]
