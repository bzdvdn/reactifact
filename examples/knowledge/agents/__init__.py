"""Demo-assistant agents — one public agent per capability.

The runtime schedules by artifact availability; each public name is an
`Group` that states the wake contract, while the agent functions hold
the domain logic.
"""

from reactifact import Group, Pipeline, Select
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
from .evaluate import ProgressEvaluator, build_answer
from .evidence import extract_evidence, verify_claims
from .planner import plan
from .search import resolve_table, resolve_text, search_sources

#: Router: greeting/direct → ChatReply, research → ResearchTurn.
Planner = Group(steps=[plan], on=UserQuery, name="planner")

#: Fan-out over sources: refs → SourceRef + search-complete marker.
SearchScout = Group(steps=[search_sources], on=ResearchTurn, name="search_scout")

#: Lazy materialization of a text link into a typed document.
Resolver = Group(
    steps=[resolve_text],
    on=Select[SourceRef].when(lambda data: not data.metadata.get("structured")),
    name="resolver",
)

#: Lazy materialization of a structured ref into a spreadsheet (§29).
TableResolver = Group(
    steps=[resolve_table],
    on=Select[SourceRef].when(lambda data: bool(data.metadata.get("structured"))),
    name="table_resolver",
)

#: Extracts key facts from a document.
EvidenceBuilder = Group(steps=[extract_evidence], on=TypedDoc, name="evidence_builder")

#: Verifies facts: builds claims with confidence and finds contradictions.
Verifier = Group(steps=[verify_claims], on=Evidence, name="verifier")

#: Computes over the spreadsheet if the question asks for an aggregate.
Calculator = Group(steps=[calculate_aggregate], on=Spreadsheet, name="calculator")

#: Assembles the answer once the turn becomes answerable (§17).
AnswerBuilder = Group(
    steps=[build_answer],
    on=Select[ResearchTurn].by_field("status", "answerable"),
    name="answer_builder",
)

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

#: The reusable definition: `PIPELINE.to_application()` → `.run()`/`.chat()`.
PIPELINE = Pipeline(
    name="knowledge",
    seed_type=UserQuery,
    answer_type=ChatReply,
    extra_terminal_types=[Answer],
)
PIPELINE.mount(AGENTS)

__all__ = [
    "AGENTS",
    "AnswerBuilder",
    "Calculator",
    "EvidenceBuilder",
    "PIPELINE",
    "Planner",
    "ProgressEvaluator",
    "Resolver",
    "SearchScout",
    "TableResolver",
    "Verifier",
]
