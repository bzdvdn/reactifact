# Trust & safety — guardrails, masking, authorization, quota

Four opt-in layers, all configured on `RuntimeResources`. None change behavior
by default. Guardrails, authorization and quota run at **artifact boundaries and
resource access** (reactifact's typed state), so they are deterministic and
testable. Prompt masking is the one layer at the model boundary, because that is
where data leaves the process.

## Guardrails — `reactifact.guardrails`

Validate/rewrite an artifact's data *before the runtime commits it*. Every
`Create`/`Update` an agent produces is checked; a violation blocks the turn or
redacts the data.

```python
# not-run: illustrative
from reactifact import RuntimeResources
from reactifact.guardrails import GuardrailPolicy, InjectionGuardrail, PIIGuardrail
from reactifact.redaction import RegexRedactor

resources = RuntimeResources(
    guardrails=GuardrailPolicy(
        [PIIGuardrail(redactor=RegexRedactor()), InjectionGuardrail()],
        on_violation="block",  # or "flag"
    ),
)
```

- A guardrail is any object with `name` and
  `check(data, context) -> GuardrailDecision`.
- `GuardrailDecision.action`: `allow`, `redact` (with `data=`), `violation`
  (defer to the policy), or `block`/`flag` (override the policy).
- Built-ins: `PIIGuardrail` (any `Redactor`), `InjectionGuardrail`,
  `DenyListGuardrail`, `SizeGuardrail`, and the generic `PatternGuardrail`.
- A `block` raises `GuardrailViolation` out of `arun()` (or drops that
  generation with `isolate_errors=True`); `flag` records a metric
  (`reactifact_guardrail_triggered_total`) and lets it through.
- Guardrails run on **agent-produced** artifacts. To screen a seeded input,
  call `policy.evaluate(data, context)` yourself before `context.create(data)`.

## Prompt masking — `reactifact.masking`

Guardrails and `Redactor` decide what may enter the `Context` and a trace;
masking decides what may leave **for the model**. It is an `LLMProvider`
wrapper, so it covers `complete`, `stream` and the inherited `structured()`:

```python
import asyncio

from reactifact import LLMRequest, Message
from reactifact.masking import DictionaryDetector, MaskingLLM, RegexDetector
from reactifact.providers import FakeLLM, LLMResponse

sent: list[str] = []


class Echo(FakeLLM):
    async def complete(self, request: LLMRequest) -> LLMResponse:
        sent.append(request.messages[-1].content)
        return LLMResponse(text=request.messages[-1].content)


llm = MaskingLLM(
    Echo(),
    detectors=[
        DictionaryDetector({"Acme Corp": "acme"}, kind="org"),
        RegexDetector(),
    ],
)
reply = asyncio.run(llm.chat([Message.user("Mail anna@acme.example about Acme Corp")]))

assert reply is not None
assert "anna@acme.example" not in sent[0]   # the vendor sees placeholders
assert "[[ORG:acme]]" in sent[0]
assert "anna@acme.example" in reply.text   # the step gets the originals
```

- `DictionaryDetector(terms, kind=...)` matches exact terms (people, companies,
  projects); a mapping value becomes the placeholder label. `RegexDetector()`
  defaults to the conservative `reactifact.redaction` patterns (email, SSN,
  IBAN, bearer tokens, API keys); pass `patterns=[(kind, regex)]` for phones.
- `MaskingPolicy(actions={...})` chooses per kind: `mask` (default), `allow`
  (send as is — e.g. a department the answer needs), `block` (raise
  `MaskBlocked` before the network call).
- Tokens are deterministic per `scope` (`[[ORG:acme]]`, `[[EMAIL:7f3a91]]`), so
  history re-masked next turn keeps the same placeholders; the reverse map is
  per request and only holds values that matched — memory scales with the
  prompt, not the dictionary. `storage="sqlite"` moves a large term set out of
  the process.
- `scope` is fixed at construction: build one wrapper per tenant/turn when a
  process serves several principals. A shared instance gives the same value the
  same token across tenants; the reverse map is per request either way.
- The wrapper adds one short system hint when a request contains placeholders
  ("copy them verbatim"), so the application's prompt stays about its task;
  `placeholder_hint=False` opts out.
- `close_detectors=True` (default) closes detectors that expose `close()` on
  `aclose()` — a sqlite store does not leak. Set it off when one detector is
  shared with another wrapper.
- Compose it **outside** the cache so the cache key holds placeholders:
  `MaskingLLM(CachingLLM(provider))`.

It stops verbatim values from reaching the vendor, not the model from inferring
them, and it does not cover `request.extra` or tool arguments. Runnable
walkthrough: `examples/masking` (`python -m examples.masking --live`).

## Authorization — `reactifact.authz`

A `Principal` (who the run acts for) plus an `Authorizer` policy gating the
points that matter: running an agent, and creating/updating/deleting artifact
types (plus tool execution — see below).

```python
# not-run: illustrative
from reactifact import RuntimeResources
from reactifact.authz import PermissionPolicy, Principal

resources = RuntimeResources(
    principal=Principal(id="alice", capabilities=("analyst",)),
    authorizer=PermissionPolicy(
        {"analyst": {"run:*", "create:Answer"}},
        default_allow=False,  # anonymous principals are denied
    ),
)
```

- `PermissionPolicy.grants` maps a capability to `"action:resource"` patterns
  (`"run:*"`, `"create:*"`, `"*"`); a principal is allowed when any of its
  capabilities matches.
- Enforced by the runtime on `run` (agent name) and `create`/`update`/`delete`
  (artifact type), and by the tool loop on `execute` (tool name).
- A step checks with the injected `access: Access` collaborator:
  `access.can("read", id)` for a branch, `access.require("read", id)` to raise.
  It wraps `resources.authorize`/`require_authorized`; with no authorizer,
  `can` is always true and `require` is a no-op.
- Denial raises `AuthorizationError` (a `PermissionError`) from `arun()`.

## Quota — `reactifact.quota`

A `Budget` bounds one turn; a **quota** bounds a principal across turns: total
tokens, cost or calls within a rolling window.

```python
# not-run: illustrative
from reactifact import RuntimeResources
from reactifact.authz import Principal
from reactifact.quota import Quota, QuotaTracker

resources = RuntimeResources(
    principal=Principal(id="acme"),
    quota=QuotaTracker(Quota(max_tokens=1_000_000, window_seconds=86_400)),
)
```

- The runtime checks the principal's quota at the start of each turn; an
  exhausted key sets `RunOutcome.QUOTA_EXCEEDED` and runs nothing. Usage is
  counted for the turn via `QuotaLLM` (cache hits are not charged).
- The default store is in-process — like LangChain's `InMemoryRateLimiter`, it
  does not coordinate across workers. Pass `store=` (the tiny `QuotaStore`
  protocol) backed by shared state for a cluster.

## Composing

All four live on one `RuntimeResources` and stack with `Budget`, `Metrics`,
`Redactor`, `Verify` and the approval gate. `MetricsTracer` records guardrail
triggers and quota-exceeded runs alongside everything else, so “why was this
turn blocked” is answerable from the same observability data.
