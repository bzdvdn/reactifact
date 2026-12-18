"""Demo-assistant agents — one public agent group per capability.

The runtime schedules by artifact availability; each public name is its typed
Flow agent group, built from the shared typed `FLOW`.
"""

from reactifact import Flow
from reactifact.sources import SourceRef

from ..models import (
    Answer,
    Calculation,
    ChatReply,
    Claim,
    Evidence,
    ResearchTurn,
    SearchDone,
    Spreadsheet,
    TypedDoc,
    UserQuery,
)
from .calculate import calculate_aggregate
from .evaluate import build_answer, evaluate_turn
from .evidence import extract_evidence, verify_claims
from .planner import plan
from .search import resolve_table, resolve_text, search_sources

#: The reusable typed flow: `FLOW.compile(...)` → `Application`/`Chat`.
flow = Flow(name="knowledge")
_query = flow.input(UserQuery)
_plan = flow.node(plan, inputs={"query": _query}, name="planner")
_chat_reply = _plan.case(ChatReply)
_research = _plan.case(ResearchTurn)

_search = flow.node(
    search_sources,
    inputs={"turn": _research},
    name="search_scout",
    scope="query_id",
    provenance=None,
)
_source_refs = _search.case(SourceRef)

_resolver = flow.node(
    resolve_text,
    inputs={
        "ref_artifact": _source_refs.where(
            lambda ref: not ref.metadata.get("structured")
        )
    },
    name="resolver",
    provenance=None,
)
_table_resolver = flow.node(
    resolve_table,
    inputs={
        "ref_artifact": _source_refs.where(
            lambda ref: bool(ref.metadata.get("structured"))
        )
    },
    name="table_resolver",
    provenance=None,
)
_evidence = flow.node(
    extract_evidence,
    inputs={"doc_artifact": _resolver},
    name="evidence_builder",
    provenance=None,
)
_claims = flow.node(
    verify_claims,
    inputs={"evidence_art": _evidence},
    name="verifier",
    scope="query_id",
    provenance=None,
)
_calculation = flow.node(
    calculate_aggregate,
    inputs={
        "sheet_art": _table_resolver,
        "turn": _research.readonly(),
    },
    name="calculator",
    scope="query_id",
    provenance=None,
)
_answer = flow.node(
    build_answer,
    inputs={"turn": _research.changed.where(lambda turn: turn.status == "answerable")},
    name="answer_builder",
    scope="query_id",
    provenance=None,
)
_search_done = _search.case(SearchDone)
flow.node(
    evaluate_turn,
    inputs={
        "turn_art": _research.changed,
        "refs": _source_refs,
        "docs": _resolver,
        "evidences": _evidence,
        "claims": _claims,
        "spreadsheets": _table_resolver,
        "calculations": _calculation,
        "searches": _search_done,
        "answers": _answer,
    },
    name="progress_evaluator",
    scope="query_id",
    priority=100,
)
flow.output(_answer)
flow.output(_chat_reply)

#: The reusable typed flow: `FLOW.compile(...)` → `Application`/`Chat`.
FLOW = flow

_GROUPS = {group.name: group for group in FLOW.groups}
Planner = _GROUPS["planner"]
SearchScout = _GROUPS["search_scout"]
Resolver = _GROUPS["resolver"]
TableResolver = _GROUPS["table_resolver"]
EvidenceBuilder = _GROUPS["evidence_builder"]
Verifier = _GROUPS["verifier"]
Calculator = _GROUPS["calculator"]
ProgressEvaluator = _GROUPS["progress_evaluator"]
AnswerBuilder = _GROUPS["answer_builder"]

#: The full pipeline, in no particular order — the runtime schedules by
#: reaction to state changes, not by this list's order.
AGENTS = [
    Planner,
    SearchScout,
    Resolver,
    TableResolver,
    EvidenceBuilder,
    Verifier,
    Calculator,
    ProgressEvaluator,
    AnswerBuilder,
]

__all__ = [
    "AGENTS",
    "AnswerBuilder",
    "Calculator",
    "EvidenceBuilder",
    "FLOW",
    "Planner",
    "ProgressEvaluator",
    "Resolver",
    "SearchScout",
    "TableResolver",
    "Verifier",
    "flow",
]
