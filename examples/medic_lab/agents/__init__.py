"""medic-lab agents — thin containers, example-local (§48)."""

from reactifact import Agent, Consume, PendingQuestion, Pipeline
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
GeneratorAgent = Agent(
    steps=[Generator()],
    consumes=[Consume(Question)],
    name="generator",
    concurrency_limit=2,
)

InvestigatorAgent = Agent(
    steps=[Investigator()],
    consumes=[Consume.by_field(Hypothesis, "status", "open")],
    name="investigator",
)

ResolverAgent = Agent(
    steps=[Resolver()],
    consumes=[Consume(SourceRef)],
    name="resolver",
)

EvidenceAgent = Agent(
    steps=[ExtractEvidence()],
    consumes=[Consume(TypedDoc)],
    name="evidence_extractor",
    concurrency_limit=2,  # LLM-bound producers (§66)
)

ClaimsAgent = Agent(
    steps=[ClaimBuilder()],
    consumes=[Consume(Evidence)],
    name="claim_builder",
)

CrossCheckAgent = Agent(
    steps=[CrossChecker()],
    consumes=[Consume(Claim)],
    name="cross_checker",
    priority=50,
)

EvaluatorAgent = Agent(
    steps=[evaluate],
    consumes=[
        Consume(Hypothesis),
        Consume(Evidence),
        Consume(Claim),
        Consume(TypedDoc),
        Consume(SearchDone),
    ],
    name="evaluator",
    priority=100,
)

SteerAgent = Agent(
    steps=[Steer()],
    consumes=[Consume(Hypothesis), Consume(Claim), Consume(Evidence)],
    name="steer",
    priority=100,
)

DeepenAgent = Agent(
    steps=[Deepen()],
    consumes=[Consume.by_field(PendingQuestion, "answered", True)],
    name="deepen",
    concurrency_limit=2,  # LLM-bound producers (§66)
)

ReporterAgent = Agent(
    steps=[Reporter()],
    consumes=[Consume(Hypothesis), Consume(PendingQuestion)],
    name="reporter",
    concurrency_limit=2,  # LLM-bound producers (§66)
    priority=100,
)


def medic_lab_agents() -> list[Agent]:
    return [
        GeneratorAgent,
        InvestigatorAgent,
        ResolverAgent,
        EvidenceAgent,
        ClaimsAgent,
        CrossCheckAgent,
        EvaluatorAgent,
        SteerAgent,
        DeepenAgent,
        ReporterAgent,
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
