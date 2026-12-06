"""medic-lab agents — thin containers, example-local (§48)."""

from reactifact import Group, PendingQuestion, Pipeline, Select
from reactifact.scheduler import Scheduler, relation_balance_metric, uncertainty_policy
from reactifact.sources import SourceRef

from ..models import (
    Claim,
    Evidence,
    Hypothesis,
    Question,
    ResearchReport,
    SearchDone,
    TypedDoc,
)
from ._evaluate import evaluate
from ._stages import (
    ClaimBuilder,
    CrossChecker,
    ExtractEvidence,
    Generator,
    Investigator,
    Resolver,
)
from ._steer import Deepen, Reporter, Steer

#: LLM-bound producers run at most two at a time (§66).
GeneratorGroup = Group(
    steps=[Generator()],
    on=Question,
    name="generator",
    concurrency_limit=2,
)

InvestigatorGroup = Group(
    steps=[Investigator()],
    on=Select[Hypothesis].by_field("status", "open"),
    name="investigator",
)

ResolverGroup = Group(
    steps=[Resolver()],
    on=SourceRef,
    name="resolver",
)

EvidenceGroup = Group(
    steps=[ExtractEvidence()],
    on=TypedDoc,
    name="evidence_extractor",
    concurrency_limit=2,  # LLM-bound producers (§66)
)

ClaimsGroup = Group(
    steps=[ClaimBuilder()],
    on=Evidence,
    name="claim_builder",
)

CrossCheckGroup = Group(
    steps=[CrossChecker()],
    on=Claim,
    name="cross_checker",
    priority=50,
)

EvaluatorGroup = Group(
    steps=[evaluate],
    on=[Hypothesis, Evidence, Claim, TypedDoc, SearchDone],
    name="evaluator",
    priority=100,
)

SteerGroup = Group(
    steps=[Steer()],
    on=[Hypothesis, Claim, Evidence],
    name="steer",
    priority=100,
)

DeepenGroup = Group(
    steps=[Deepen()],
    on=Select[PendingQuestion].by_field("answered", True),
    name="deepen",
    concurrency_limit=2,  # LLM-bound producers (§66)
)

ReporterGroup = Group(
    steps=[Reporter()],
    on=[Hypothesis, PendingQuestion],
    name="reporter",
    concurrency_limit=2,  # LLM-bound producers (§66)
    priority=100,
)


def medic_lab_agents() -> list[Group]:
    return [
        GeneratorGroup,
        InvestigatorGroup,
        ResolverGroup,
        EvidenceGroup,
        ClaimsGroup,
        CrossCheckGroup,
        EvaluatorGroup,
        SteerGroup,
        DeepenGroup,
        ReporterGroup,
    ]


#: The reusable definition behind the console and the web app.
PIPELINE = Pipeline(
    name="medic-lab",
    seed_type=Question,
    answer_type=ResearchReport,
)
PIPELINE.mount(medic_lab_agents())


def medic_lab_scheduler() -> Scheduler:
    """Uncertainty-driven scheduling (§26): when several open hypotheses are
    eligible for (re-)investigation in the same generation, prioritize the
    most-contradicted one first. Same `supports`/`contradicts` relations
    `Evaluator` already scores by hand (`agents/evaluate.py`) — this reuses
    the signal to drive execution order, not just the report."""
    return uncertainty_policy(metric=relation_balance_metric())
