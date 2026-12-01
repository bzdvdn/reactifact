"""Demo-assistant agents — one public agent per capability.

The runtime schedules by artifact availability; each public name is an
`Binding` that states the wake contract, while the agent functions hold
the domain logic.
"""

from reactifact import Binding, Consume, Pipeline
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
Planner = Binding(steps=[plan], consumes=[Consume(UserQuery)], name="planner")

#: Fan-out over sources: refs → SourceRef + search-complete marker.
SearchScout = Binding(
    steps=[search_sources], consumes=[Consume(ResearchTurn)], name="search_scout"
)

#: Lazy materialization of a text link into a typed document.
Resolver = Binding(
    steps=[resolve_text],
    consumes=[
        Consume(
            SourceRef,
            condition=lambda artifact: not artifact.data.metadata.get("structured"),
        )
    ],
    name="resolver",
)

#: Lazy materialization of a structured ref into a spreadsheet (§29).
TableResolver = Binding(
    steps=[resolve_table],
    consumes=[
        Consume(
            SourceRef,
            condition=lambda artifact: bool(artifact.data.metadata.get("structured")),
        )
    ],
    name="table_resolver",
)

#: Extracts key facts from a document.
EvidenceBuilder = Binding(
    steps=[extract_evidence], consumes=[Consume(TypedDoc)], name="evidence_builder"
)

#: Verifies facts: builds claims with confidence and finds contradictions.
Verifier = Binding(steps=[verify_claims], consumes=[Consume(Evidence)], name="verifier")

#: Computes over the spreadsheet if the question asks for an aggregate.
Calculator = Binding(
    steps=[calculate_aggregate], consumes=[Consume(Spreadsheet)], name="calculator"
)

#: Assembles the answer once the turn becomes answerable (§17).
AnswerBuilder = Binding(
    steps=[build_answer],
    consumes=[Consume.by_field(ResearchTurn, "status", "answerable")],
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

#: The reusable definition: `Application(PIPELINE)` → `.run()`/`.chat()`.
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
