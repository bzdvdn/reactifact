# Trust & safety

Four opt-in, library-level layers for running reactifact with untrusted input
and multiple principals. The guardrail, authorization and quota layers act on
**typed artifacts and resource access**, so they are deterministic and
testable. Prompt masking is the one layer at the model boundary, because that
is where data leaves the process. Everything is off by default.

## Guardrails

A guardrail validates or rewrites an artifact's data *before the runtime commits
it*. Every `Create`/`Update` an agent produces is checked:

```python
from reactifact import RuntimeResources
from reactifact.guardrails import GuardrailPolicy, InjectionGuardrail, PIIGuardrail
from reactifact.redaction import RegexRedactor

resources = RuntimeResources(
    guardrails=GuardrailPolicy(
        [PIIGuardrail(redactor=RegexRedactor()), InjectionGuardrail()],
        on_violation="block",          # or "flag"
    ),
)
```

A guardrail is any object with `name` and `check(data, context) ->
GuardrailDecision`. The decision is `allow`, `redact` (with the replacement
`data`), `violation` (defer to the policy's `on_violation`), or `block`/`flag`
(override the policy for that guardrail). Built-ins:

| Guardrail | Checks |
| --- | --- |
| `PIIGuardrail(redactor=…)` | redacts PII in string fields via any `Redactor` |
| `InjectionGuardrail()` | a conservative prompt-injection lexicon |
| `DenyListGuardrail(patterns, …)` | caller-supplied deny list |
| `SizeGuardrail(max_chars, field=…)` | an input length cap |
| `PatternGuardrail(patterns, …)` | the generic regex form |

`block` raises `GuardrailViolation` out of `arun()` (or drops that generation
under `isolate_errors=True`); `flag` records
`reactifact_guardrail_triggered_total` and lets the artifact through. Redaction
runs in order, so a `PIIGuardrail` can scrub text before an `InjectionGuardrail`
sees it. Guardrails apply to agent-produced artifacts; call
`policy.evaluate(data, context)` yourself to screen a seeded input.

## Prompt masking

Guardrails decide what may enter the `Context`; masking decides what may leave
the process **for the model**. It is a provider wrapper (the same shape as
`CachingLLM`/`BudgetLLM`), so it covers `complete`, `stream` and `structured`
for every provider:

```python
from reactifact.masking import (
    DictionaryDetector,
    MaskingLLM,
    MaskingPolicy,
    RegexDetector,
)

resources = RuntimeResources(
    llm=MaskingLLM(
        provider,
        detectors=[
            DictionaryDetector({"ООО Ромашка": "org-a"}),
            RegexDetector(),                     # email, SSN, IBAN, keys
        ],
        policy=MaskingPolicy(actions={"api_key": "block"}),
    ),
)
```

Each match becomes a typed placeholder (`[[EMAIL:ab12cd34]]`) before the
request leaves, and the reply is restored before the step sees it, so
artifacts and the session keep originals. Tokens are deterministic per
`scope`, so history masked again on the next turn keeps the same placeholders,
and the per-call reverse map only covers values that matched — memory grows
with the prompt, not with the dictionary (10k or 1M terms).

`scope` is fixed when the wrapper is built. A process that serves several
tenants should build one `MaskingLLM` per tenant (or per turn through a
resources factory): a shared instance gives the same value the same token
across tenants, which the vendor could correlate. The reverse map is per call,
so unmasking never crosses tenants.

`DictionaryDetector` matches normalized word n-grams (not a naive trie) and
picks storage explicitly: `storage="memory"` (default) or `storage="sqlite"`
for a term set that is very large or shared. `MaskingPolicy` is per kind:
`allow` sends as is, `mask` substitutes (the default), `block` raises
`MaskBlocked` before the network call. `system` messages are skipped by
default, so placeholder examples in a prompt survive.

Compose masking **outside** the cache, so the cache key holds placeholders:

```python
llm = MaskingLLM(CachingLLM(BudgetLLM(provider)))
```

The wrapper adds one short system hint when a request actually contains
placeholders ("copy them verbatim"), so the application's prompt stays about
its task. Pass `placeholder_hint=False` when the application manages that
itself, or a string to replace the text. `verify` re-scans masked text and is
on by default; with a very large dictionary and a long history that doubles
detection cost, so measure before turning it off.

It stops verbatim values from reaching the vendor; it does not stop the model
from inferring them, and it does not cover `request.extra` or tool arguments.
Use it together with `PIIGuardrail` (boundary) and `Redactor` (traces).

Runnable, offline: `python -m examples.masking` (`examples/masking/`).
Add `--live` to send the masked directory to a real provider from
`OPENROUTER_API_KEY`/`OPENAI_BASE_URL` and check the wire by eye.

## Authorization

A `Principal` (the user/tenant/service a run acts for) plus a policy gating what
it may do:

```python
from reactifact.authz import PermissionPolicy, Principal

resources = RuntimeResources(
    principal=Principal(id="alice", capabilities=("analyst",)),
    authorizer=PermissionPolicy(
        {"analyst": {"run:*", "create:Answer"}},
        default_allow=False,           # anonymous principals are denied
    ),
)
```

`PermissionPolicy.grants` maps a capability to `"action:resource"` patterns
(`"run:*"`, `"create:*"`, `"*"`). The runtime enforces `run` (agent name) and
`create`/`update`/`delete` (artifact type); the tool loop enforces `execute`
(tool name); a step checks with the injected `access: Access` —
`access.can("read", id)` to branch or `access.require("read", id)` to raise.
Denial raises `AuthorizationError`.

### Tool policy and approvals

`ToolLoop(tool_policy=...)` adds a declarative policy check in front of
`guard_tool`; it is local to the loop and uses the same `Context` authorizer
when present:

```python
from reactifact.tools import DefaultToolPolicy, ToolLoop

loop = ToolLoop(
    system="...",
    tools=[read_file, delete_file],
    tool_policy=DefaultToolPolicy(),
)

# explicit knobs when the loop owns approval handling:
policy = DefaultToolPolicy(
    allow_destructive=True,             # let destructive tools run anyway
    require_approval_for_mutating=True, # ask for mutating tools too
    respect_authz=True,                 # default: deny when authorizer says no
)
```

Each check returns a `ToolPolicyDecision(action="allow"|"deny"|"approve",
reason=, code=, policy=)`. `DefaultToolPolicy` reads `Tool.destructive`,
`Tool.requires_approval` and `Tool.mutating` metadata; a denial returns
`FORBIDDEN`, a tool needing approval returns `APPROVAL_REQUIRED`. In the
blocking loop both appear as a failed `TOOL_BLOCKED` observation whose reason
starts with the code, and every decision is recorded as a `tool_policy` trace
decision (for audit/`--why`). Custom policies implement
`evaluate(tool, call, context)` sync or async; `policy_guard(policy)` adapts
one to a plain `guard_tool`-shaped async hook.

In HITL tool flows, pass the same policy to `ToolUseHITL(tool_policy=...)` or
`create_tool_agent(..., hitl=True, tool_policy=...)` (`tool_policy` is rejected
with `hitl=False`). The policy owns the approval gate there: `"allow"` runs the
call — including destructive tools the policy explicitly allows — `"deny"`
becomes a model-facing blocked `Observation` (`FORBIDDEN: ...` or the custom
code) without executing the tool, and `"approve"` creates a
`PendingQuestion(kind="approve")` carrying the policy code/reason in `notes`
(`policy`, `policy_action`, `policy_code`, `policy_reason`) and in the question
text. A human `yes`/`{"approved": true}` resumes and runs the call; a denial
returns "not approved" to the model. Each evaluation is recorded as a
`tool_policy` trace decision with `tool`, `call_id`, `action`, `code`, `policy`,
`query_id` and `step`.

## Quota

A `Budget` bounds a single turn; a quota bounds a principal across turns:

```python
from reactifact.quota import Quota, QuotaTracker

resources = RuntimeResources(
    principal=Principal(id="acme"),
    quota=QuotaTracker(Quota(max_tokens=1_000_000, window_seconds=86_400)),
)
```

The runtime checks the quota at the start of each turn; an exhausted key sets
`RunOutcome.QUOTA_EXCEEDED` and runs nothing. Usage is counted through the turn
via `QuotaLLM` (cache hits are not charged). The default store is in-process —
like LangChain's `InMemoryRateLimiter`, it does not coordinate across workers;
pass `store=` (the tiny `QuotaStore` protocol) backed by shared state for a
cluster.

## Relationship to the other primitives

`Redactor` (trace redaction) and the destructive-tool approval gate predate this
layer and still work on their own; trust & safety composes them into a policy
surface and adds authorization and quota. `MetricsTracer` records guardrail
triggers and quota-exceeded outcomes, so “why was this turn blocked” is
answerable from the same traces and metrics as everything else.


## Optional sandbox for untrusted code

The guardrails, masking, authorization and quota layers above govern *artifacts
and resources*; they do not isolate arbitrary code execution. Local `Tool`s and
Flow nodes run in-process and should be trusted. For model-generated or
untrusted commands use the optional [sandbox](sandbox.md) boundary
(`reactifact.sandbox`): a backend-neutral `SandboxBackend`, fail-closed policy,
`SandboxTool` and trace recording. It never falls back to local execution.
