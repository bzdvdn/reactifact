"""Seed a quarantined refund decision for the support review surfaces.

This is a focused companion to the refund walkthrough: `QUARANTINE` commits an
unsupported-currency `Decision` with an owner-tagged `QuarantineMarker`, a
`quarantine_policy="skip"` consumer does not run on it, and the marker lands in
the trace-store review queue served by the support web app and CLI.

Run:  .venv/bin/python -m examples.support.quarantine
Then: .venv/bin/python -m examples.support.web  # /hitl?tab=quarantine
      or: reactifact quarantine examples/support/.reactifact/traces.db
"""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from reactifact import (
    Artifact,
    Expectation,
    ExpectationAction,
    ExpectationOp,
    Flow,
    quarantine_queue_entries,
)
from reactifact.tracing import TraceStore

from examples.support.models import Decision, Question, Reply

ROOT = Path(__file__).resolve().parent
TRACE_PATH = ROOT / ".reactifact" / "traces.db"

QUARANTINE_EXPECTATIONS = (
    Expectation(
        id="refund-supported-currency",
        description="unsupported refund currencies need payment-team review",
        artifact_type=Decision,
        field="currency",
        op=ExpectationOp.IN,
        value=["USD", "EUR", "GBP"],
        message="refund currency must be USD, EUR or GBP",
        owner="team:payments",
    ),
)


def _review_decision(question: Artifact[Question]) -> Decision:
    order_id = question.data.order_id or "ORD-2087"
    return Decision(
        order_id=order_id,
        query_id=question.id,
        approved=False,
        needs_approval=False,
        amount=349.0,
        currency="JPY",
        reason="unsupported currency needs payment-team review",
        window_days=30,
        auto_refund_limit=100.0,
        policy_version="demo",
        refund_key=f"refund:{order_id}",
    )


def _reply(decision: Decision) -> Reply:
    return Reply(
        order_id=decision.order_id,
        query_id=decision.query_id,
        text=f"Refund for {decision.order_id} requires manual payment review.",
        amount=decision.amount,
        currency=decision.currency,
    )


def build_flow() -> Flow:
    flow = Flow("support-quarantine")
    question = flow.input(Question)
    decision = flow.node(
        _review_decision,
        inputs={"question": question},
        name="review-decision",
        expectations=QUARANTINE_EXPECTATIONS,
        on_expectation_violation=ExpectationAction.QUARANTINE,
        provenance=None,
    )
    reply = flow.node(
        _reply,
        inputs={"decision": decision},
        name="reply",
        quarantine_policy="skip",
        provenance=None,
    )
    flow.output(reply)
    return flow


FLOW = build_flow()


def seed_quarantine(trace_path: str | Path | None = None) -> tuple[Any, list[Any]]:
    """Run the quarantine scenario and write its marker trace to `trace_path`."""
    path = Path(trace_path) if trace_path is not None else TRACE_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    store = TraceStore(str(path))
    try:
        app = FLOW.compile(validate=False, traces=store)
        result = app.run(Question(text="Please review ORD-2087", order_id="ORD-2087"))
        entries = quarantine_queue_entries(result.context)
    finally:
        store.close()
    return result.context, entries


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--trace-store",
        default=str(TRACE_PATH),
        help=f"trace SQLite path (default: {TRACE_PATH})",
    )
    args = parser.parse_args()
    context, entries = seed_quarantine(args.trace_store)
    assert entries, "quarantine scenario did not produce a marker"
    entry = entries[0]
    assert context.list_artifacts(Reply) == [], "quarantine_policy=skip must skip reply"
    print("Northstar Support — quarantine review scenario\n")
    print(f"marker:      {entry.marker_id}")
    print(f"expectation: {entry.expectation_id}")
    print(f"owner:       {entry.owner or 'unassigned'}")
    print(f"status:      {entry.status.value}")
    print(f"artifact:    {entry.artifact_type} #{entry.artifact_id}")
    print(f"reason:      {entry.disposition_reason or entry.reason}")
    print(f"\ntrace store: {args.trace_store}")
    print("review UI:   .venv/bin/python -m examples.support.web")
    print("             then open http://127.0.0.1:8000/hitl?tab=quarantine")
    print(f"CLI:         reactifact quarantine {args.trace_store}")


if __name__ == "__main__":
    main()
