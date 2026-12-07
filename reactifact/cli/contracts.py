"""`reactifact contracts` — static consumes/produces/tools contracts."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from ..contracts import WiringReport, build_wiring, describe_contracts
from .common import load_agents


def cmd_contracts(args: argparse.Namespace) -> int:
    agents = load_agents(args.module)
    if args.diff:
        try:
            payload = json.loads(Path(args.diff).read_text(encoding="utf-8"))
            previous = WiringReport.from_dict(payload)
        except (OSError, ValueError, TypeError) as exc:
            print(f"contracts --diff: {exc}", file=sys.stderr)
            return 1
        current = build_wiring(agents, infer_roles=True)
        diff = current.diff(previous)
        if args.format == "json":
            print(json.dumps(diff.to_dict(), indent=2, ensure_ascii=False))
        else:
            print(diff.to_text())
        return 1 if args.fail_on_drift and not diff.empty else 0
    if args.snapshot:
        current = build_wiring(agents, infer_roles=True)
        Path(args.snapshot).write_text(
            json.dumps(current.to_dict(), indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        print(f"wrote {args.snapshot}")
        return 0
    if args.format == "table":
        wiring = build_wiring(agents, infer_roles=True)
        if args.group or args.artifact:
            wiring = wiring.filter(group=args.group, artifact=args.artifact)
        text = wiring.to_text()
    elif args.format == "json":
        text = describe_contracts(agents).to_json()
    else:
        text = describe_contracts(agents).to_markdown()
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
    p_contracts.add_argument("--out", metavar="PATH", help="write to a file")
    p_contracts.set_defaults(func=cmd_contracts)
