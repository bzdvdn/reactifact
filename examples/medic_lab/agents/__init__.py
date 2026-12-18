"""medic-lab agents — typed Flow nodes, example-local (§48)."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel
from reactifact import Flow, PendingQuestion, Port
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
    claim_builder,
    cross_checker,
    extract_evidence,
    generator,
    investigator,
    resolver,
)
from ._steer import deepen, reporter, steer

#: The reusable definition behind the console and the web app.
FLOW = Flow(name="medic-lab")
_question = FLOW.input(Question)
_question_changed = _question.changed
_hypotheses = FLOW.input(Hypothesis)

_generator = FLOW.node(
    generator,
    inputs={"question": _question},
    name="generator",
    concurrency_limit=2,
)
_open_hypotheses = _hypotheses.changed.where(lambda hyp: hyp.status == "open")
_investigator = FLOW.node(
    investigator,
    inputs={
        "hyp_art": _open_hypotheses,
        "question": _question_changed,
    },
    name="investigator",
)
_source_refs = _investigator.case(SourceRef).changed
_resolver = FLOW.node(
    resolver,
    inputs={"ref_art": _source_refs},
    name="resolver",
)
_evidence = FLOW.node(
    extract_evidence,
    inputs={"doc_art": _resolver.changed},
    name="evidence_extractor",
    concurrency_limit=2,
)
_claims = FLOW.node(
    claim_builder,
    inputs={"ev_art": _evidence.changed},
    name="claim_builder",
)
_cross_checker = FLOW.node(
    cross_checker,
    inputs={"claim_art": _claims.changed},
    name="cross_checker",
    priority=50,
)
_evaluator = FLOW.node(
    evaluate,
    inputs={
        "question": _question_changed,
        "hypotheses": _hypotheses.changed,
        "evidences": _evidence.changed,
        "claims": _claims.changed,
        "docs": _resolver.changed,
        "searches": _investigator.case(SearchDone).changed,
    },
    name="evaluator",
    priority=100,
)
_steer = FLOW.node(
    steer,
    inputs={
        "question": _question_changed,
        "hypotheses": _hypotheses.changed,
        "claims": _claims.changed,
        "evidences": _evidence.changed,
    },
    name="steer",
    priority=100,
)
_steer_question = _steer.case(PendingQuestion).created
_deepen = FLOW.node(
    deepen,
    inputs={
        "q_art": _steer_question.changed.where(lambda q: q.answered),
    },
    name="deepen",
    concurrency_limit=2,
)
_reporter = FLOW.node(
    reporter,
    inputs={
        "question": _question_changed,
        "hypotheses": _hypotheses.changed,
        "pending": _steer_question.changed,
    },
    name="reporter",
    priority=100,
    concurrency_limit=2,
)
FLOW.output(_reporter)

_AGENTS = [
    _generator,
    _investigator,
    _resolver,
    _evidence,
    _claims,
    _cross_checker,
    _evaluator,
    _steer,
    _deepen,
    _reporter,
]

_GROUPS = {group.name: group for group in FLOW.groups}
GeneratorGroup = _GROUPS["generator"]
InvestigatorGroup = _GROUPS["investigator"]
ResolverGroup = _GROUPS["resolver"]
EvidenceGroup = _GROUPS["evidence_extractor"]
ClaimsGroup = _GROUPS["claim_builder"]
CrossCheckGroup = _GROUPS["cross_checker"]
EvaluatorGroup = _GROUPS["evaluator"]
SteerGroup = _GROUPS["steer"]
DeepenGroup = _GROUPS["deepen"]
ReporterGroup = _GROUPS["reporter"]


def medic_lab_agents() -> list[Any]:
    return list(FLOW.groups)


def medic_lab_scheduler() -> Scheduler:
    """Uncertainty-driven scheduling (§26): prioritize the most-contradicted
    open hypothesis first when several are eligible in the same generation."""
    return uncertainty_policy(metric=relation_balance_metric())


__all__ = [
    "CrossCheckGroup",
    "DeepenGroup",
    "EvaluatorGroup",
    "EvidenceGroup",
    "FLOW",
    "GeneratorGroup",
    "InvestigatorGroup",
    "ReporterGroup",
    "ResolverGroup",
    "SteerGroup",
    "ClaimsGroup",
    "medic_lab_agents",
    "medic_lab_scheduler",
]
