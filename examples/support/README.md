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
├── services.py     # OrderRepository + PolicyBook (knowledge retrieval)
├── steps.py        # fetch_order tool → policy → decide → ask/reply → finalize
├── pipeline.py     # FLOW, resources, Chat hooks
├── main.py         # offline CLI walkthrough
├── web.py          # FastAPI: chat + traces + contracts
├── web/index.html  # small support console
├── data/           # orders.json, policy.json, policy.md
└── bench.py        # runtime overhead (no model calls)
```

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
  bump—yields the same external refund idempotency key instead of two credits;
  the refund call (when you add one) must pass that key to the payment API and
  enforce a unique `(order_id, kind)` intent in its ledger. `policy_version`
  stays in the Decision content hash and approval binding for audit.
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
  auto-approve). `finalize` refuses stale/expired/unverifiable approvals instead
  of applying a recomputed amount. `Reply.approval_state` records
  `approved`/`rejected`/`stale`/`expired`/`legacy`/`unverifiable`, and
  `Reply.approval_hash_canonicalization` records the verifier tag used, so a
  re-check yields the same answer.
- **Rolling deploy order.** New pending questions write the hash tags together
  with the decision binding; the legacy read path is enabled only after old
  workers are drained, or once every writer emits tags. In a mixed fleet an old
  worker can write an untagged pre-0.46 hash while new code is reading, so
  `unverifiable`/`legacy` rows should be drained or re-asked rather than
  silently applied.
- **Trace, not logs.** `retrieve_policy` runs `knowledge.query` inside the
  turn, so `/traces` shows `knowledge.query` with nested embedding/index calls,
  the decision, the approval, and the reply provenance.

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
- The optional LLM → your provider; keep `_compose`'s fallback on missing
  order id/amount and test a model that tries to change the amount.
- Audit receipts → call `reactifact.audit.build_report` on the final `Reply`;
  set `REACTIFACT_CODE_VERSION` to the deployment git SHA and pass the policy
  version as receipt metadata.
- Add auth around the FastAPI app and the trace/contracts routers; the example is
  intentionally local-first and unauthenticated.
