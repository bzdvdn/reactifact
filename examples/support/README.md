# Northstar Support — a typed refund agent

A production-shaped support agent in one small package. It answers refund
questions over a local order book and refund policy, computes the refund in
plain Python, pauses for a manager when the amount is over the limit, and keeps
the whole decision path in the trace.

```text
Question
   ├── fetch_order (@tool) ─> Order ─┐
   └── retrieve_policy ─────> Policy ─┴─> decide ─> Decision ─┬─> Reply
                                                              └─> PendingQuestion (approval)
                                                                   └─> ApprovalDecision
                                                                        └─> Reply
```

There is no graph object and no `Command(goto=...)`: `FLOW.node(...)` mounts
typed nodes on artifact types, and `Join(Order, Policy, key=order_id)` waits for
the two pieces of one order. The refund amount comes from `Decision`; the
optional LLM only phrases the reply.

## Run

```bash
# CLI: auto-refund, manager approval, denial, not-found
.venv/bin/python -m examples.support.main

# same run, with an OpenAI-compatible provider from the environment
AI_BASE_URL=... AI_MODEL=... AI_API_KEY=... \
  .venv/bin/python -m examples.support.main --llm

# Web: chat UI + /traces + /contracts
.venv/bin/python -m examples.support.web
# open http://127.0.0.1:8000

# Tests (pytest)
.venv/bin/python -m pytest tests/test_support_example.py -q

# Microbenchmark: no model calls, trace vs no trace
.venv/bin/python -m examples.support.bench
```

The web console streams each pipeline stage ("Looking up the order…",
"Searching the refund policy…", "Waiting for manager approval…"), turns the
pending question into an approval card with the amount and policy citation, and
links the turn to `/traces?session_id=…`.

After a final reply the CLI also prints the compact audit receipt
(`context_sha256`, hash algorithm/canonicalization/scope, code/model/prompt
metadata, policy version and expectation manifest), and the web app serves the
full JSON:

```bash
curl -s http://127.0.0.1:8000/api/support/receipt/<session_id> | python -m json.tool
```

`examples/support/receipt.py` builds it with `reactifact.audit.build_report`:
the state hash stays separate from code/model/prompt/policy metadata, and the
pre-registered expectation manifest travels in the same receipt. Pass
`--receipt-json` to the CLI to print the full JSON receipt for each scenario
instead of the compact summary. The web console's decision-context panel links
to both the trace and `Receipt JSON`.

No API key is required. The provider is optional and only phrases the reply:
the amount and order id are still computed and checked by code. Pass `--llm` to
use the provider configured in the environment, or inject one directly:

```python
from examples.support.pipeline import build_app, build_chat

app = build_app(llm=my_provider)                 # ScenarioLab/tests
chat = build_chat(store=store, llm=my_provider)  # chat/web
```

## What the scenarios show

| Order | Situation | Result |
| --- | --- | --- |
| `ORD-1042` | delivered 6 days ago, $89 | auto-approved |
| `ORD-2087` | delivered 3 days ago, $349 | manager approval → approved on `yes` |
| `ORD-3301` | delivered 45 days ago | denied by the 30-day policy |
| `ORD-4410` | in transit | not ready for a refund |
| `ORD-9999` | unknown | honest "couldn't find order" reply |

## Structure

```text
support/
├── models.py       # Question, Order, Policy, Decision, Reply
├── services.py     # OrderRepository + PolicyBook + RefundLedger
├── steps.py        # fetch_order tool → policy → decide → ask/reply → finalize
├── pipeline.py     # FLOW, resources, Chat hooks
├── receipt.py      # audit receipt: build_report + compact summary
├── main.py         # offline CLI walkthrough
├── quarantine.py   # seed a QUARANTINE scenario for the review queue/UI
├── web.py          # FastAPI: chat + traces + contracts
├── web/index.html  # small support console
├── data/           # orders.json, policy.json, policy.md
└── bench.py        # runtime overhead (no model calls)
```

## 0.47 operator and reliability surfaces

- **Postgres effect ledger (opt-in).** `RefundLedger` selects
  `PostgresEffectLedger` when `SUPPORT_LEDGER_DSN` is set, otherwise it keeps
  the offline SQLite `EffectLedger`; install `reactifact[pg]` for the adapter.
  The same business-key/reserve-intent API is used by a worker fleet:
  `SUPPORT_LEDGER_DSN=postgresql://... <run command>`.
- **Quarantine review queue.** `python -m examples.support.quarantine` runs a
  focused `QUARANTINE` scenario (unsupported currency, `owner="team:payments"`,
  consumer `quarantine_policy="skip"`) and writes its trace to the support trace
  store. The support web app already mounts the trace router, so
  `/hitl?tab=quarantine` (alias `/quarantine`) shows the owner/status/age row
  and disposition form, while `reactifact quarantine
  examples/support/.reactifact/traces.db` prints the same queue for CI
  (`--fail-on-open`) and can record `--disposition`.
- **Contracts review view.** `/contracts` accepts the schema-v2 `review_view`
  query parameters (`/contracts?as_of=...&review_within=7d`); the same view is
  available headless via `reactifact contracts <module> --as-of ... --review-within ...`.
- The quarantine demo is separate from the five refund scenarios so the main
  walkthrough stays focused on amounts, approvals and receipts.

## Design notes

- **No mutable shared state.** Each node declares typed artifact inputs and
  returns typed artifacts (`Artifact`, `Linked`, `PendingQuestion`); the
  runtime compiles the effects into one atomic patch.
- **No manual routing.** The typed `fetch_order` tool and policy retrieval both
  react to `Question`; the join is declared by the key they share, not by an edge.
- **Tools are traceable.** `fetch_order` is a normal `@tool` with an injected
  `OrderRepository`; `/traces` shows its latency, status and output size next to
  the nested knowledge operations.
- **The model does not compute money.** `decide` is ordinary Python over
  `Order` and `Policy`; `Decision.reason` is what the reply cites. A model that
  drops the order id, returns another amount, or changes the numeric/currency
  tokens is ignored and the deterministic reply is used (`Reply.amount` always
  comes from `Decision.amount`). The validator compares the model text against
  the formatter's literal token multiset (including length and one currency unit
  per amount): `$1,000`, `€89.00`, repeated `$89.00`, bare `89.00` and locale
  variants like `$1.000` all fail closed.
- **Idempotency is business-keyed.** `Order`, `Policy` and `Decision` use
  stable order-scoped ids, and `Decision.refund_key` is `refund:{order_id}`.
  The same order asked about in two sessions—or after a policy version
  bump—yields the same external refund idempotency key instead of two credits.
  Auto-approved and manager-approved paths reserve an immutable intent row via
  `RefundLedger` (the in-memory `EffectLedger` recipe, keyed by
  `refund:{order_id}` with amount/currency payload) before returning the reply;
  attempts, the external payment call and the reconciler stay at the production
  payment boundary, and the demo makes no external call. `policy_version` stays
  in the Decision content hash and approval binding for audit, not in the
  ledger identity.
- **Human-in-the-loop is state.** The over-limit branch returns a
  `PendingQuestion(kind="approval")`; the approval recipe turns the next chat
  message into `ApprovalDecision`, and `finalize` closes the reply. No separate
  HITL endpoint. The pending question binds the exact `Decision` content hash
  (order, amount, currency, policy version) and a TTL from
  `policy.json` (`approval_ttl_seconds`) and stores the hash algorithm/
  canonicalization tags on the question itself, so `approval_state` hashes with
  the tag the question was created with. Pre-0.46 questions without tags are
  verified with the frozen `reactifact.legacy.canonical_json_v1` module and
  resolve to `legacy` rather than mass `stale`; missing binding/hash metadata
  or unsupported verifiers resolve to `unverifiable` (drain/re-ask by hand, never
  auto-approve), paired with a stable `ApprovalReasonCode` (`missing_hash`,
  `unsupported_canonicalization`, …) in `Reply.approval_reason_code` so alerts
  key on a token instead of the sentence; older rows without a code still read
  as `unverifiable`. `finalize` refuses stale/expired/unverifiable approvals
  instead of applying a recomputed amount. `Reply.approval_state` records
  `approved`/`rejected`/`stale`/`expired`/`legacy`/`unverifiable`, and
  `Reply.approval_hash_canonicalization` records the verifier tag used, so a
  re-check yields the same answer.
- **Stale approvals surface before `finalize`.** `pending_approval_state`
  checks the unanswered approval question against the current `Decision` hash,
  binding metadata and TTL; `terminal_reply`/`support_state` expose
  `approval_state` (`stale`/`expired`/`unverifiable`) and `stale: true`, and
  the web UI marks the approval card instead of waiting until the manager
  answers to discover the mismatch.
- **Rolling deploy order.** New pending questions write the hash tags together
  with the decision binding; the legacy read path is enabled only after old
  workers are drained, or once every writer emits tags. In a mixed fleet an old
  worker can write an untagged pre-0.46 hash while new code is reading, so
  `unverifiable`/`legacy` rows should be drained or re-asked rather than
  silently applied.
- **Trace, not logs.** `retrieve_policy` runs `knowledge.query` inside the
  turn, so `/traces` shows `knowledge.query` with nested embedding/index calls,
  the decision, the approval, and the reply provenance.
- **Receipt, not just a trace screenshot.** `receipt.py` turns any final
  `Reply` into an `AuditReport`: provenance entries/sources, `context_sha256`,
  `hash_algorithm` (`sha256`), `hash_canonicalization` (`canonical-json-v1`),
  `hash_scope`, `code_version`/`code_version_dirty`, model id/prompt version
  and `policy_version` metadata (outside the state hash). It also carries the
  pre-registered `ExpectationManifest` and any `ExpectationResult` artifacts.
- **Expectations are pre-committed control.** `decide` attaches two
  `ExpectationAction.BLOCK` checks (`refund-non-negative`,
  `refund-supported-currency`) using `Decision` as the model class, which
  resolves to the canonical `artifact_type_id` in the manifest/receipt. They
  are evaluated after the node returns and before its patch commits: a bad
  `Decision` never exists for downstream nodes, a valid run has the
  content-addressed manifest seeded before execution, and the receipt shows
  that exact manifest hash and canonical type id.
- **Demo dedupe, not production reconciliation.** `decide` returns `None` when
  a `Decision` for the order already exists, so a join that wakes twice commits
  once. That is an app-level single-run guard; a production flow that must
  react to a changed order or policy version should update a stable
  `decision:{order_id}` artifact or compare the existing content hash instead
  of skipping on `order_id` alone.

## Claims and proof

| Claim | Implementation | Test(s) |
| --- | --- | --- |
| Refund arithmetic is Python-owned; the model only phrases | `steps.py::decide`, `steps.py::_compose` | `test_auto_refund_links_the_decision_and_policy`, `test_negative_llm_paths_keep_decision_amount_and_order_id` |
| Refund idempotency is the business order key | `steps.py::refund_key`, `services.py::RefundLedger` | `test_decision_and_refund_key_are_stable_across_sessions`, `test_support_refund_ledger_records_business_key_intent` |
| Approval binds exact Decision hash + TTL and never auto-applies stale/unverifiable rows | `steps.py::_approval_problem`, `steps.py::finalize` | `test_approval_is_bound_to_decision_hash_and_expires`, `test_finalize_records_stale_approval_state_not_rejection`, `test_finalize_accepts_legacy_approval_and_marks_legacy_state`, `test_finalize_marks_unverifiable_approval` |
| Every `unverifiable` approval carries a registered reason code; pre-code rows stay `unverifiable` | `steps.py::_approval_problem`, `models.py::Reply`, `reactifact/recipes/approval/models.py` | `test_unverifiable_approval_carries_stable_reason_code`, `test_old_unverifiable_reply_fixture_stays_valid_without_reason_code` |
| A pending approval that no longer matches its Decision is surfaced `stale` before `finalize` | `steps.py::pending_approval_state`, `pipeline.py::terminal_reply`, `pipeline.py::support_state` | `test_pending_approval_is_surfaced_stale_before_finalize` |
| Frozen legacy canonicalizer/tag; current scheme tagged | `reactifact/legacy/canonical_json_v1.py`, `steps.py` | `tests/test_legacy_canonical.py`, approval tests above |
| Receipt states scope/algorithm/canonicalization/versions and policy metadata | `receipt.py`, `reactifact/audit.py` | `test_support_receipt_surfaces_pre_registered_expectations_and_versions`, `test_support_web_receipt_endpoint` |
| Expectations are pre-registered, checked pre-commit and surfaced in the receipt with canonical model type id | `pipeline.py::SUPPORT_EXPECTATIONS`, `reactifact/expectations/` | `test_support_receipt_surfaces_pre_registered_expectations_and_versions`, `test_support_expectation_blocks_unsupported_currency`, `tests/test_expectations.py` |
| Refund ledger can opt into `PostgresEffectLedger` via `SUPPORT_LEDGER_DSN`; the quarantine companion seeds an owner-tagged review queue row | `services.py::RefundLedger`, `quarantine.py::seed_quarantine` | `test_support_refund_ledger_can_opt_into_postgres_effect_ledger`, `test_support_quarantine_scenario_seeds_owned_review_queue` |

## Benchmark

On a laptop, `bench.py` reports roughly **1.7 ms median per run** without
tracing and **4.9 ms with SQLite trace export** for this pipeline (200 runs, no
LLM). The model is the real latency in production; this only measures the
runtime + local knowledge + trace overhead. Re-run it on your machine rather
than quoting these numbers.

## What to replace in production

- `OrderRepository` → your CRM/order API.
- `PolicyBook` → your real `KnowledgePipeline` (Qdrant/PgVector/Chroma + provider
  embeddings); the step interface stays the same.
- In-memory approval/session store → your `SessionStore` (SQLite/Postgres).
- `RefundLedger` SQLite file → set `SUPPORT_LEDGER_DSN` to use
  `PostgresEffectLedger` across workers (apply its schema migrations with
  `apply_postgres_ledger_migrations` / `POSTGRES_LEDGER_MIGRATIONS`).
- Refund side-effect dispatch → wrap the external payment call in
  `LedgerOutboxDispatcher` with `Outbox[RefundRequest]` (see
  `examples/outbox/ledger.py`); the demo's direct reserve keeps the offline
  walkthrough short.
- The optional LLM → your provider; keep `_compose`'s fallback on missing
  order id/amount and test a model that tries to change the amount.
- Audit receipts → already built in `examples/support/receipt.py`; in production
  set `REACTIFACT_CODE_VERSION`/`REACTIFACT_CODE_VERSION_DIRTY` (or pass
  `model_id`/`prompt_version`) so deployment markers are truthful. The receipt
  keeps `policy_version` in metadata, outside the state hash.
- Add auth around the FastAPI app and the trace/contracts routers; the example is
  intentionally local-first and unauthenticated.
