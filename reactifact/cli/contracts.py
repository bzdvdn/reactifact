"""`reactifact contracts` — static consumes/produces/tools contracts."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from ..contracts import WiringReport, build_wiring, describe_contracts
from ..contracts.serialize import parse_as_of, parse_review_within
from .common import as_agents, load_agents, load_definition


def cmd_contracts(args: argparse.Namespace) -> int:
    if args.schema:
        text = json.dumps(WiringReport.schema(), indent=2, ensure_ascii=False)
        if args.out:
            Path(args.out).write_text(text, encoding="utf-8")
        else:
            print(text)
        return 0
    if not args.module:
        print("contracts requires a module path (or --schema)", file=sys.stderr)
        return 1
    definition = load_definition(args.module)
    if definition is not None:
        agents = as_agents(definition, args.module)
        report = definition.describe()
        wired: Any = getattr(definition, "pipeline", definition)
        wiring = wired.wiring(validate=True)
    else:
        agents = load_agents(args.module)
        report = None
        wiring = None

    def current_wiring() -> WiringReport:
        return wiring or build_wiring(agents, infer_roles=True)

    if args.diff:
        try:
            payload = json.loads(Path(args.diff).read_text(encoding="utf-8"))
            previous = WiringReport.from_dict(payload)
        except (OSError, ValueError, TypeError) as exc:
            print(f"contracts --diff: {exc}", file=sys.stderr)
            return 1
        current = current_wiring()
        diff = current.diff(previous)
        if args.format == "json":
            print(json.dumps(diff.to_dict(), indent=2, ensure_ascii=False))
        else:
            print(diff.to_text())
        return 1 if args.fail_on_drift and not diff.empty else 0
    if args.snapshot:
        current = current_wiring()
        Path(args.snapshot).write_text(
            json.dumps(current.to_dict(), indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        print(f"wrote {args.snapshot}")
        return 0
    try:
        as_of = parse_as_of(args.as_of)
        review_within = parse_review_within(args.review_within)
    except ValueError as exc:
        print(f"contracts: {exc}", file=sys.stderr)
        return 1
    if args.format == "table":
        selected = current_wiring()
        if args.group or args.artifact:
            selected = selected.filter(group=args.group, artifact=args.artifact)
        text = selected.to_text()
    else:
        contract = report or describe_contracts(agents)
        text = (
            contract.to_json(as_of=as_of, review_within=review_within)
            if args.format == "json"
            else contract.to_markdown(as_of=as_of, review_within=review_within)
        )
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    else:
        print(text, end="" if text.endswith("\n") else "\n")
    return 0


def add_parser(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p_contracts = sub.add_parser(
        "contracts",
        help="static agent contracts (consumes/produces/tools) as Markdown or JSON",
    )
    p_contracts.add_argument(
        "module",
        nargs="?",
        help='module path, e.g. "examples.knowledge.agents" or "pkg.mod:Pipeline"',
    )
    p_contracts.add_argument(
        "--format",
        choices=("md", "json", "table"),
        default="md",
        help="output format: Markdown, JSON, or a compact wiring table (default: md)",
    )
    p_contracts.add_argument(
        "--group",
        metavar="NAME",
        help="with --format table: only this group/step",
    )
    p_contracts.add_argument(
        "--artifact",
        metavar="TYPE",
        help="with --format table: only this artifact type",
    )
    p_contracts.add_argument(
        "--snapshot",
        metavar="PATH",
        help="write wiring().to_dict() as a JSON snapshot",
    )
    p_contracts.add_argument(
        "--diff",
        metavar="PATH",
        help="compare against a wiring snapshot (JSON)",
    )
    p_contracts.add_argument(
        "--fail-on-drift",
        action="store_true",
        help="with --diff: exit 1 when the wiring changed",
    )
    p_contracts.add_argument(
        "--schema",
        action="store_true",
        help="print the JSON Schema for wiring().to_dict() snapshots",
    )
    p_contracts.add_argument(
        "--as-of",
        metavar="ISO",
        help="render a read-only historical view at a timezone-aware timestamp",
    )
    p_contracts.add_argument(
        "--review-within",
        metavar="WINDOW",
        help="opt-in expiring-soon window (e.g. 7d, 24h, 30m or seconds)",
    )
    p_contracts.add_argument("--out", metavar="PATH", help="write to a file")
    p_contracts.set_defaults(func=cmd_contracts)
