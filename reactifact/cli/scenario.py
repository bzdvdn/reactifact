"""`reactifact scenario` — run `reactifact.testing` scenarios.

A separate track from `pytest`: scenarios are `@scenario`-decorated functions
(usually wrapping `ScenarioLab.run()`) living in ordinary modules, imported by
dotted path exactly like `reactifact graph <module:Attr>` resolves agents — no
`test_*.py` naming, no pytest collection, so a plain `pytest` run never needs a
model key or a network connection. Point this at one or more modules and it
imports them, runs whatever they registered, and reports PASS/FAIL/SKIP.

A failure is reported pytest-style: a `FAILURES` section, the failing frame(s)
from *your* code with the source line, the exception, and — when the scenario
ran a `ScenarioLab` — the run state (`ScenarioResult.explain()`, unless
`--no-state`). Framework frames (`reactifact/...`) are filtered out.
"""

from __future__ import annotations

import argparse
import asyncio
import inspect
import os
import sys
import time
import traceback
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType
from typing import Any

from ..testing.events import ScenarioEvent, reset_event_sink, set_event_sink
from ..testing.exceptions import ScenarioSkip
from ..testing.lab import current_result
from ..testing.record import MODE_ENV_VAR
from ..testing.registry import ScenarioCase, collect

PASS, FAIL, ERROR, SKIP = "PASS", "FAIL", "ERROR", "SKIP"
FAILURES_TITLE = "FAILURES"
_WIDTH = 70
#: reactifact's own package dir — frames under it are noise in a scenario's
#: traceback (the harness, not the user's code). `cli/scenario.py` → `cli/` →
#: the package root.
_PACKAGE_DIR = Path(__file__).resolve().parent.parent


@dataclass
class _Outcome:
    """One scenario's result: its status, a one-line detail, the exception (if
    any), and the run state to show on failure."""

    status: str
    detail: str = ""
    exc: BaseException | None = None
    state: str = ""


@dataclass
class ScenarioOutcome:
    """A scenario plus its result and wall-clock time."""

    case: ScenarioCase
    outcome: _Outcome
    elapsed: float


@dataclass
class ScenarioRun:
    """The result of running a batch of scenarios (used by `scenario` and `check`)."""

    outcomes: list[ScenarioOutcome]
    counts: dict[str, int]

    @property
    def total(self) -> int:
        return len(self.outcomes)

    @property
    def ok(self) -> bool:
        return not (self.counts[FAIL] or self.counts[ERROR])

    def summary(self) -> str:
        return (
            f"{self.total} scenario(s): {self.counts[PASS]} passed, "
            f"{self.counts[FAIL]} failed, {self.counts[ERROR]} errored, "
            f"{self.counts[SKIP]} skipped"
        )


def _console_event(event: ScenarioEvent) -> None:
    """Live console reporter: agent starts and failures only."""
    if event.kind == "agent_start" or event.error:
        print("  " + event.render())


async def _run_one(
    case: ScenarioCase,
    *,
    live: bool = False,
) -> _Outcome:
    """Runs one scenario and classifies it: status is one of PASS/FAIL/ERROR/SKIP."""
    token = set_event_sink(_console_event) if live else None
    try:
        result = case.func()
        if inspect.isawaitable(result):
            await result
    except ScenarioSkip as exc:
        return _Outcome(SKIP, str(exc), exc)
    except AssertionError as exc:
        return _Outcome(FAIL, str(exc) or type(exc).__name__, exc, _state())
    except Exception as exc:  # noqa: BLE001 — report, don't crash the run
        return _Outcome(ERROR, f"{type(exc).__name__}: {exc}", exc, _state())
    else:
        return _Outcome(PASS)
    finally:
        if token is not None:
            reset_event_sink(token)


def _state() -> str:
    """The run dump for the failure report, if the scenario ran a `ScenarioLab`."""
    result = current_result()
    return result.explain() if result is not None else ""


def _use_color() -> bool:
    return not os.environ.get("NO_COLOR") and sys.stdout.isatty()


_COLOR = {PASS: "32", FAIL: "31", ERROR: "31", SKIP: "33"}


def _styled_status(status: str) -> str:
    code = _COLOR.get(status)
    if code is None or not _use_color():
        return f"{status:<5}"
    return f"\033[{code}m{status:<5}\033[0m"


def _is_framework_frame(filename: str) -> bool:
    try:
        return Path(filename).resolve().is_relative_to(_PACKAGE_DIR)
    except (OSError, ValueError):  # pragma: no cover - defensive
        return False


def _user_frames(tb: TracebackType | None) -> list[traceback.FrameSummary]:
    frames = traceback.extract_tb(tb)
    user = [frame for frame in frames if not _is_framework_frame(frame.filename)]
    return user or frames  # a failure fully inside the harness still renders


def _format_exception(exc: BaseException) -> str:
    lines: list[str] = []
    for frame in _user_frames(exc.__traceback__):
        lines.append(f'  File "{frame.filename}", line {frame.lineno}, in {frame.name}')
        if frame.line:
            lines.append(f"      {frame.line}")
    lines.append(f"E   {type(exc).__name__}: {exc}")
    return "\n".join(lines)


def _print_failure(case: ScenarioCase, outcome: _Outcome, *, show_state: bool) -> None:
    print()
    print(f" {case.name} ".center(_WIDTH, "_"))
    print()
    if outcome.exc is not None:
        print(_format_exception(outcome.exc))
    if show_state and outcome.state:
        print()
        print("--- scenario state ---")
        print(outcome.state)


def run_cases(
    cases: list[ScenarioCase],
    *,
    on_outcome: Callable[[ScenarioOutcome], None] | None = None,
    live: bool = False,
) -> ScenarioRun:
    """Runs scenarios in order and collects their outcomes (shared with `check`).

    `on_outcome` is called as soon as each scenario finishes, so an interactive
    CLI can print a failure before the remaining scenarios run. `live` streams
    agent starts/errors from inside each scenario to the console.
    """
    counts = {PASS: 0, FAIL: 0, ERROR: 0, SKIP: 0}
    outcomes: list[ScenarioOutcome] = []
    for case in cases:
        started = time.monotonic()
        outcome = asyncio.run(_run_one(case, live=live))
        elapsed = time.monotonic() - started
        counts[outcome.status] += 1
        row = ScenarioOutcome(case, outcome, elapsed)
        outcomes.append(row)
        if on_outcome is not None:
            on_outcome(row)

    return ScenarioRun(outcomes=outcomes, counts=counts)


def render_run(run: ScenarioRun, *, show_state: bool = True) -> None:
    """Prints a pytest-style per-scenario report and the final counts."""
    for row in run.outcomes:
        print(
            f"{_styled_status(row.outcome.status)} {row.case.name} ({row.elapsed:.2f}s)"
        )
        if row.outcome.status == SKIP and row.outcome.detail:
            print(f"      {row.outcome.detail}")

    failures = [row for row in run.outcomes if row.outcome.status in (FAIL, ERROR)]
    if failures:
        print()
        print(f" {FAILURES_TITLE} ".center(_WIDTH, "="))
        for row in failures:
            _print_failure(row.case, row.outcome, show_state=show_state)

    print(f"\n{run.summary()}")


def _export_from_trace(args: argparse.Namespace) -> int:
    import json

    from ..testing.trace_scenario import scenario_from_trace
    from ..tracing import PostgresStore, TraceStore

    async def export() -> int:
        try:
            if args.dsn:
                store: Any = PostgresStore(args.dsn)
            else:
                path = Path(args.from_trace)
                if not path.exists():
                    print(f"trace store not found: {args.from_trace}", file=sys.stderr)
                    return 1
                store = TraceStore(args.from_trace)
            trace_id = args.run_id
            if trace_id is None:
                result = await store.query(limit=1)
                items = result.get("items") or []
                if not items:
                    print("no traces found")
                    return 1
                trace_id = str(items[0]["id"])
            trace = await store.get(trace_id)
        except Exception as exc:  # noqa: BLE001 — CLI boundary
            print(f"could not read trace: {exc}", file=sys.stderr)
            return 1
        if trace is None:
            print(f"trace {trace_id!r} not found")
            return 1
        request: dict[str, Any] | None = None
        if getattr(args, "request_json", None):
            try:
                parsed = json.loads(args.request_json)
            except ValueError as exc:
                print(f"invalid --request-json: {exc}", file=sys.stderr)
                return 1
            if not isinstance(parsed, dict):
                print("--request-json must be a JSON object", file=sys.stderr)
                return 1
            request = parsed
        try:
            scenario = scenario_from_trace(
                trace,
                request=request,
                include_seed_types=args.seed_type,
                exclude_seed_types=args.exclude_seed_type,
                redact_fields=args.redact_field or (),
                max_string_chars=args.max_string_chars,
            )
        except Exception as exc:  # noqa: BLE001 — CLI boundary
            print(f"could not build scenario: {exc}", file=sys.stderr)
            return 1
        if args.output:
            scenario.save(args.output)
            print(f"wrote {args.output}")
        else:
            print(json.dumps(scenario.to_dict(), indent=2, ensure_ascii=False))
        return 0

    return asyncio.run(export())


def cmd_scenario(args: argparse.Namespace) -> int:
    if args.from_trace or args.dsn:
        return _export_from_trace(args)
    if args.mode is not None:
        os.environ[MODE_ENV_VAR] = args.mode
    if not args.modules:
        print("reactifact scenario: pass scenario module(s) or --from-trace STORE")
        return 1

    cases = collect(args.modules)
    if args.filter:
        cases = [c for c in cases if args.filter in c.name]
    if not cases:
        print("no scenarios found (check the module path and -k filter)")
        return 1

    live = args.live if args.live is not None else sys.stdout.isatty()
    failure_header = False

    def stream(row: ScenarioOutcome) -> None:
        nonlocal failure_header
        print(
            f"{_styled_status(row.outcome.status)} {row.case.name} ({row.elapsed:.2f}s)"
        )
        if row.outcome.status == SKIP and row.outcome.detail:
            print(f"      {row.outcome.detail}")
        if row.outcome.status in (FAIL, ERROR):
            if not failure_header:
                print()
                print(f" {FAILURES_TITLE} ".center(_WIDTH, "="))
                failure_header = True
            _print_failure(row.case, row.outcome, show_state=not args.no_state)

    run = run_cases(cases, on_outcome=stream, live=live)
    print(f"\n{run.summary()}")
    return 0 if run.ok else 1


def add_parser(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p_scenario = sub.add_parser(
        "scenario", help="run reactifact.testing scenarios (separate from pytest)"
    )
    p_scenario.add_argument(
        "modules",
        nargs="*",
        help='dotted module path(s) to import, e.g. "examples.repair.scenarios"',
    )
    p_scenario.add_argument(
        "--from-trace",
        metavar="TRACE_STORE",
        default=None,
        help="export a TraceScenario JSON from a trace store instead of running modules",
    )
    p_scenario.add_argument(
        "--run-id",
        default=None,
        help="with --from-trace: trace id (default: latest)",
    )
    p_scenario.add_argument(
        "--output",
        default=None,
        help="with --from-trace: write scenario JSON here (default: stdout)",
    )
    p_scenario.add_argument(
        "--dsn",
        default=None,
        help="with --from-trace: read from Postgres via PostgresStore",
    )
    p_scenario.add_argument(
        "--seed-type",
        action="append",
        default=None,
        metavar="TYPE",
        help="with --from-trace: keep only seed artifacts of this data_type (repeatable)",
    )
    p_scenario.add_argument(
        "--exclude-seed-type",
        action="append",
        default=None,
        metavar="TYPE",
        help="with --from-trace: drop seed artifacts of this data_type (repeatable)",
    )
    p_scenario.add_argument(
        "--redact-field",
        action="append",
        default=None,
        metavar="FIELD",
        help="with --from-trace: replace matching JSON keys with '[redacted]' (repeatable)",
    )
    p_scenario.add_argument(
        "--max-string-chars",
        type=int,
        default=None,
        metavar="N",
        help="with --from-trace: truncate seed string values longer than N chars",
    )
    p_scenario.add_argument(
        "--request-json",
        default=None,
        metavar="JSON",
        help="with --from-trace: request mapping to store in the scenario",
    )
    p_scenario.add_argument(
        "-k",
        "--filter",
        default=None,
        help="only run scenarios whose name contains this substring",
    )
    p_scenario.add_argument(
        "--live",
        action=argparse.BooleanOptionalAction,
        default=None,
        help=(
            "stream agent starts and isolated errors while a scenario runs "
            "(default: on when stdout is a TTY)"
        ),
    )
    p_scenario.add_argument(
        "--mode",
        choices=["live", "record", "replay"],
        default=None,
        help=(
            "sets REACTIFACT_SCENARIO_MODE for scenarios built with "
            "reactifact.testing.mode_from_env() — most scenarios default to "
            "'live' or opt out entirely without it"
        ),
    )
    p_scenario.add_argument(
        "--no-state",
        action="store_true",
        help="omit the scenario-state dump from a failure report",
    )
    p_scenario.set_defaults(func=cmd_scenario)
