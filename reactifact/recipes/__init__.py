"""Off-the-shelf building blocks for agents — reactive patterns and helpers.

These are not core primitives (Context/Artifact/Patch/Step stay minimal, the
constitution's primitives-first rule). Instead they are ready-made patterns that
keep reappearing across agent codebases and the bundled examples:

- `llm_step` — a typed `Flow` node for one structured LLM call: typed input →
  `structured_llm` → typed output with stable ids and `derived_from`
  provenance — see `recipes.llm`;
- `find` / `find_all` — pick the typed artifact(s) out of a produce's
  `inputs` without repeating `next(... isinstance ...)` — see `recipes.inputs`;
- `add_scoped_cleanup` / `add_keyed_cleanup` / `add_cleanup_plan` /
  `add_ephemeral_cleanup` / `add_prefixed_cleanup` — typed Flow builders that
  delete a turn's/thread's "scratch" artifacts once a terminal artifact exists,
  by type/scope or stable ids (§24, §42) — see `recipes.cleanup`;
  `add_seed_identity` — per-request data (an authenticated user, a tenant id,
  ...) into a turn via a `contextvars.ContextVar` set right before
  `Chat.stream()`/`.invoke()`, written as an ordinary artifact instead of a
  `resources`-side dict (§24, §42); `add_seed_request` is the same for a typed
  value carried in `CurrentRequest` — see `recipes.identity`;
- `add_search_sources` / `search_sources` — query all configured sources and
  emit ranked, idempotent `SourceRef`s tagged with an owner (§8, §24, §42) —
  see `recipes.search`;
- `add_materialize_doc` — lazily resolve a `SourceRef` into a document with a
  provenance edge; `doc_type=`, `refresh=`, `on_error=` keep the simple case
  short (§6, §34) — see `recipes.resolve`;
- `add_status_transition` / `StatusState` — a typed Flow node that
  deterministically advances an artifact's `status` lifecycle driven by a pure
  `next_status(state)` over key-scoped inputs (§67, §69) — see
  `recipes.status`;
- `PlanExecute` / `add_plan_execute` — sequential plan → execute → finish:
  ordering, gating each step on its predecessor's result, and completion
  detection owned by the recipe; domain supplies `plan`/`execute_step`/`finish`
  (§24, §42, §69) — see `recipes.plan_execute`;
- `Router` / `ApprovalGate` with `add_router` / `add_approval_gate` — classify
  a request into a route with a deterministic fallback, and ask a human to sign
  off on a report before finalizing it (§60, §67) — see `recipes.supervisor`;
- `ApprovalIntent` / `ApprovalDecision` / `classify_approval` with
  `add_approval_interpreter` / `add_approval_clarifier` — turn a free-text human
  approval into an explicit, auditable decision (typed yes/no first, LLM only
  as a fallback, ambiguity never auto-approves) — see `recipes.approval`;
- `ReflectionLoop` / `add_reflection_loop` — generate → critique → regenerate:
  round-capping, the accept threshold, and completion detection owned by the
  recipe; domain supplies `draft`/`critique`/`rewrite`/`finish` (§24, §42, §69)
  — see `recipes.reflection`;
- `MemoryStore` — namespaced cross-session facts with `remember`/`recall`,
  artifact provenance, TTL, keyword search and an optional post-commit index
  (`remember_later` → `dispatcher=MemoryStore.dispatch`) (§27) — see
  `recipes.memory_store`;
- `add_window_summarizer` / `add_window_pruner` / `llm_summarizer` — bounded
  conversation memory: periodic summarization + pruning as typed Flow
  builders, domain owns the summarizer callback and the summary artifact
  shape (§27, §37) — see `recipes.memory`;
- `Conversation` / `ConversationMessage` / `add_message` / `create_turn` /
  `transcript` — a canonical multi-turn conversation (an append helper + a
  renderer to provider `Message`s), generic over *your* message model (any
  model with `role`/`text`; `ConversationMessage` is the default). For an app
  that already has separate question/answer types, `Transcript` + `MessageSpec`
  render several typed turns into one `Message` list instead (§27, §37) — see
  `recipes.conversation`;
- `add_rolling_digest_summarizer` / `llm_digest_summarizer` — the other
  bounded-memory shape: one growing digest that folds in whatever falls out of
  the raw window (instead of `add_window_summarizer`'s per-round checkpoints),
  and prunes the folded messages itself (§27, §37) — see `recipes.memory`;
- `keyword_score` / `stem_words` — deterministic text scoring without
  embedders (English and Russian) — see `recipes.text`;
- `changed_fields` / `earliest_stage` / `downstream_fields` — the
  "change → rebuild" model for multi-stage flows — see `recipes.rollback`;
- `Skill` / `load_skills` / `match_skills` — keyword-triggered instruction
  snippets (Claude-Skills-shaped: name/description frontmatter + body) loaded
  into a prompt when their description matches the situation — see
  `recipes.skills`;
- `map_reduce` / `MapTask` / `MapResult` / `MapReduced` — fan out independent
  map work, then reduce once all results are in — see `recipes.map_reduce`;
- `swarm` / `Handoff` — peer-to-peer handoff loop with a terminal answer or a
  bounded cycle — see `recipes.swarm`;
- `EffectLedger` / `PostgresEffectLedger` — business-key immutable intents,
  attempts, reconciliation and pruning for external effects; `LedgerOutboxDispatcher`
  composes the ledger with core `Outbox` (optional production companion) — see
  `recipes.effect_ledger` and `recipes.outbox`;
- `run_tool_loop` / `ToolLoopResult` / `ToolObservation` — deprecated
  compatibility exports for the pre-0.45 function API; the canonical
  `ToolLoop` class now lives in core `reactifact.tools`.

Deterministic where it can be, LLM-free by design; expose the domain hook.
Extend by adding a module here (the package stays import-surface-flat).
"""

from __future__ import annotations

from ..tools.native import (
    looks_like_tool_markup,
    parse_textual_tool_calls,
    parse_tool_calls_with_textual,
)
from .agent import create_tool_agent
from .approval import (
    APPROVAL_KINDS,
    APPROVAL_REASON_CODES,
    Approval,
    ApprovalDecision,
    ApprovalIntent,
    ApprovalPolicy,
    ApprovalReasonCode,
    ApprovalState,
    add_approval_clarifier,
    add_approval_interpreter,
    classify_approval,
)
from .cleanup import (
    add_cleanup_plan,
    add_ephemeral_cleanup,
    add_keyed_cleanup,
    add_prefixed_cleanup,
    add_scoped_cleanup,
)
from .context_budget import (
    HeuristicTokenCounter,
    TokenBudgetHistoryCompactor,
    TokenCounter,
    add_token_budget_compactor,
    history_tokens,
    message_tokens,
    truncate_to_tokens,
)
from .conversation import (
    Conversation,
    ConversationMessage,
    MessageSpec,
    Transcript,
    TranscriptEntry,
    TurnContext,
    TurnFacts,
    add_message,
    add_turn_context,
    conversation_state,
    create_turn,
    looks_like_follow_up,
    transcript,
    turn_count,
)
from .effect_ledger import (
    POSTGRES_LEDGER_DDL,
    POSTGRES_LEDGER_MIGRATIONS,
    EffectAttempt,
    EffectIntent,
    EffectLedger,
    EffectLockTimeout,
    EffectOperationLocked,
    IntentStatus,
    LedgerMigration,
    PostgresEffectLedger,
    PruneReport,
    apply_postgres_ledger_migrations,
    postgres_ledger_ddl,
)
from .identity import add_seed_identity, add_seed_request
from .inputs import correlation_id_of, find, find_all
from .llm import llm_step
from .map_reduce import (
    MapPlan,
    MapReduced,
    MapReduceResult,
    MapResult,
    MapTask,
    map_reduce,
)
from .memory import (
    add_rolling_digest_summarizer,
    add_window_pruner,
    add_window_summarizer,
    llm_digest_summarizer,
    llm_summarizer,
)
from .memory_store import MemoryHit, MemoryRecord, MemoryStore, record_hash
from .observation_store import (
    InMemoryObservationStore,
    ObservationStore,
    ObservationStoreCompactor,
    make_observation_read_tool,
)
from .outbox import LedgerOutboxDispatcher
from .plan_execute import PlanExecute, add_plan_execute
from .reflection import ReflectionLoop, add_reflection_loop
from .resolve import add_materialize_doc
from .rollback import changed_fields, downstream_fields, earliest_stage
from .search import add_search_sources, search_sources, source_ref_id
from .skills import Skill, load_skills, match_skills
from .status import StatusState, add_status_transition
from .supervisor import ApprovalGate, Router, add_approval_gate, add_router
from .swarm import Handoff, SwarmCycle, SwarmError, SwarmLimit, SwarmResult, swarm
from .text import EN_STOPWORDS, keyword_score, stem, stem_words
from .tool_loop import ToolLoopResult, ToolObservation, run_tool_loop

__all__ = [
    # agent / approval
    "create_tool_agent",
    "APPROVAL_KINDS",
    "APPROVAL_REASON_CODES",
    "Approval",
    "ApprovalDecision",
    "ApprovalGate",
    "ApprovalIntent",
    "ApprovalPolicy",
    "ApprovalReasonCode",
    "ApprovalState",
    "add_approval_clarifier",
    "add_approval_gate",
    "add_approval_interpreter",
    "add_router",
    "add_cleanup_plan",
    "add_ephemeral_cleanup",
    "add_keyed_cleanup",
    "add_prefixed_cleanup",
    "add_scoped_cleanup",
    "add_seed_identity",
    "add_seed_request",
    "add_status_transition",
    "classify_approval",
    # inputs, cleanup, identity
    "add_seed_identity",
    "add_seed_request",
    "add_status_transition",
    "correlation_id_of",
    "EffectAttempt",
    "EffectIntent",
    "EffectLedger",
    "EffectLockTimeout",
    "EffectOperationLocked",
    "IntentStatus",
    "LedgerMigration",
    "POSTGRES_LEDGER_DDL",
    "POSTGRES_LEDGER_MIGRATIONS",
    "PostgresEffectLedger",
    "LedgerOutboxDispatcher",
    "PruneReport",
    "apply_postgres_ledger_migrations",
    "postgres_ledger_ddl",
    "find",
    "find_all",
    # search / resolve
    "add_materialize_doc",
    "add_search_sources",
    "search_sources",
    "source_ref_id",
    # status / rollback
    "StatusState",
    "add_status_transition",
    "changed_fields",
    "downstream_fields",
    "earliest_stage",
    # plan / reflection / routing
    "PlanExecute",
    "add_plan_execute",
    "add_reflection_loop",
    "ReflectionLoop",
    "Router",
    "add_approval_gate",
    "add_router",
    # memory / conversation
    "Conversation",
    "ConversationMessage",
    "MessageSpec",
    "MemoryHit",
    "MemoryRecord",
    "MemoryStore",
    "record_hash",
    "ObservationStore",
    "InMemoryObservationStore",
    "ObservationStoreCompactor",
    "make_observation_read_tool",
    "Transcript",
    "TranscriptEntry",
    "TurnContext",
    "add_turn_context",
    "add_rolling_digest_summarizer",
    "add_token_budget_compactor",
    "HeuristicTokenCounter",
    "TokenBudgetHistoryCompactor",
    "TokenCounter",
    "history_tokens",
    "message_tokens",
    "truncate_to_tokens",
    "add_window_pruner",
    "add_window_summarizer",
    "TurnFacts",
    "looks_like_follow_up",
    "add_message",
    "conversation_state",
    "create_turn",
    "llm_digest_summarizer",
    "llm_summarizer",
    "transcript",
    "turn_count",
    # map-reduce / swarm
    "Handoff",
    "MapPlan",
    "MapReduceResult",
    "MapReduced",
    "MapResult",
    "MapTask",
    "SwarmCycle",
    "SwarmError",
    "SwarmLimit",
    "SwarmResult",
    "map_reduce",
    "swarm",
    # text / skills
    "EN_STOPWORDS",
    "Skill",
    "keyword_score",
    "load_skills",
    "match_skills",
    "stem",
    "stem_words",
    # deprecated tool-loop compatibility
    "ToolLoopResult",
    "ToolObservation",
    "run_tool_loop",
    "llm_step",
    "looks_like_tool_markup",
    "parse_textual_tool_calls",
    "parse_tool_calls_with_textual",
]
