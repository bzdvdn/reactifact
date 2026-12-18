"""Turn status machine and the final answer projection."""

from __future__ import annotations

import logging

from reactifact import Artifact, Context, Linked, Updated
from reactifact.flow.types import LinkSpec
from reactifact.recipes import match_skills
from reactifact.sources import SourceRef
from reactifact.structured import structured_llm

from ..models import (
    Answer,
    AnswerBody,
    Calculation,
    Claim,
    Evidence,
    ResearchTurn,
    SearchDone,
    Spreadsheet,
    TypedDoc,
)
from .common import FALLBACK_TOPN, conversation_text

logger = logging.getLogger(__name__)


def _log_llm_outage(reason: str, exc: BaseException | None) -> None:
    """Only a provider failure is worth an alert; offline/parse errors are not."""
    if reason == "provider_error":
        logger.warning("BuildAnswer: LLM provider call failed: %r", exc)


async def evaluate_turn(
    context: Context,
    turn_art: Artifact[ResearchTurn],
    refs: list[Artifact[SourceRef]],
    docs: list[Artifact[TypedDoc]],
    evidences: list[Artifact[Evidence]],
    claims: list[Artifact[Claim]],
    spreadsheets: list[Artifact[Spreadsheet]],
    calculations: list[Artifact[Calculation]],
    searches: list[Artifact[SearchDone]],
    answers: list[Artifact[Answer]],
) -> Updated[ResearchTurn] | None:
    """Deterministic turn status machine (§24, §69)."""
    del docs, claims, spreadsheets  # typed trigger/read inputs, not status signals
    turn = turn_art.data
    old_status = turn.status
    if old_status in {"answered", "insufficient"}:
        return None
    if answers:
        new_status = "answered"
    elif refs and (evidences or calculations):
        new_status = "answerable"
    elif searches and not refs:
        new_status = "insufficient"
    else:
        return None
    if new_status == old_status:
        return None
    context.announce(
        f"Research status: {old_status} → {new_status}",
        kind="status",
        query_id=turn.query_id,
    )
    return Updated(
        turn.model_copy(update={"status": new_status}),
        id=turn_art.id,
    )


async def build_answer(
    context: Context,
    turn: ResearchTurn,
    evidences: list[Artifact[Evidence]],
    claims: list[Artifact[Claim]],
    calculations: list[Artifact[Calculation]],
    spreadsheets: list[Artifact[Spreadsheet]],
) -> Linked[Artifact[Answer]] | None:
    """Projection of all the query's evidence into an answer (§17, §34)."""
    query_id = turn.query_id
    if not evidences and not calculations:
        return None

    context.announce(
        f"Assembling the answer from {len(evidences)} facts and "
        f"{len(calculations)} calculation(s)...",
        kind="status",
        count=len(evidences) + len(calculations),
    )
    source_by_evidence = {evidence.id: evidence.data.source for evidence in evidences}
    materials: list[tuple[str, str]] = []
    if claims:
        claims.sort(key=lambda claim: claim.data.confidence, reverse=True)
        for claim in claims:
            linked = context.related(claim.id, relation="derived_from")
            source = source_by_evidence.get(linked[0].id) if linked else "?"
            status = "conflict" if claim.data.conflict else claim.data.status
            meta = f"{source} [conf {claim.data.confidence:g}, {status}]"
            materials.append((meta, claim.data.text))
    else:
        evidences.sort(key=lambda evidence: evidence.data.score, reverse=True)
        materials.extend(
            (
                f"{evidence.data.source} [score {evidence.data.score:g}]",
                evidence.data.text,
            )
            for evidence in evidences
        )
    for calc in calculations:
        materials.append(("calc", f"{calc.data.description} = {calc.data.value}"))

    conflicts = [claim for claim in claims if claim.data.conflict]
    material_lines = "\n".join(f"- {meta}: {text}" for meta, text in materials)
    if conflicts and claims:
        material_lines += (
            f"\n\n⚠ Contradictions found between claims (n={len(conflicts)})."
        )
    question = turn.text
    conversation = conversation_text(context, query_id)
    prompt = "Assemble a coherent answer to the question based on the facts."
    if calculations:
        skills = context.resources.get("skills") or []
        situation = (
            "reporting an answer backed by a number computed from structured "
            "storage (a spreadsheet/CSV table)"
        )
        for skill in match_skills(skills, situation):
            prompt += f"\n\nInstruction ({skill.name}): {skill.body}"
    if conversation:
        prompt += f"\n\n{conversation}"
    prompt += f"\nQuestion: {question}\nFacts:\n{material_lines}"
    body = await structured_llm(
        context.resources.llm,
        schema=AnswerBody,
        user=prompt,
        on_error=_log_llm_outage,
    )
    sources = [evidence.data.source for evidence in evidences] + [
        f"{calc.data.source_id}:{calc.data.path}" for calc in spreadsheets
    ]
    if body is not None:
        text = body.text.strip()
    else:
        parts: list[str] = []
        top = materials[:FALLBACK_TOPN]
        for meta, material in top:
            if meta == "calc" or meta.startswith("calc"):
                parts.append(f"• Calc: {material}")
            else:
                parts.append(f"• {meta}: {material}")
        calc_note = (
            (
                "\n\nAlso: "
                + "; ".join(
                    f"{calc.data.description} = {calc.data.value}"
                    for calc in calculations
                )
            )
            if calculations
            else ""
        )
        text = (
            "Failed to assemble a coherent answer. "
            "Here are the most relevant documentation fragments and calculations:"
            "\n\n" + "\n\n".join(parts) + calc_note
        )
    context.announce(
        f"Done: {len(sources)} sources",
        kind="status",
        done=True,
        sources=sources,
    )
    answer_id = f"answer:{query_id}"
    links: list[LinkSpec] = [("supported_by", artifact) for artifact in evidences]
    links.extend(("supported_by", artifact) for artifact in calculations)
    return Linked(
        Artifact(
            Answer(query_id=query_id, text=text, sources=sources),
            id=answer_id,
        ),
        links=tuple(links),
    )


__all__ = ["build_answer", "evaluate_turn"]
