"""Demo-assistant agents — one public agent group per capability.

The runtime schedules by artifact availability; each public name is a
`NodeGroup`/`Group` with its wake contract, built from the shared typed `FLOW`.
"""

from reactifact._step import Select
from reactifact.flow._reactive import Flow
from reactifact.sources import SourceRef

from ..models import (
    Answer,
    ChatReply,
    Evidence,
    ResearchTurn,
    Spreadsheet,
    TypedDoc,
    UserQuery,
)
from .calculate import calculate_aggregate
from .evaluate import ProgressEvaluator as _ProgressEvaluator
from .evaluate import build_answer
from .evidence import extract_evidence, verify_claims
from .planner import plan
from .search import (
    ResolveTextNode,
    SearchSourcesNode,
    resolve_table,
)

#: The reusable typed flow: `FLOW.compile(...)` → `Application`/`Chat`.
FLOW = Flow(name="knowledge", extra_terminal_types=(Answer,))

#: Router: greeting/direct → ChatReply, research → ResearchTurn.
FLOW.node(plan, on=UserQuery, name="planner")

#: Fan-out over sources: refs → SourceRef + search-complete marker.
FLOW.node(SearchSourcesNode(), on=ResearchTurn, name="search_scout")

#: Lazy materialization of a text link into a typed document.
FLOW.node(
    ResolveTextNode(),
    on=Select[SourceRef].when(lambda a: not a.data.metadata.get("structured")),
    name="resolver",
)

#: Lazy materialization of a structured ref into a spreadsheet (§29).
FLOW.node(
    resolve_table,
    on=Select[SourceRef].when(lambda a: bool(a.data.metadata.get("structured"))),
    name="table_resolver",
    provenance=None,
)

#: Extracts key facts from a document.
FLOW.node(extract_evidence, on=TypedDoc, name="evidence_builder", provenance=None)

#: Verifies facts: builds claims with confidence and finds contradictions.
FLOW.node(
    verify_claims,
    on=Evidence,
    name="verifier",
    scope="query_id",
    provenance=None,
)

#: Computes over the spreadsheet if the question asks for an aggregate.
FLOW.node(
    calculate_aggregate,
    on=Spreadsheet,
    name="calculator",
    scope="query_id",
    provenance=None,
)

#: Deterministic turn overseer: one agent around the status-machine node.
FLOW.include(_ProgressEvaluator)

#: Assembles the answer once the turn becomes answerable (§17).
FLOW.node(
    build_answer,
    on=Select[ResearchTurn].by_field("status", "answerable"),
    name="answer_builder",
    scope="query_id",
    provenance=None,
)

FLOW.start(plan).finish(plan, answer=ChatReply)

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
]
