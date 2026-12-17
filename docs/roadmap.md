# Roadmap

reactifact is pre-1.0, one maintainer. This page is the honest current state of
"what's next" — not a wishlist. See
[CHANGELOG.md](https://github.com/bzdvdn/reactifact/blob/master/CHANGELOG.md)
for what's already shipped, release by release.

_Last reviewed: 2026-12-17._

## Now

- **0.41 — semantics, durability, safety and provider hardening (no breaking
  changes).** The release pins the execution contract (scheduler ordering,
  budget deadlines, crash/resume, at-least-once/outbox idempotency, canonical
  hashing, replay, branch/merge, storage migrations), guardrail/authz/quota/
  masking surfaces, crash-atomic append-log compaction, persisted outbox
  failure state, a 0.40 storage fixture corpus + live Postgres CI tier, and
  provider conformance fixes (usage normalization, stream `finish_reason`,
  per-call headers, retry semantics). All documented submodule `__all__` sets
  remain pinned by `tests/test_public_api.py`; see the
  [0.40 migration guide](en/migration-0.40.md) for the last breaking upgrade.
- **Prepare 0.42 — 1.0 release candidate (no breaking changes).** Finish the
  migration guide from 0.x, wheel/template smoke tests, documentation and
  benchmark-free quickstart polish, and collect the first external case studies.
- **Collect feedback from 0.40/0.41 users.** The support refund example,
  knowledge layer and contract/trace surfaces are the reference path. The next
  minor release must stay breaking-free before 1.0.
- **Keep the design docs current.** `docs/constitution.md` is historical; the
  current model is documented in [Concepts](en/concepts.md),
  [Why reactifact](en/why-reactifact.md) and [API](en/api.md). Accepted
  decisions live in [Architecture decisions](decisions/README.md).
- **Keep the example set small.** The two flagship walkthroughs are
  `examples/support` (HITL, tools and trace) and `examples/fintech_audit`
  (computed answer, citations and deterministic replay); the other examples
  stay reference demos rather than a maintained catalogue.
- **MCP hardening** (transport coverage and real-server tests) before adding
  new integration surfaces.

## Next

- **0.42 — 1.0 release candidate (no breaking changes).** See the current
  preparation focus above.
- **Stable 1.0** — freeze the public API surface and commit to SemVer 1.x. The
  surface has three stability tiers:
  - **Core** (frozen hardest): `Context`/`Artifact` (frozen handle + version
    store)/`Effects`/`Patch`/`Step`/`Group`/`Source`/`Provenance`/HITL
    (`PendingQuestion`, `human.ask`/`resume`), plus `RuntimeResources`'s own
    extension points — `context_builder` (`reactifact.context_builder`) and
    `verification_threshold` (`reactifact.verify`) count as core because
    they're config surface _on_ a core object, not a separable add-on.
  - **"In the box"** (stable, evolves faster than core): `Tool`/`ToolUse`/
    `ToolUseHITL` (including the destructive-tool approval gate),
    `reactifact.tools.native`, `reactifact.tools.agent.AgentAsTool`, `verify.Verify`'s metric
    surface, MCP, A2A, tracing/observability, providers, knowledge, quick,
    masking, web and testing. Same SemVer discipline, a lower bar for additive
    capability.
  - **Recipes** (`reactifact.recipes`, [docs/en/recipes.md](en/recipes.md)) —
    frozen at 1.0, explicitly the layer meant to keep growing fastest post-1.0;
    new recipes are additive, framework-internal moves stay off their public
    surface.

- **Post-1.0 additive work** — more `Source`/`Connector` implementations (SQL,
  direct APIs, keyword search), a first-party dispatcher/relay recipe or
  optional package if real demand appears, and richer receipt/audit export
  formats. New integrations live outside the core package.

## Non-goals (for now)

Carried over from
[docs/en/comparison.md](en/comparison.md#where-reactifact-is-not-the-right-choice)
— worth repeating here since a roadmap page is where people look for the
opposite promise:

- **No managed hosting / SaaS platform.** reactifact is a library; there is no
  hosted execution or UI for non-engineers planned.
- **No large pre-built agent/tool marketplace.** The `Source` and MCP
  abstractions stay small and composable rather than growing a plugin
  ecosystem to compete on integration count.
- **No distributed/worker-pool runtime before 1.0.** The current contract is
  single-process with durable sessions and an optional outbox dispatcher;
  scale-out, if it comes, belongs in a separate optional package.

## Contributing to the direction

Roadmap changes and feature discussion happen in
[GitHub Discussions](https://github.com/bzdvdn/reactifact/discussions), not
silently in code. If something here looks wrong or missing, open one.
