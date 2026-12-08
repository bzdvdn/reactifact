"""masking main — CLI entry; arguments and printing only.

Offline (default) a stand-in model answers from the masked table, so the demo
runs without a key. With `--live`, `from_env()` picks OpenRouter or any
OpenAI-compatible endpoint from `.env` (see `.env.example`), and the real model
answers the same prompt over the same placeholders.

    python -m examples.masking              # free text, offline
    python -m examples.masking --json       # typed Report, offline
    python -m examples.masking --live       # real provider, free text
    python -m examples.masking --live --json # real provider, typed output
"""

from __future__ import annotations

import argparse
import sys

from dotenv import load_dotenv
from reactifact.providers import LLMProvider, from_env

from .runner import (
    DemoResult,
    check,
    compare,
    reference,
    run_demo,
)

load_dotenv()


def _report(result: DemoResult, *, live: bool, model: str) -> None:
    print("=== what the vendor receives (masked) =========================")
    print(result.wire)
    print("\n=== what the model answers (placeholders) =====================")
    print(result.masked_answer)
    print("\n=== what the application stores (restored) ====================")
    print(result.answer)
    print("\nmasked:", dict(result.counts))
    if result.structured and result.report is not None:
        mismatches = compare(result.report)
        if mismatches:
            for mismatch in mismatches:
                print(f"[check] {mismatch}")
        else:
            print("[check] all fields match the reference")
    if live:
        print("provider:", model)
        print(reference())
        if "[[" not in result.masked_answer:
            print("note: the model quoted no placeholder, so none needed restoring.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Mask an employee directory, analyse it, restore the answer."
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="ask for the typed Report through structured() instead of free text",
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help=(
            "use OPENROUTER_API_KEY or OPENAI_BASE_URL from .env instead of "
            "the offline stand-in"
        ),
    )
    args = parser.parse_args(argv)

    inner: LLMProvider | None = None
    if args.live:
        inner = from_env(max_tokens=1024)
        if inner is None:
            print(
                "No provider configured: set OPENROUTER_API_KEY or "
                "OPENAI_BASE_URL (see examples/masking/.env.example), or run "
                "without --live.",
                file=sys.stderr,
            )
            return 2

    try:
        result = run_demo(inner, structured=args.json)
    except Exception as exc:  # noqa: BLE001 — a demo reports, it does not crash
        print(f"The run failed: {exc}", file=sys.stderr)
        return 1
    if not result.answer:
        print(
            "The provider returned nothing (key, network or model?).", file=sys.stderr
        )
        return 1

    model = result.model or (
        type(inner).__name__ if inner is not None else "offline stand-in"
    )
    _report(result, live=args.live, model=model)

    problems = check(result, live=args.live)
    if problems:
        for problem in problems:
            print(f"FAIL: {problem}", file=sys.stderr)
        return 1
    print("OK: no identity or contact data crossed the wire.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
