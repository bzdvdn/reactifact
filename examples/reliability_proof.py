"""Three runnable reliability proofs for Reactifact — no API key.

    .venv/bin/python -m examples.reliability_proof

1. Provenance + deterministic replay: the answer links to its decision and a
   second run produces the same `context_sha256`.
2. Crash after an effect: a settled business-key ledger intent skips the
   external call when the outbox action is redelivered.
3. Trace -> regression scenario: a recorded trace becomes a redacted
   `TraceScenario` that verifies a fresh run.
"""

from __future__ import annotations

import asyncio
from typing import Any

from pydantic import BaseModel
from reactifact import (
    SUPPORTED_BY,
    Artifact,
    Context,
    Flow,
    Linked,
    Outbox,
    RuntimeResources,
)
from reactifact.audit import build_report, context_hash
from reactifact.recipes import EffectLedger, LedgerOutboxDispatcher
from reactifact.testing import ScenarioLab, scenario_from_trace


# 1. Provenance + deterministic replay --------------------------------------
class Question(BaseModel):
    text: str


class Decision(BaseModel):
    order_id: str
    verdict: str


class Answer(BaseModel):
    text: str


def decide(question: Question) -> Artifact[Decision]:
    order_id = question.text.split()[-1]
    return Artifact(
        Decision(
            order_id=order_id,
            verdict="approve" if "refund" in question.text.lower() else "escalate",
        ),
        id="decision:1",
    )


def reply(decision: Artifact[Decision]) -> Linked[Artifact[Answer]]:
    return Linked(
        Artifact(
            Answer(text=f"{decision.data.verdict} {decision.data.order_id}"),
            id="answer:1",
        ),
        links=[(SUPPORTED_BY, decision)],
    )


provenance_flow = Flow("provenance-proof")
_provenance_question = provenance_flow.input(Question)
_provenance_decision = provenance_flow.node(
    decide,
    inputs={"question": _provenance_question},
    name="decide",
    provenance=None,
)
_provenance_answer = provenance_flow.node(
    reply,
    inputs={"decision": _provenance_decision},
    name="reply",
    provenance=None,
)
provenance_flow.output(_provenance_answer)


async def prove_provenance() -> dict[str, Any]:
    seed = Artifact(Question(text="refund ORD-1042"), id="question:1")
    first = await provenance_flow.arun(seed)
    second = await provenance_flow.arun(seed)
    answer = first.latest(Answer)
    assert answer is not None
    decision = first.context.related(answer.id, SUPPORTED_BY)
    assert decision and isinstance(decision[0].data, Decision)
    first_hash = context_hash(first.context)
    second_hash = context_hash(second.context)
    assert first_hash == second_hash
    report = build_report(first.context, answer)
    assert report.context_sha256 == first_hash
    return {
        "answer": answer.data.text,
        "why": f"Answer -> supported_by -> {decision[0].data.verdict}",
        "context_sha256": first_hash,
        "reproducible": first_hash == second_hash,
        "report_matches": report.context_sha256 == first_hash,
    }


# 2. Outbox redelivery skips a settled effect -------------------------------
class Order(BaseModel):
    order_id: str
    amount: float


class RefundRequest(BaseModel):
    order_id: str
    amount: float


class Receipt(BaseModel):
    order_id: str


async def request_refund(
    order: Artifact[Order],
) -> tuple[Artifact[Receipt], Outbox[RefundRequest]]:
    oid = order.data.order_id
    return (
        Artifact(
            Receipt(order_id=oid),
            id=f"receipt:{oid}",
        ),
        Outbox(
            RefundRequest(order_id=oid, amount=order.data.amount),
            kind="refund",
            idempotency_key=f"refund:{oid}",
        ),
    )


outbox_flow = Flow("outbox-proof")
_outbox_order = outbox_flow.input(Order)
outbox_flow.output(
    outbox_flow.node(
        request_refund,
        inputs={"order": _outbox_order},
        name="request_refund",
    )
)


async def prove_redelivery() -> dict[str, Any]:
    calls: list[str] = []

    async def execute(context: Context, action: Artifact[Any]) -> None:
        calls.append(str(action.data.idempotency_key))

    ledger = EffectLedger(":memory:")
    try:
        # Simulate a crash after the provider succeeded and the ledger settled,
        # but before the outbox action was marked dispatched.
        ledger.reserve_intent(
            "ORD-7003", kind="refund", payload={"order_id": "ORD-7003"}
        )
        attempt = ledger.start_attempt("ORD-7003", kind="refund")
        ledger.finish_attempt(attempt.attempt_id, status="succeeded")
        ledger.settle_intent("ORD-7003", kind="refund", status="succeeded")

        context = Context(resources=RuntimeResources())
        context.create(
            Order(order_id="ORD-7003", amount=89.0),
            id="order:ORD-7003",
        )
        dispatcher = LedgerOutboxDispatcher(ledger, execute)
        app = outbox_flow.compile(validate=False)
        await app.runtime(context, dispatcher=dispatcher).arun()
        action = context.get("action:refund:ORD-7003")
        intent = ledger.get_intent("ORD-7003")
        assert action is not None and intent is not None
        assert action.data.status == "dispatched"
        assert calls == []
        return {
            "action_status": action.data.status,
            "intent_status": intent.status.value,
            "external_calls": len(calls),
            "ledger_attempts": len(ledger.attempts("ORD-7003")),
        }
    finally:
        ledger.close()


# 3. Trace -> redacted regression scenario ----------------------------------
class PromptInput(BaseModel):
    text: str
    token: str


class PromptOutput(BaseModel):
    text: str


def echo(prompt: PromptInput) -> PromptOutput:
    return PromptOutput(text=prompt.text.upper())


scenario_flow = Flow("scenario-proof")
_scenario_input = scenario_flow.input(PromptInput)
scenario_flow.output(
    scenario_flow.node(
        echo,
        inputs={"prompt": _scenario_input},
        name="echo",
        provenance=None,
    )
)


async def prove_scenario() -> dict[str, Any]:
    app = scenario_flow.compile(validate=False)
    lab = ScenarioLab(app)
    result = await lab.run(PromptInput(text="hello", token="secret-token"))
    assert result.trace is not None
    scenario = scenario_from_trace(
        result.trace,
        include_seed_types=("PromptInput",),
        redact_fields=("token",),
        max_string_chars=64,
    )
    verified = await scenario.verify(ScenarioLab(app))
    assert verified.trace is not None
    seed = scenario.seeds[0]["data"]
    return {
        "redacted_token": seed.get("token"),
        "written_types": scenario.written_types,
        "verified_answer": verified.artifacts(PromptOutput).exists().text,
        "verified": verified.trace is not None,
    }


async def run_reliability_proof() -> dict[str, Any]:
    return {
        "provenance": await prove_provenance(),
        "redelivery": await prove_redelivery(),
        "scenario": await prove_scenario(),
    }


async def main() -> None:
    report = await run_reliability_proof()
    provenance = report["provenance"]
    redelivery = report["redelivery"]
    scenario = report["scenario"]

    print("reactifact — reliability proofs (offline, no API key)\n")
    print("1. provenance + deterministic replay")
    print(f"   answer:         {provenance['answer']}")
    print(f"   why:            {provenance['why']}")
    print(f"   context sha256: {provenance['context_sha256']}")
    print(f"   second run:     same hash ({provenance['reproducible']})")
    print(
        "   [confirmed] the answer is linked to its inputs and replays to the same state.\n"
    )

    print("2. crash after an effect -> redelivery")
    print(
        f"   action={redelivery['action_status']} "
        f"intent={redelivery['intent_status']} "
        f"external_calls={redelivery['external_calls']} "
        f"ledger_attempts={redelivery['ledger_attempts']}"
    )
    print("   [confirmed] a settled ledger intent skips the repeated external call.\n")

    print("3. trace -> redacted regression scenario")
    print(f"   redacted token: {scenario['redacted_token']}")
    print(f"   written types:  {', '.join(scenario['written_types'])}")
    print(f"   verified run:   {scenario['verified_answer']} ({scenario['verified']})")
    print("   [confirmed] a recorded trace becomes a rerunnable, redacted scenario.")


if __name__ == "__main__":
    asyncio.run(main())
