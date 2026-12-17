"""forklab agents — one per fork strategy, one for the merge."""

from reactifact import Flow

from ..models import Answer, Evidence, Question, Review, Strategy
from .evaluate import evaluate
from .investigate import investigate

#: Each fork gets its own one-function agent.
INVESTIGATE_FLOW = Flow(name="forklab:investigate")
_question = INVESTIGATE_FLOW.input(Question)
_strategy = INVESTIGATE_FLOW.input(Strategy)
_evidence = INVESTIGATE_FLOW.node(
    investigate,
    inputs={"strategy": _strategy, "question": _question.readonly()},
    name="investigate",
    provenance=None,
)
INVESTIGATE_FLOW.output(_evidence)
InvestigateGroup = INVESTIGATE_FLOW.groups[0]

#: Runs on the merged context and produces the final Answer.
EVALUATE_FLOW = Flow(name="forklab:evaluate")
_evaluate_question = EVALUATE_FLOW.input(Question)
_review = EVALUATE_FLOW.input(Review)
_evidence_collection = EVALUATE_FLOW.input(Evidence)
_answer = EVALUATE_FLOW.node(
    evaluate,
    inputs={
        "review": _review,
        "question": _evaluate_question.readonly(),
        "evidences": _evidence_collection.readonly(),
    },
    name="evaluate",
    provenance=None,
)
EVALUATE_FLOW.output(_answer)
EvaluateGroup = EVALUATE_FLOW.groups[0]

__all__ = [
    "EVALUATE_FLOW",
    "INVESTIGATE_FLOW",
    "EvaluateGroup",
    "InvestigateGroup",
]
