"""medic-lab agents — thin containers, example-local (§48)."""

from pydantic import BaseModel
from reactifact import Flow, PendingQuestion, Port
from reactifact._step import Select
from reactifact.flow.groups import NodeGroup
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

#: The reusable definition behind the console and the web app.
FLOW = Flow(name="medic-lab")

_GENERATOR = Generator()
_INVESTIGATOR = Investigator()
_RESOLVER = Resolver()
_EVIDENCE_EXTRACTOR = ExtractEvidence()
_CLAIM_BUILDER = ClaimBuilder()
_CROSS_CHECKER = CrossChecker()
_STEER = Steer()
_DEEPEN = Deepen()
_REPORTER = Reporter()

#: LLM-bound producers run at most two at a time (§66).
GeneratorGroup = NodeGroup(
    nodes=[_GENERATOR],
    on=Question,
    name="generator",
    concurrency_limit=2,
)

InvestigatorGroup = NodeGroup(
    nodes=[_INVESTIGATOR],
    on=Select[Hypothesis].by_field("status", "open"),
    name="investigator",
)

ResolverGroup = NodeGroup(
    nodes=[_RESOLVER],
    on=SourceRef,
    name="resolver",
)

EvidenceGroup = NodeGroup(
    nodes=[_EVIDENCE_EXTRACTOR],
    on=TypedDoc,
    name="evidence_extractor",
    concurrency_limit=2,  # LLM-bound producers (§66)
)

ClaimsGroup = NodeGroup(
    nodes=[_CLAIM_BUILDER],
    on=Evidence,
    name="claim_builder",
)

CrossCheckGroup = NodeGroup(
    nodes=[_CROSS_CHECKER],
    on=Claim,
    name="cross_checker",
    priority=50,
)

EvaluatorGroup = NodeGroup(
    nodes=[evaluate],
    on=[Hypothesis, Evidence, Claim, TypedDoc, SearchDone],
    name="evaluator",
    priority=100,
)

SteerGroup = NodeGroup(
    nodes=[_STEER],
    on=[Hypothesis, Claim, Evidence],
    name="steer",
    priority=100,
)

DeepenGroup = NodeGroup(
    nodes=[_DEEPEN],
    on=Select[PendingQuestion].by_field("answered", True),
    name="deepen",
    concurrency_limit=2,  # LLM-bound producers (§66)
)

ReporterGroup = NodeGroup(
    nodes=[_REPORTER],
    on=[Hypothesis, PendingQuestion],
    name="reporter",
    concurrency_limit=2,  # LLM-bound producers (§66)
    priority=100,
)

_AGENTS: list[NodeGroup] = [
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

_question = FLOW.input(Question)
_REPORT_TYPES: dict[NodeGroup, type[BaseModel]] = {
    GeneratorGroup: Hypothesis,
    InvestigatorGroup: Hypothesis,
    ResolverGroup: TypedDoc,
    EvidenceGroup: Evidence,
    ClaimsGroup: Claim,
    CrossCheckGroup: Claim,
    EvaluatorGroup: Hypothesis,
    SteerGroup: PendingQuestion,
    DeepenGroup: PendingQuestion,
    ReporterGroup: ResearchReport,
}
_reporter_port: Port[BaseModel] | None = None
for _group in _AGENTS:
    _port: Port[BaseModel] = FLOW.recipe(
        _group,
        source=_question,
        output=_REPORT_TYPES[_group],
        name=_group.name,
    )
    if _group is ReporterGroup:
        _reporter_port = _port
assert _reporter_port is not None
FLOW.output(_reporter_port)


def medic_lab_agents() -> list[NodeGroup]:
    return list(_AGENTS)


def medic_lab_scheduler() -> Scheduler:
    """Uncertainty-driven scheduling (§26): when several open hypotheses are
    eligible for (re-)investigation in the same generation, prioritize the
    most-contradicted one first. Same `supports`/`contradicts` relations
    `Evaluator` already scores by hand (`agents/evaluate.py`) — this reuses
    the signal to drive execution order, not just the report."""
    return uncertainty_policy(metric=relation_balance_metric())
