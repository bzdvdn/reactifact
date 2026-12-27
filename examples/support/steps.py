"""Steps for the support pipeline — the whole domain logic, no graph wiring.

`lookup_order` and `retrieve_policy` both react to `Question`; `decide` waits
for both via a `Join`; `ask_or_answer` either replies or asks a manager; the
approval recipe turns the answer into `ApprovalDecision`; `finalize` closes the
reply. The model never computes the refund.
"""

from __future__ import annotations

import re
from collections import Counter
from datetime import UTC, datetime
from typing import Any

from reactifact import (
    CALCULATED_FROM,
    DERIVED_FROM,
    SUPPORTED_BY,
    Artifact,
    Context,
    Linked,
    PendingQuestion,
    Progress,
    tool,
)
from reactifact.audit import (
    CANONICALIZATION_VERSION,
    HASH_ALGORITHM,
    data_hash,
)
from reactifact.interrupt import QuestionKind
from reactifact.legacy.canonical_json_v1 import (
    CANONICALIZATION_VERSION as LEGACY_APPROVAL_CANONICALIZATION,
)
from reactifact.providers import LLMProvider
from reactifact.recipes import (
    APPROVAL_KINDS,
    ApprovalDecision,
    ApprovalReasonCode,
    ApprovalState,
)
from reactifact.tools import ToolOutput, execute_tool

from examples.support.models import Decision, Order, Policy, Question, Reply
from examples.support.services import OrderRepository, PolicyBook, RefundLedger

CURRENCY_SYMBOLS = {"USD": "$", "EUR": "€", "GBP": "£"}
#: Literal numeric/currency tokens as the formatter wrote them (no digit or
#: separator normalisation): "$89.00", "CHF 89.00", "1,000", "1.000".
_NUMBER_TOKEN_RE = re.compile(
    r"(?:(?:[A-Z]{3}\s*)?[$€£]\s*|[A-Z]{3}\s+)?\d[\d,]*(?:\.\d+)?"
)


def _literal_number_tokens(text: str) -> Counter[str]:
    return Counter(_NUMBER_TOKEN_RE.findall(text))


def money(amount: float, currency: str = "USD") -> str:
    return f"{CURRENCY_SYMBOLS.get(currency, currency + ' ')}{amount:,.2f}"


def refund_key(order_id: str) -> str:
    """Idempotency key for the external refund: the business order id.

    Never derive it from a question/artifact id, and do not include a policy
    version: the same order must refund once even if policy changes. A policy
    bump stays in Decision/audit hash (and the approval binding), not in the
    uniqueness key.
    """
    return f"refund:{order_id}"


@tool
async def fetch_order(order_id: str, orders: OrderRepository) -> ToolOutput:
    """Fetch one order from the CRM; returns a typed `Order` payload."""
    order = orders.get(order_id)
    if order is None:
        return ToolOutput(
            text=f"Order {order_id} not found",
            error="not_found",
        )
    return ToolOutput(
        data=order.model_dump(mode="json"),
        text=f"{order.order_id}: {order.item} — {money(order.total, order.currency)}",
    )


async def lookup_order(
    question: Artifact[Question],
    progress: Progress,
) -> Linked[Artifact[Order]] | Artifact[Reply] | None:
    """Resolve the order id from the question, or terminate with a clear reply."""
    progress("Looking up the order…")
    order_id = question.data.order_id or OrderRepository.order_id_in(question.data.text)
    if not order_id:
        return Artifact(
            Reply(
                order_id="",
                query_id=question.id,
                text=(
                    "I can help with a refund, but I need an order id "
                    "(for example ORD-1042)."
                ),
            ),
            id=f"reply:missing-order:{question.id}",
        )
    output = await execute_tool(fetch_order, {"order_id": order_id})
    if not output.ok:
        return Artifact(
            Reply(
                order_id=order_id,
                query_id=question.id,
                text=(
                    f"I couldn't find order {order_id}. "
                    "Please check the id and try again."
                ),
            ),
            id=f"reply:not-found:{question.id}",
        )
    order = Order(**output.data)
    order.query_id = question.id
    return Linked(
        Artifact(order, id=f"order:{order.order_id}"),
        links=[(DERIVED_FROM, question)],
    )


async def retrieve_policy(
    question: Artifact[Question],
    policies: PolicyBook,
    progress: Progress,
) -> Linked[Artifact[Policy]] | None:
    """Retrieve the policy sections for this question; runs in parallel with order lookup."""
    progress("Searching the refund policy…")
    order_id = question.data.order_id or OrderRepository.order_id_in(question.data.text)
    policy = await policies.lookup(
        question.data.text,
        order_id=order_id,
        query_id=question.id,
    )
    return Linked(
        Artifact(policy, id=f"policy:{order_id or question.id}"),
        links=[(DERIVED_FROM, question)],
    )


async def decide(
    order: Artifact[Order],
    policy: Artifact[Policy],
    context: Context,
    progress: Progress,
) -> Linked[Artifact[Decision]] | None:
    """Deterministic refund arithmetic and policy gate."""
    # A Join is an AND across types, so it may wake once per arriving artifact.
    # The first pass commits the Decision; the second is a no-op, not a retry.
    if any(
        item.data.order_id == order.data.order_id
        for item in context.list_artifacts(Decision)
    ):
        return None
    progress("Checking the refund window…")
    data = order.data
    rules = policy.data
    if data.status != "delivered":
        return Linked(
            Artifact(
                Decision(
                    order_id=data.order_id,
                    query_id=data.query_id,
                    approved=False,
                    needs_approval=False,
                    amount=0.0,
                    currency=data.currency,
                    reason=(
                        f"Order {data.order_id} is {data.status.replace('_', ' ')}, "
                        "so it is not ready for a refund yet."
                    ),
                    window_days=rules.window_days,
                    auto_refund_limit=rules.auto_refund_limit,
                    policy_version=rules.policy_version,
                    refund_key=refund_key(data.order_id),
                ),
                id=f"decision:{data.order_id}",
            ),
            links=[(CALCULATED_FROM, order), (CALCULATED_FROM, policy)],
        )
    if data.days_since_delivery > rules.window_days:
        return Linked(
            Artifact(
                Decision(
                    order_id=data.order_id,
                    query_id=data.query_id,
                    approved=False,
                    needs_approval=False,
                    amount=0.0,
                    currency=data.currency,
                    reason=(
                        f"Order {data.order_id} was delivered "
                        f"{data.days_since_delivery} days ago, outside the "
                        f"{rules.window_days}-day refund window."
                    ),
                    window_days=rules.window_days,
                    auto_refund_limit=rules.auto_refund_limit,
                    policy_version=rules.policy_version,
                    refund_key=refund_key(data.order_id),
                ),
                id=f"decision:{data.order_id}",
            ),
            links=[(CALCULATED_FROM, order), (CALCULATED_FROM, policy)],
        )
    needs_approval = data.total > rules.auto_refund_limit
    progress("Calculating the refund…")
    return Linked(
        Artifact(
            Decision(
                order_id=data.order_id,
                query_id=data.query_id,
                approved=not needs_approval,
                needs_approval=needs_approval,
                amount=data.total,
                currency=data.currency,
                reason=(
                    f"The order is inside the {rules.window_days}-day window; "
                    f"the refund is {money(data.total, data.currency)}."
                    if not needs_approval
                    else (
                        f"{money(data.total, data.currency)} exceeds the "
                        f"{money(rules.auto_refund_limit, data.currency)} "
                        "auto-approval limit."
                    )
                ),
                window_days=rules.window_days,
                auto_refund_limit=rules.auto_refund_limit,
                policy_version=rules.policy_version,
                refund_key=refund_key(data.order_id),
            ),
            id=f"decision:{data.order_id}",
        ),
        links=[(CALCULATED_FROM, order), (CALCULATED_FROM, policy)],
    )


def _deterministic_reply(
    decision: Decision,
    order: Order,
    policy: Policy,
    *,
    manager_decision: ApprovalDecision | None = None,
) -> str:
    amount = money(decision.amount, decision.currency)
    if manager_decision is not None and decision.needs_approval:
        if manager_decision.allows():
            return (
                f"A manager approved your {amount} refund for order "
                f"{decision.order_id} ({order.item}). It will be returned to your "
                "original payment method in 3–5 business days. "
                f"Policy: {', '.join(policy.citations) or 'refund policy'}."
            )
        return (
            f"A manager reviewed the request for order {decision.order_id} and "
            f"did not approve the {amount} refund. "
            f"Reason: {manager_decision.reason or 'no reason recorded'}."
        )
    if not decision.approved:
        return f"{decision.reason} If you think this is a mistake, I can ask a manager to review it."
    return (
        f"Your {amount} refund for order {decision.order_id} ({order.item}) is "
        "approved. It will be returned to your original payment method in "
        f"3–5 business days. Policy: {', '.join(policy.citations) or 'refund policy'}."
    )


async def _compose(
    llm: LLMProvider | None,
    decision: Decision,
    order: Order,
    policy: Policy,
    *,
    manager_decision: ApprovalDecision | None = None,
) -> str:
    """The model may phrase the reply; the code owns the facts.

    We only accept an LLM reply if it keeps the order id and exact amount; a
    missing provider, an error, or a dropped fact falls back to the deterministic
    text. The amount is never taken from the model.
    """
    base = _deterministic_reply(
        decision, order, policy, manager_decision=manager_decision
    )
    if llm is None:
        return base
    try:
        text = await llm.reply(
            system=(
                "You are a concise, warm support agent. Rephrase the verified "
                "answer. Do not invent numbers, dates, or policy terms. Keep the "
                "exact order id and amount."
            ),
            user=base,
        )
    except Exception:
        return base
    if not text:
        return base
    required = [decision.order_id, money(decision.amount, decision.currency)]
    if not all(token in text for token in required):
        return base
    # Compare against the formatter's own literal tokens with exact
    # multiplicity/length. This rejects extra/reformatted numbers ("$1,000",
    # "€89.00"), repeated units ("$89.00 … $89.00"), and bare duplicates, while
    # keeping locale/separator semantics in the single formatter.
    if _literal_number_tokens(text) != _literal_number_tokens(base):
        return base
    return text


async def ask_or_answer(
    decision: Artifact[Decision],
    order: Artifact[Order],
    policy: Artifact[Policy],
    progress: Progress,
    llm: LLMProvider | None = None,
    ledger: RefundLedger | None = None,
) -> Artifact[PendingQuestion] | Linked[Artifact[Reply]] | None:
    """Reply automatically, or ask a manager when the amount needs approval."""
    data = decision.data
    if data.needs_approval:
        progress("Waiting for manager approval…")
        amount = money(data.amount, data.currency)
        return Artifact(
            PendingQuestion(
                question=(
                    f"A {amount} refund for order {data.order_id} ({order.data.item}) "
                    f"exceeds the {money(data.auto_refund_limit, data.currency)} "
                    "auto-approval limit. Manager approval is required — "
                    "do you approve it?"
                ),
                kind=QuestionKind.APPROVAL,
                notes={
                    "order_id": data.order_id,
                    "amount": data.amount,
                    "currency": data.currency,
                    "decision_id": decision.id,
                    "decision_hash": data_hash(data),
                    "decision_hash_algorithm": HASH_ALGORITHM,
                    "decision_hash_canonicalization": CANONICALIZATION_VERSION,
                    "policy_version": data.policy_version,
                    "refund_key": data.refund_key,
                    "ttl_seconds": policy.data.approval_ttl_seconds,
                    "citations": list(policy.data.citations),
                },
            ),
            id=f"approval:{decision.id}",
        )
    if ledger is not None and data.approved:
        ledger.reserve(data)
    progress("Composing the reply…")
    text = await _compose(llm, data, order.data, policy.data)
    return Linked(
        Artifact(
            Reply(
                order_id=data.order_id,
                query_id=data.query_id,
                text=text,
                amount=data.amount,
                currency=data.currency,
                approved=data.approved,
                needs_approval=False,
                citations=list(policy.data.citations),
            ),
            id=f"reply:{decision.id}",
        ),
        links=[(SUPPORTED_BY, decision), (SUPPORTED_BY, policy)],
    )


def _approval_problem(
    question: Artifact[Any],
    decision: Artifact[Decision],
    *,
    now: datetime | None = None,
) -> tuple[ApprovalState | None, str, str, ApprovalReasonCode | None]:
    """Return ``(state, problem, verified_with_canonicalization, reason_code)``.

    `reason_code` is set exactly when `state` is `UNVERIFIABLE`, so every
    unverifiable approval carries a stable machine-readable token beside the
    human sentence.
    """
    data = question.data
    if not isinstance(data, PendingQuestion) or not data.answered:
        return (
            ApprovalState.STALE,
            "the approval question is no longer available",
            "",
            None,
        )
    notes = data.notes
    decision_id = str(notes.get("decision_id") or "")
    if not decision_id:
        return (
            ApprovalState.UNVERIFIABLE,
            "the approval is missing its decision binding; please re-ask or drain it",
            "",
            ApprovalReasonCode.MISSING_DECISION_BINDING,
        )
    if decision_id != decision.id:
        return (
            ApprovalState.STALE,
            "this approval was issued for a different decision",
            "",
            None,
        )
    recorded_hash = str(notes.get("decision_hash") or "")
    if not recorded_hash:
        return (
            ApprovalState.UNVERIFIABLE,
            "the approval is missing its decision hash; please re-ask or drain it",
            "",
            ApprovalReasonCode.MISSING_HASH,
        )
    algorithm = str(notes.get("decision_hash_algorithm") or "")
    canonicalization = str(notes.get("decision_hash_canonicalization") or "")
    legacy = not algorithm and not canonicalization
    if legacy:
        # Pre-0.46 questions had no hash tags; verify with the frozen legacy
        # canonicaliser and surface a distinct LEGACY state instead of mass
        # STALE after an upgrade.
        canonicalization = LEGACY_APPROVAL_CANONICALIZATION
    else:
        if not algorithm:
            return (
                ApprovalState.UNVERIFIABLE,
                "the approval is missing its hash algorithm; please re-ask or drain it",
                "",
                ApprovalReasonCode.MISSING_HASH_ALGORITHM,
            )
        if algorithm != HASH_ALGORITHM:
            return (
                ApprovalState.UNVERIFIABLE,
                "the approval was bound to a different hash algorithm; "
                "please re-ask or drain it",
                "",
                ApprovalReasonCode.UNSUPPORTED_HASH_ALGORITHM,
            )
        if not canonicalization:
            return (
                ApprovalState.UNVERIFIABLE,
                "the approval is missing its hash canonicalization; "
                "please re-ask or drain it",
                "",
                ApprovalReasonCode.MISSING_CANONICALIZATION,
            )
    try:
        expected_hash = data_hash(
            decision.data,
            canonicalization=canonicalization,
        )
    except ValueError:
        return (
            ApprovalState.UNVERIFIABLE,
            "the approval was bound to an unsupported hash canonicalization; "
            "please re-ask or drain it",
            "",
            ApprovalReasonCode.UNSUPPORTED_CANONICALIZATION,
        )
    if recorded_hash != expected_hash:
        return (
            ApprovalState.STALE,
            "the refund decision changed while waiting for approval; "
            "please confirm the updated amount",
            canonicalization,
            None,
        )
    raw_ttl = notes.get("ttl_seconds")
    if isinstance(raw_ttl, (int, float)) and raw_ttl > 0:
        current = now or datetime.now(UTC)
        created = question.created_at
        if current.tzinfo is None:
            current = current.replace(tzinfo=UTC)
        if created.tzinfo is None:
            created = created.replace(tzinfo=UTC)
        if (current - created).total_seconds() > float(raw_ttl):
            return (
                ApprovalState.EXPIRED,
                "the approval request expired; please start a new refund request",
                canonicalization,
                None,
            )
    return (ApprovalState.LEGACY if legacy else None), "", canonicalization, None


def approval_state(
    question: Artifact[Any],
    decision: Artifact[Decision],
    *,
    now: datetime | None = None,
) -> ApprovalState | None:
    """Why an approval is not a normal current-scheme approval.

    Returns `STALE`/`EXPIRED` when it cannot be applied, `UNVERIFIABLE` when
    binding/hash metadata is missing or uses an unsupported verifier, `LEGACY`
    when a pre-0.46 untagged binding verifies under the frozen legacy
    canonicalizer, and `None` for a valid current-scheme approval.
    """
    return _approval_problem(question, decision, now=now)[0]


def approval_rejection(
    question: Artifact[Any],
    decision: Artifact[Decision],
    *,
    now: datetime | None = None,
) -> str:
    """Why a human approval may not be applied to `decision` ("" if valid).

    An approval is bound to the exact `Decision` content (hash), not just the
    pending question id; a changed order/amount or an expired request cannot be
    approved by a stale "yes".
    """
    return _approval_problem(question, decision, now=now)[1]


def approval_reason_code(
    question: Artifact[Any],
    decision: Artifact[Decision],
    *,
    now: datetime | None = None,
) -> ApprovalReasonCode | None:
    """The stable reason code for an `UNVERIFIABLE` approval (`None` otherwise)."""
    return _approval_problem(question, decision, now=now)[3]


def pending_approval_state(
    context: Context,
    *,
    now: datetime | None = None,
) -> ApprovalState | None:
    """Check a still-unanswered approval question before `finalize` runs.

    Reuses the same binding/hash/TTL rules as `_approval_problem` by probing the
    pending question as if it were answered. Returns `STALE` when the bound
    decision changed, `EXPIRED` past its TTL, `UNVERIFIABLE` when metadata is
    missing/unsupported, and `None` while it is still a valid pending question.
    """
    for question in context.pending_questions():
        data = question.data
        if (
            not isinstance(data, PendingQuestion)
            or data.kind not in APPROVAL_KINDS
            or data.answered
        ):
            continue
        decision_id = str(data.notes.get("decision_id") or "")
        decision = context.get(decision_id) if decision_id else None
        if decision is None:
            return ApprovalState.STALE if decision_id else ApprovalState.UNVERIFIABLE
        probe = Artifact(
            data.model_copy(update={"answered": True}),
            id=question.id,
            created_at=question.created_at,
        )
        state = _approval_problem(probe, decision, now=now)[0]
        if state in (
            ApprovalState.STALE,
            ApprovalState.EXPIRED,
            ApprovalState.UNVERIFIABLE,
        ):
            return state
        return None
    return None


async def finalize(
    answer: Artifact[ApprovalDecision],
    decision: Artifact[Decision],
    order: Artifact[Order],
    policy: Artifact[Policy],
    context: Context,
    progress: Progress,
    llm: LLMProvider | None = None,
    ledger: RefundLedger | None = None,
) -> Linked[Artifact[Reply]] | None:
    """Turn a manager's answer into the final reply, with the decision recorded."""
    question = context.get(answer.data.question_id)
    reason_code: ApprovalReasonCode | None = None
    if question is None:
        state: ApprovalState | None = ApprovalState.STALE
        problem = "the approval question is no longer available"
        verified_with = ""
    else:
        state, problem, verified_with, reason_code = _approval_problem(
            question, decision
        )
    if problem:
        progress("The approval no longer matches the decision…")
        prefix = (
            "I couldn't verify that approval"
            if state is ApprovalState.UNVERIFIABLE
            else "I couldn't apply that approval"
        )
        return Linked(
            Artifact(
                Reply(
                    order_id=decision.data.order_id,
                    query_id=decision.data.query_id,
                    text=f"{prefix}: {problem}.",
                    amount=decision.data.amount,
                    currency=decision.data.currency,
                    approved=False,
                    needs_approval=False,
                    citations=list(policy.data.citations),
                    escalated=True,
                    approval_state=state,
                    approval_reason_code=reason_code,
                    approval_hash_canonicalization=verified_with,
                ),
                id=f"reply:invalid-approval:{decision.id}",
            ),
            links=[(SUPPORTED_BY, decision), (SUPPORTED_BY, answer)],
        )
    progress(
        "Finalizing the approved refund…"
        if answer.data.allows()
        else "Recording the decision…"
    )
    approved = answer.data.allows()
    if ledger is not None and approved:
        ledger.reserve(decision.data)
    text = await _compose(
        llm,
        decision.data,
        order.data,
        policy.data,
        manager_decision=answer.data,
    )
    return Linked(
        Artifact(
            Reply(
                order_id=decision.data.order_id,
                query_id=decision.data.query_id,
                text=text,
                amount=decision.data.amount,
                currency=decision.data.currency,
                approved=approved,
                needs_approval=False,
                citations=list(policy.data.citations),
                escalated=True,
                approval_state=state
                or (ApprovalState.APPROVED if approved else ApprovalState.REJECTED),
                approval_hash_canonicalization=verified_with,
            ),
            id=f"reply:{decision.id}",
        ),
        links=[(SUPPORTED_BY, decision), (SUPPORTED_BY, answer)],
    )


__all__ = [
    "approval_reason_code",
    "approval_rejection",
    "approval_state",
    "ask_or_answer",
    "decide",
    "finalize",
    "lookup_order",
    "money",
    "pending_approval_state",
    "refund_key",
    "retrieve_policy",
]
