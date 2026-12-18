"""medic-lab stages: hypotheses, per-hypothesis channels, facts, contradictions."""

from __future__ import annotations

from pydantic import BaseModel
from reactifact import Artifact, Context, Linked
from reactifact.flow.types import LinkSpec
from reactifact.recipes import search_sources as search_source_refs
from reactifact.recipes import source_ref_id
from reactifact.sources import SourceRef
from reactifact.structured import StructuredLLM

from ..models import (
    Claim,
    Evidence,
    Hypothesis,
    Question,
    SearchDone,
    TypedDoc,
)
from ..prompts import SYSTEM_EXTRACTOR, SYSTEM_RESEARCHER
from ._common import (
    SCOUT_LIMIT,
    hypotheses_of,
    negatory,
    split_sentences,
    token_support,
)


class HypothesesOut(BaseModel):
    """Structured-LLM schema: alternative hypotheses for the question."""

    hypotheses: list[str] = []


class Body(BaseModel):
    """Structured-LLM schema: a neutral digest of one page."""

    text: str = ""


_hypotheses_prompt = StructuredLLM(HypothesesOut, system=SYSTEM_RESEARCHER)
_extract_prompt = StructuredLLM(Body, system=SYSTEM_EXTRACTOR)
GENERATOR_STATEMENTS = (
    "vitamin D supplementation prevents winter colds",
    "vitamin D has no meaningful effect on colds",
    "vitamin D helps only in vitamin-D-deficient individuals",
    "the evidence on vitamin D and colds is mixed and insufficient",
)
GENERATOR_MAX_HYPOTHESES = 4


async def generator(
    context: Context,
    question: Artifact[Question],
) -> list[Linked[Artifact[Hypothesis]]] | None:
    question_id = question.id
    if context.list_artifacts(Hypothesis):
        return None  # already generated
    question_text = question.data.text
    context.announce("Generating hypotheses...", kind="status")

    statements: list[str] = list(GENERATOR_STATEMENTS)
    used_demo_topic = True
    if question_text:
        body = await _hypotheses_prompt.call(
            context.resources.llm,
            user=(
                "Propose up to 4 concise, mutually exclusive candidate answers "
                "(hypotheses) for this question. Each is a short statement; "
                "some may deny the main claim.\n"
                f"Question: {question_text}"
            ),
        )
        candidates = [h.strip() for h in body.hypotheses if h.strip()] if body else []
        if candidates:
            statements = candidates[:GENERATOR_MAX_HYPOTHESES]
            used_demo_topic = False

    if used_demo_topic:
        # Honest disclosure (§59): without an LLM there is no way to turn
        # free text into hypotheses, so the lab falls back to its own
        # fixed demo topic instead of silently "investigating" something
        # unrelated to what was actually asked.
        context.announce(
            "No LLM configured — demoing with the lab's own fixed topic "
            "(vitamin D vs. colds) instead of analyzing your question.",
            kind="status",
        )

    hypotheses: list[Linked[Artifact[Hypothesis]]] = []
    for i, statement in enumerate(statements):
        hyp_id = f"hyp:{question_id}:{i}"
        hypotheses.append(
            Linked(
                Artifact(
                    Hypothesis(
                        question_id=question_id, statement=statement, status="open"
                    ),
                    id=hyp_id,
                ),
                links=(("answers", question_id),),
            )
        )
    return hypotheses


async def investigator(
    context: Context,
    hyp_art: Artifact[Hypothesis],
    question: Artifact[Question],
) -> list[Artifact[SourceRef] | Artifact[SearchDone] | Artifact[Hypothesis]] | None:
    hyp = hyp_art.data
    depth = question.data.depth
    marker = f"searched:{hyp_art.id}:{depth}"
    if any(a.id == marker for a in context.list_artifacts(SearchDone)):
        return None  # this round already searched (idempotent, §42)

    context.announce(
        f"Investigating «{hyp.statement[:40]}…»...",
        kind="status",
        hypothesis=hyp_art.id,
    )
    # A deepen round searches by the model-proposed clarifying questions if
    # any (otherwise the same pages would be re-found and re-read, §66).
    deep_queries = (
        (question.data.deepen_queries or {}).get(hyp_art.id) if depth > 0 else None
    )
    query = (
        "; ".join(deep_queries) + f" — {question.data.text}"
        if deep_queries
        else f"{hyp.statement}: {question.data.text}"
    )
    refs = await search_source_refs(
        context,
        query,
        owner_id=hyp_art.id,
        query_id=hyp.question_id,
        limit=SCOUT_LIMIT,
        extra_metadata={"hypothesis_id": hyp_art.id, "round": depth},
        on_start=lambda sid: context.announce(
            f"  «{sid}» searching...", kind="status", source=sid
        ),
        on_count=lambda sid, n: context.announce(
            f"  «{sid}» → {n} pages", kind="status", count=n, source=sid
        ),
    )
    results: list[Artifact[SourceRef] | Artifact[SearchDone] | Artifact[Hypothesis]] = [
        Artifact(
            SearchDone(
                hypothesis_id=hyp_art.id, round=depth, question_id=hyp.question_id
            ),
            id=marker,
        ),
        *[Artifact(ref, id=source_ref_id(ref, hyp_art.id)) for ref in refs],
    ]
    if hyp.status == "open":
        results.append(
            Artifact(
                hyp.model_copy(update={"status": "investigating"}),
                id=hyp_art.id,
            )
        )
    return results


async def resolver(
    context: Context,
    ref_art: Artifact[SourceRef],
) -> Linked[Artifact[TypedDoc]] | None:
    ref = ref_art.data
    source = context.resources.get_source(ref.source_id)
    if source is None:
        return None
    context.announce(f"Reading «{ref.locator}»...", kind="status", path=ref.locator)
    try:
        content = await source.resolve(ref)
    except Exception:  # noqa: BLE001 — an unreadable source is omitted
        return None
    doc = TypedDoc(
        question_id=ref.query_id,
        hypothesis_id=ref.metadata.get("hypothesis_id") or "",
        round=int(ref.metadata.get("round", 0)),
        source_id=ref.source_id,
        path=ref.locator,
        content=str(content),
        score=ref.score or 0.0,
    )
    return Linked(
        Artifact(doc, id=f"resolved:{ref_art.id}"),
        links=(("resolved_from", ref_art),),
    )


async def extract_evidence(
    context: Context,
    doc_art: Artifact[TypedDoc],
) -> Linked[Artifact[Evidence]]:
    doc = doc_art.data
    body = await _extract_prompt.call(
        context.resources.llm,
        user=f"Extract the key factual claims of this page:\n{doc.content}",
    )
    text = body.text.strip() if body else " ".join(doc.content.split())[:220]
    evidence_id = f"evidence:{doc_art.id}"
    evidence = Evidence(
        question_id=doc.question_id,
        hypothesis_id=doc.hypothesis_id,
        text=text,
        source=doc.path,
        score=doc.score,
    )
    links: list[LinkSpec] = [("extracted_from", doc_art)]
    # deterministic support/contradiction per hypothesis (§67, §36)
    for hyp_art in hypotheses_of(context, doc.question_id):
        if token_support(doc.content, hyp_art.data.statement) < 0.05:
            continue  # page does not address this hypothesis — coverage only
        same_stance = negatory(doc.content) == negatory(hyp_art.data.statement)
        links.append(("supports" if same_stance else "contradicts", hyp_art))
    return Linked(Artifact(evidence, id=evidence_id), links=links)


async def claim_builder(
    context: Context,
    ev_art: Artifact[Evidence],
) -> list[Linked[Artifact[Claim]]]:
    evidence = ev_art.data
    docs = context.related(ev_art.id, relation="extracted_from")
    doc_text = docs[0].data.content if docs else ""
    claims_out: list[Linked[Artifact[Claim]]] = []
    for i, sentence in enumerate(split_sentences(evidence.text)):
        support = token_support(sentence, doc_text)
        confidence = round(min(1.0, 0.3 + 0.7 * support), 2)
        status = (
            "verified"
            if support >= 0.6
            else ("weak" if support >= 0.35 else "unverified")
        )
        claim_id = f"claim:{ev_art.id}:{i}"
        claims_out.append(
            Linked(
                Artifact(
                    Claim(
                        question_id=evidence.question_id,
                        hypothesis_id=evidence.hypothesis_id,
                        text=sentence,
                        confidence=confidence,
                        status=status,
                    ),
                    id=claim_id,
                ),
                links=(("derived_from", ev_art),),
            )
        )
    return claims_out


async def cross_checker(
    context: Context,
    claim_art: Artifact[Claim],
) -> Linked[Artifact[Claim]] | None:
    claim = claim_art.data
    links: list[LinkSpec] = []
    for other in context.list_artifacts(Claim):
        if (
            other.id == claim_art.id
            or other.data.question_id != claim.question_id
            or other.data.hypothesis_id == claim.hypothesis_id
        ):
            continue
        if (
            token_support(claim.text, other.data.text) >= 0.3
            and negatory(claim.text) != negatory(other.data.text)
            and not ctx_has_relation(context, claim_art.id, other.id)
        ):
            links.append(("contradicted_by", other))
    if not links:
        return None
    return Linked(Artifact(claim, id=claim_art.id), links=tuple(links))


def ctx_has_relation(context: Context, source_id: str, target_id: str) -> bool:
    return any(
        rel.target_id == target_id
        for rel in context.relations(source_id=source_id, relation="contradicted_by")
    )


__all__ = [
    "claim_builder",
    "cross_checker",
    "extract_evidence",
    "generator",
    "investigator",
    "resolver",
]
