"""tour — a compact feature tour of reactifact.

Twenty-two independent scenes, all runnable offline:

- `state`      — typed artifacts, version history, diff, compaction;
- `reactive`   — typed inputs, `Latest`, read-only typed inputs, debounced fan-out;
- `durable`    — SQLite session, process restart, pending-event resume, replay;
- `model`      — the only scene that can call an LLM (`--llm`), with an honest
                 deterministic fallback when no provider is configured;
- `resilience` — agent retry policy and a per-step deadline;
- `hitl`       — schema-backed question, typed `context.resume`;
- `keyed_resources` — `ResourceKey` in `Annotated` typed DI for keyed values;
- `knowledge`  — offline ingestion, hybrid retrieval and metrics;
- `time_travel`— checkpoints, snapshot, session fork;
- `events`     — typed `Runtime.astream_events` modes;
- `conflicts`  — optimistic `expected_version` conflict + merge policy;
- `subflow`    — child agent on an isolated Context, trace/provenance link;
- `map_reduce` — stable map tasks + one debounced reduce;
- `swarm`      — peer handoff chain with a hop/cycle guard;
- `replay`     — record a tool call, then replay the run without I/O;
- `experiment` — A/B variants on a dataset, scored, with a winner;
- `validate`   — static reads/produces contract check;
- `memory`     — namespaced long-term memory with search/TTL;
- `catalog`    — tool metadata, lazy groups, selective load, search/invoke,
                 per-round tool selector and target-named trace observations;
- `flow_wiring` — `flow.chain`, `flow.fanout` and `flow.join` typed wiring;
- `quarantine` — explicit quarantine marker, owner queue and disposition;
- `scenario`   — trace-to-scenario extraction, redaction and verification.

Run:  .venv/bin/python -m examples.tour.main
      .venv/bin/python -m examples.tour.main --scene state
      .venv/bin/python -m examples.tour.main --llm --scene model
      .venv/bin/python -m examples.tour.main --scene durable --db /tmp/tour.sqlite3
"""

from __future__ import annotations

import argparse
import asyncio
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from reactifact.providers import from_env

from .scenes import (
    run_catalog_scene,
    run_conflicts,
    run_durable,
    run_events,
    run_experiment_scene,
    run_flow_wiring,
    run_hitl,
    run_keyed_resources,
    run_knowledge_scene,
    run_map_reduce_scene,
    run_memory_scene,
    run_model,
    run_quarantine_scene,
    run_reactive,
    run_replay_scene,
    run_resilience,
    run_scenario_scene,
    run_state,
    run_subflow_scene,
    run_swarm_scene,
    run_time_travel,
    run_validate_scene,
)

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")

SCENES = (
    "all",
    "state",
    "reactive",
    "durable",
    "model",
    "resilience",
    "hitl",
    "keyed_resources",
    "knowledge",
    "time_travel",
    "events",
    "conflicts",
    "subflow",
    "map_reduce",
    "swarm",
    "replay",
    "experiment",
    "validate",
    "memory",
    "catalog",
    "flow_wiring",
    "quarantine",
    "scenario",
)


def _print_state(report: dict[str, Any]) -> None:
    print("state — versioned artifacts and history")
    print(
        f"  current draft:        {report['current']!r} (revision {report['revision']})"
    )
    print(f"  artifact versions:    {report['versions']}")
    print(f"  at commit 1:          revision {report['historical_revision']}")
    print(f"  diff changed:         {report['changed']}")
    print(f"  compacted commits:    {report['compaction_dropped']}")
    print(f"  versions after:       {report['versions_after_compaction']}")


def _print_reactive(report: dict[str, Any]) -> None:
    print("reactive — typed inputs and debounced fan-out")
    print(f"  topic:                {report['topic']}")
    print(f"  digest artifacts:     {report['digest_count']}")
    print(f"  facts (one run):      {report['facts']}")
    print(f"  max_facts via Latest: {report['max_facts']}")


def _print_durable(report: dict[str, Any]) -> None:
    print("durable — sqlite session, restart, resume, replay")
    print(f"  loaded session:       {report['loaded']}")
    print(f"  resumed result:       {report['done']}")
    print(f"  replayed at v1:       {report['replayed_done']}")
    print(f"  final version:        {report['version']}")


def _print_model(report: dict[str, Any]) -> None:
    print(f"model — LLM step ({report['mode']})")
    print(f"  brief:                {report['brief']}")


def _print_resilience(report: dict[str, Any]) -> None:
    print("resilience — retries and per-step deadlines")
    print(f"  attempts:             {report['attempts']}")
    print(f"  answer:               {report['answer']}")
    print(f"  retry wall time:      {report['retry_ms']} ms")
    print(f"  step timed out:       {report['timed_out']}")
    print(f"  artifacts after:      {report['artifacts_after_timeout']}")


def _print_hitl(report: dict[str, Any]) -> None:
    print("hitl — typed question and resume")
    print(f"  schema attached:      {report['schema_present']}")
    print(f"  answered:             {report['answered']}")
    print(f"  approved:             {report['approved']}")
    print(f"  note:                 {report['note']!r}")
    print(f"  final:                {report['final']}")


def _print_keyed_resources(report: dict[str, Any]) -> None:
    print("keyed_resources — ResourceKey in Annotated typed DI")
    print(f"  brief:                {report['text']}")


def _print_knowledge(report: dict[str, Any]) -> None:
    print("knowledge — offline ingestion, hybrid retrieval and metrics")
    print(f"  documents/chunks:     {report['documents']} / {report['chunks']}")
    print(f"  top hits:             {', '.join(report['hits'])}")
    print(f"  score kind:           {report['score_kind']}")
    print(f"  recall / MRR:         {report['recall']:.2f} / {report['mrr']:.2f}")


def _print_time_travel(report: dict[str, Any]) -> None:
    print("time_travel — checkpoints, snapshot, fork")
    print(f"  checkpoint versions:  {report['versions']}")
    print(f"  live answer:          {report['live']}")
    print(f"  answer at checkpoint: {report['snapshot']}")
    print(f"  fork version:         {report['fork_version']}")
    print(f"  fork answer:          {report['fork']}")


def _print_events(report: dict[str, Any]) -> None:
    print("events — typed RunEvent stream")
    print(f"  first/last:           {report['first']} -> {report['last']}")
    print(f"  kinds:                {', '.join(report['kinds'])}")
    print(f"  streamed text:        {report['delta']!r}")
    print(f"  writes / value adds:  {report['writes']} / {report['value_added']}")
    print(f"  tool starts:          {report['tool_starts']}")
    print(f"  custom announce:      {report['custom']!r}")
    print(f"  outcome:              {report['outcome']}")


def _print_conflicts(report: dict[str, Any]) -> None:
    print("conflicts — optimistic concurrency and merge policy")
    print(f"  conflict raised:      {report['conflict_raised']}")
    print(f"  actual version:       {report['conflict_actual']}")
    print(f"  artifact after:       {report['artifact_after']}")
    print(f"  merge conflict:       {report['merge_conflict']}")
    print(f"  merged with policy:   {report['merged']}")


def _print_subflow(report: dict[str, Any]) -> None:
    print("subflow — child Context with trace and provenance")
    print(f"  final:                {report['final']}")
    print(f"  child run id:         {report['child_run_id']}")
    print(f"  parent linked:        {report['same_trace_link']}")
    print(f"  child outputs:        {report['child_outputs']}")
    print(f"  child relations:      {report['relations']}")


def _print_map_reduce(report: dict[str, Any]) -> None:
    print("map_reduce — stable map tasks and one reduce")
    print(f"  tasks/results:        {report['tasks']} / {report['results']}")
    print(f"  failures:             {report['failures']}")
    print(f"  reduced:              {report['reduced']}")
    print(f"  context version:      {report['version']}")


def _print_swarm(report: dict[str, Any]) -> None:
    print("swarm — peer handoff chain")
    print(f"  final:                {report['final']}")
    print(f"  hops:                 {report['hops']}")
    print(f"  from -> to:           {report['from']} -> {report['to']}")
    print(f"  child runs:           {report['run_ids']}")
    print(f"  relations:            {report['relations']}")


def _print_replay(report: dict[str, Any]) -> None:
    print("replay — recorded tool call, no re-execution")
    print(f"  recorded:             {report['recorded']!r}")
    print(f"  replayed:             {report['replayed']!r}")
    print(f"  same:                 {report['same']}")
    print(f"  recording lines:      {report['recording_lines']}")


def _print_experiment(report: dict[str, Any]) -> None:
    print("experiment — variants on one dataset")
    for row in report["rows"]:
        print(
            f"  {row['variant']:<10} quality={row['quality']:.2f} "
            f"cost={row['cost']:.6f} latency={row['avg_latency_s']:.2f}s"
        )
    print(f"  winner:               {report['winner']}")


def _print_validate(report: dict[str, Any]) -> None:
    print("validate — static contract check")
    print(f"  good contracts ok:    {report['ok']}")
    print(f"  good warnings:        {report['warnings']}")
    print(f"  missing producer:     {', '.join(report['bad_codes'])}")
    print(report["bad_render"])


def _print_memory(report: dict[str, Any]) -> None:
    print("memory — namespaced long-term recall")
    print(f"  user top:             {report['user_top']}")
    print(f"  user hits:            {', '.join(report['user_hits'])}")
    print(f"  team hits:            {', '.join(report['team_hits'])}")
    print(f"  cross namespace:      {report['cross_namespace']}")
    print(f"  forgotten:            {report['forgotten']}")


def _print_catalog(report: dict[str, Any]) -> None:
    print("catalog — metadata, lazy load, search/invoke, per-round selector")
    print(f"  visible initially:    {', '.join(report['visible_initial'])}")
    print(f"  search hits:          {', '.join(report['search_hits'])}")
    print(f"  loaded groups:        {', '.join(report['loaded_groups'])}")
    print(f"  activated after load: {', '.join(report['activated'])}")
    print(f"  target names:         {', '.join(report['target_names'])}")
    print(f"  wrapper call names:   {', '.join(report['call_names'])}")
    print(f"  trace tools:          {', '.join(report['trace_tools'])}")
    print(f"  bad args code:        {report['bad_args_code']}")
    print(f"  loader calls:         {report['loader_calls']}")
    print(f"  selector rounds:      {report['selector_rounds']}")
    print(
        "  metadata:             "
        f"title={report['metadata']['title']!r} "
        f"group={report['metadata']['group']!r} "
        f"tags={report['metadata']['tags']} "
        f"mutating={report['metadata']['mutating']}"
    )


def _print_flow_wiring(report: dict[str, Any]) -> None:
    print("flow_wiring — flow.chain, flow.fanout and flow.join")
    print(f"  chain / fanout:       {report['chain']} / {report['fanout']}")
    print(f"  groups:               {', '.join(report['groups'])}")
    print(f"  reviewed / allowed:   {report['reviewed']} / {report['allowed']}")
    print(f"  answer:               {report['answer']}")


def _print_quarantine(report: dict[str, Any]) -> None:
    print("quarantine — explicit marker, owner queue and disposition")
    print(f"  markers / receipts:   {report['marker_count']} / {report['receipts']}")
    print(f"  owner:                {report['owner']}")
    print(
        f"  status before/after:  {report['status_before']} -> {report['status_after']}"
    )
    print(f"  disposition actor:    {report['actor']} ({report['reason']})")
    print(f"  open after:           {report['open_after']}")


def _print_scenario(report: dict[str, Any]) -> None:
    print("scenario — trace-to-scenario extraction and verification")
    print(f"  trace / outcome:      {report['trace_id']} / {report['outcome']}")
    print(f"  redacted token:       {report['redacted_token']}")
    print(f"  written types:        {', '.join(report['written_types'])}")
    print(f"  verified answer:      {report['verified_text']}")
    print(f"  verified:             {report['verified']}")


async def _run(args: argparse.Namespace) -> int:
    provider = from_env() if args.llm else None
    if args.llm and provider is None:
        print("No LLM provider configured; the model scene uses the fallback.")
        print("Set OPENROUTER_API_KEY or OPENAI_BASE_URL in examples/tour/.env.")

    try:
        if args.scene in ("all", "state"):
            _print_state(await run_state())
        if args.scene in ("all", "reactive"):
            _print_reactive(await run_reactive())
        if args.scene in ("all", "durable"):
            _print_durable(await run_durable(args.db))
        if args.scene in ("all", "model"):
            _print_model(await run_model(provider))
        if args.scene in ("all", "resilience"):
            _print_resilience(await run_resilience())
        if args.scene in ("all", "hitl"):
            _print_hitl(await run_hitl())
        if args.scene in ("all", "keyed_resources"):
            _print_keyed_resources(await run_keyed_resources())
        if args.scene in ("all", "knowledge"):
            _print_knowledge(await run_knowledge_scene())
        if args.scene in ("all", "time_travel"):
            _print_time_travel(await run_time_travel())
        if args.scene in ("all", "events"):
            _print_events(await run_events())
        if args.scene in ("all", "conflicts"):
            _print_conflicts(await run_conflicts())
        if args.scene in ("all", "subflow"):
            _print_subflow(await run_subflow_scene())
        if args.scene in ("all", "map_reduce"):
            _print_map_reduce(await run_map_reduce_scene())
        if args.scene in ("all", "swarm"):
            _print_swarm(await run_swarm_scene())
        if args.scene in ("all", "replay"):
            _print_replay(await run_replay_scene())
        if args.scene in ("all", "experiment"):
            _print_experiment(await run_experiment_scene())
        if args.scene in ("all", "validate"):
            _print_validate(run_validate_scene())
        if args.scene in ("all", "memory"):
            _print_memory(await run_memory_scene())
        if args.scene in ("all", "catalog"):
            _print_catalog(await run_catalog_scene())
        if args.scene in ("all", "flow_wiring"):
            _print_flow_wiring(await run_flow_wiring())
        if args.scene in ("all", "quarantine"):
            _print_quarantine(await run_quarantine_scene())
        if args.scene in ("all", "scenario"):
            _print_scenario(await run_scenario_scene())
    finally:
        aclose = getattr(provider, "aclose", None)
        if aclose is not None:
            await aclose()
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m examples.tour.main")
    parser.add_argument("--scene", choices=SCENES, default="all")
    parser.add_argument(
        "--llm",
        action="store_true",
        help="use a provider from examples/tour/.env for the model scene",
    )
    parser.add_argument(
        "--db",
        default=None,
        help="keep the durable scene's SQLite session at this path",
    )
    args = parser.parse_args(argv)
    return asyncio.run(_run(args))


if __name__ == "__main__":
    raise SystemExit(main())
