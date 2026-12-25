"""Run Northstar Support offline: auto-refund, approval, denial, not-found.

    .venv/bin/python -m examples.support.main

Every scenario uses the same typed pipeline; the difference is only the order
in the local order book. The trace store keeps the decision path, the nested
knowledge operations and the human approval for inspection at `/traces`.
"""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
from typing import Any

from reactifact import SessionStore
from reactifact.checkpoints import InMemoryKVBackend
from reactifact.tracing import TraceStore

from examples.support.pipeline import build_chat, build_llm
from examples.support.receipt import (
    build_support_receipt,
    latest_reply,
    receipt_payload,
    receipt_summary,
)

ROOT = Path(__file__).resolve().parent
TRACE_PATH = ROOT / ".reactifact" / "traces.db"

SCENARIOS = [
    (
        "auto refund",
        "My AeroPress arrived cracked. Order ORD-1042 — can I get a refund?",
    ),
    ("manager approval", "I'd like a refund for ORD-2087."),
    ("outside window", "I want to return ORD-3301, it's been a while."),
    ("not delivered", "Can I refund ORD-4410?"),
    ("unknown order", "Please refund ORD-9999."),
]


def _print_reply(label: str, payload: dict[str, object]) -> None:
    print(f"\n[{label}]")
    print(f"  reply: {payload.get('reply')}")
    if payload.get("waiting"):
        print("  waiting: manager approval")
        print(f"  amount: {payload.get('amount')}")
    else:
        print(
            "  outcome: "
            f"approved={payload.get('approved')} "
            f"escalated={payload.get('escalated')} "
            f"amount={payload.get('amount')}"
        )
        citations = payload.get("citations")
        if isinstance(citations, list) and citations:
            print(f"  citations: {', '.join(str(item) for item in citations)}")


def _llm_label(llm: Any | None) -> str:
    if llm is None:
        return "none (deterministic prose)"
    model = getattr(llm, "model", None) or type(llm).__name__
    return str(model)


async def _print_receipt(chat: Any, session_id: str, *, as_json: bool = False) -> None:
    view = await chat.session(session_id)
    reply = latest_reply(view.context)
    if reply is None:
        return
    report = build_support_receipt(view.context, reply)
    if as_json:
        print("  receipt (JSON):")
        print(json.dumps(receipt_payload(report), indent=2, ensure_ascii=False))
        return
    print("  receipt:")
    for line in receipt_summary(report):
        print(f"    {line}")


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--llm",
        action="store_true",
        help=(
            "phrase replies with the provider configured in the environment "
            "(AI_* / OPENAI_*); without it the demo stays fully deterministic"
        ),
    )
    parser.add_argument(
        "--receipt-json",
        action="store_true",
        help="print the full JSON audit receipt for each scenario",
    )
    args = parser.parse_args()

    llm = build_llm() if args.llm else None
    if args.llm and llm is None:
        print("No LLM configured (set AI_* / OPENAI_*); using deterministic prose.\n")

    TRACE_PATH.parent.mkdir(parents=True, exist_ok=True)
    trace_store = TraceStore(str(TRACE_PATH))
    chat = build_chat(
        store=SessionStore(InMemoryKVBackend()),
        llm=llm,
        trace_store=trace_store,
    )

    print("Northstar Support — typed refund agent")
    print(f"prose: {_llm_label(llm)}")
    print("refunds: computed in Python, never by the model\n")
    try:
        for index, (label, text) in enumerate(SCENARIOS):
            session_id = f"demo-{index}"
            payload = await chat.invoke(text, session_id=session_id)
            _print_reply(label, payload)
            if payload.get("waiting"):
                answer = await chat.invoke("yes, approve it", session_id=session_id)
                _print_reply(f"{label} → manager answer", answer)
            await _print_receipt(chat, session_id, as_json=args.receipt_json)

        latest = await trace_store.query(limit=1)
        runs = latest.get("items") or []
        print(f"\ntrace store: {TRACE_PATH}")
        if runs:
            print(f"latest run:  #{runs[0].get('id')}")
        print("open the traces UI:  .venv/bin/python -m examples.support.web")
        print("then browse http://127.0.0.1:8000/traces")
    finally:
        await chat.aclose()
        trace_store.close()


if __name__ == "__main__":
    asyncio.run(main())
