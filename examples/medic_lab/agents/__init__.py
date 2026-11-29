"""medic-lab agents — thin containers, example-local (§48)."""

from reactifact import Agent, Binding, Consume, PendingQuestion, Pipeline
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
GeneratorAgent = Binding(
    Agent(
        "generator",
        steps=[Generator()],
        concurrency_limit=2,
    ),
    consumes=[Consume(Question)],
)

InvestigatorAgent = Binding(
    Agent(
        "investigator",
        steps=[Investigator()],
    ),
    consumes=[Consume.by_field(Hypothesis, "status", "open")],
)

ResolverAgent = Binding(
    Agent(
        "resolver",
        steps=[Resolver()],
    ),
    consumes=[Consume(SourceRef)],
)

EvidenceAgent = Binding(
    Agent(
        "evidence_extractor",
        steps=[ExtractEvidence()],
        concurrency_limit=2,  # LLM-bound producers (§66)
    ),
    consumes=[Consume(TypedDoc)],
)

ClaimsAgent = Binding(
    Agent(
        "claim_builder",
        steps=[ClaimBuilder()],
    ),
    consumes=[Consume(Evidence)],
)

CrossCheckAgent = Binding(
    Agent(
        "cross_checker",
        steps=[CrossChecker()],
        priority=50,
    ),
    consumes=[Consume(Claim)],
)

EvaluatorAgent = Binding(
    Agent(
        "evaluator",
        steps=[evaluate],
        priority=100,
    ),
    consumes=[
        Consume(Hypothesis),
        Consume(Evidence),
        Consume(Claim),
        Consume(TypedDoc),
        Consume(SearchDone),
    ],
)

SteerAgent = Binding(
    Agent(
        "steer",
        steps=[Steer()],
        priority=100,
    ),
    consumes=[Consume(Hypothesis), Consume(Claim), Consume(Evidence)],
)

DeepenAgent = Binding(
    Agent(
        "deepen",
        steps=[Deepen()],
        concurrency_limit=2,  # LLM-bound producers (§66)
    ),
    consumes=[Consume.by_field(PendingQuestion, "answered", True)],
)

ReporterAgent = Binding(
    Agent(
        "reporter",
        steps=[Reporter()],
        concurrency_limit=2,  # LLM-bound producers (§66)
        priority=100,
    ),
    consumes=[Consume(Hypothesis), Consume(PendingQuestion)],
)


def medic_lab_agents() -> list[Binding]:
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
).add(medic_lab_agents())


def medic_lab_scheduler() -> Scheduler:
    """Uncertainty-driven scheduling (§26): when several open hypotheses are
    eligible for (re-)investigation in the same generation, prioritize the
    most-contradicted one first. Same `supports`/`contradicts` relations
    `Evaluator` already scores by hand (`agents/evaluate.py`) — this reuses
    the signal to drive execution order, not just the report."""
    return uncertainty_policy(metric=relation_balance_metric())
