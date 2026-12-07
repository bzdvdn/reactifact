"""`reactifact validate` — static contract check for a module's agents."""

from __future__ import annotations

import argparse

from ..validate import validate_contracts
from .common import as_agents, load_agents, load_definition
from .config import budget_from_config, load_config


def cmd_validate(args: argparse.Namespace) -> int:
    config = load_config()
    spec = args.module or config.agents
    if spec is None:
        raise SystemExit(
            "reactifact validate: pass a module or set [tool.reactifact] agents"
        )
    definition = load_definition(spec)
    budget = budget_from_config(config)
    seeds = args.seed or config.seeds
    terminal = args.terminal or config.terminal
    if definition is not None:
        as_agents(definition, spec)  # fail early with the same loader errors
        report = definition.validate(
            budget=budget,
            extra_seed_types=seeds,
            extra_terminal_types=terminal,
        )
    else:
        report = validate_contracts(
            agents=load_agents(spec),
            seeds=seeds,
            terminal=terminal,
            budget=budget,
        )
    limit = 0 if args.strict else args.max_warnings
    failed = not report.ok or (limit is not None and len(report.warnings) > int(limit))
    if args.format == "json":
        print(report.to_json())
    else:
        print(report.render())
    return 1 if failed else 0


def add_parser(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p_validate = sub.add_parser(
        "validate",
        help="check consumes/produces contracts of a module's agents",
    )
    p_validate.add_argument(
        "module",
        nargs="?",
        default=None,
        help='module path, e.g. "examples.knowledge.agents" '
        "(default: [tool.reactifact] agents)",
    )
    p_validate.add_argument(
        "--seed",
        action="append",
        metavar="TYPE",
        help="artifact type supplied externally (repeatable)",
    )
    p_validate.add_argument(
        "--terminal",
        action="append",
        metavar="TYPE",
        help="artifact type allowed to have no consumer (repeatable)",
    )
    p_validate.add_argument(
        "--strict",
        action="store_true",
        help="fail on warnings as well as errors (same as --max-warnings 0)",
    )
    p_validate.add_argument(
        "--max-warnings",
        type=int,
        metavar="N",
        help="fail when there are more than N warnings",
    )
    p_validate.add_argument(
        "--format",
        choices=("text", "json"),
        default="text",
        help="output format (default: text)",
    )
    p_validate.set_defaults(func=cmd_validate)
