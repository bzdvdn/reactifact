"""Prompt masking: send placeholders to the model, restore originals in the reply.

Masking is the third safety perimeter, next to guardrails (what may enter the
`Context`) and redaction (what may enter a trace): it decides what may leave
the process **for the model**. It is a provider wrapper, the same shape as
`CachingLLM`/`BudgetLLM`, so it covers `complete`, `stream` and `structured`
without touching the runtime or the steps:

    from reactifact import RuntimeResources
    from reactifact.masking import DictionaryDetector, MaskingLLM, RegexDetector

    resources = RuntimeResources(
        llm=MaskingLLM(
            provider,
            detectors=[
                DictionaryDetector({"ООО Ромашка": "org-a"}),
                RegexDetector(),
            ],
        ),
    )

Every PII span is replaced by a typed placeholder before the request leaves,
and every placeholder in the reply is restored before the step sees it, so the
`Context` always holds originals.

Design choices worth knowing:

- **Deterministic tokens.** A placeholder is
  ``[[KIND:hmac(scope, kind, value)]]``, so the same value gets the same token
  in every call of a scope. Nothing has to be remembered between calls: the
  reverse map only covers values that matched in *this* request, which keeps
  memory proportional to the prompt, not to the dictionary (10k or 1M terms).
- **Per-call vault.** An LLM can only echo tokens it was just sent, so a vault
  created for one request is enough to restore its reply. No session state, no
  TTL, no cross-tenant bleed.
- **Scope is explicit.** Tokens include the `scope` given at construction, so
  build one wrapper per tenant/turn when a process serves several principals;
  a shared instance gives the same value the same token across them.
- **Explicit storage.** `DictionaryDetector(storage="memory")` is the default;
  `storage="sqlite"` moves a large or dynamic term set out of the process
  (stdlib `sqlite3`, no extra dependency). Nothing switches implicitly.
- **Fail closed.** A limit breach raises `MaskLimitExceeded`; a `block` action
  raises `MaskBlocked` before the network call. Neither ever carries the
  sensitive value in its message.
- **The wrapper owns the wire format.** When a request contains placeholders,
  one short system hint is added so a production prompt does not have to
  mention them (`placeholder_hint=False` opts out).
- **JSON-aware restore.** With `response_format` set, placeholders are restored
  per JSON string value, so a dictionary term containing a quote cannot break
  the document.

Streaming is restored incrementally: `StreamUnmasker` holds back a trailing
partial token, so a placeholder split across chunks is still restored.

The policy is by kind, not by detector: `MaskingPolicy(actions={"api_key":
"block"})` blocks secrets, masks the rest. `allow` leaves a kind untouched.

What this does not do: it stops verbatim values from reaching the vendor, not
the model from inferring them. Tool arguments and `request.extra` are not
masked by default; only message contents are.

Layout: `placeholders` (spans, codec, vault, stream restorer), `detectors`
(regex, dictionary), `policy` (action per kind, overlap resolution), `provider`
(the wrapper), `errors`.
"""

from __future__ import annotations

from .detectors import DictionaryDetector, MaskStorage, RegexDetector
from .errors import MaskBlocked, MaskingError, MaskLimitExceeded
from .placeholders import (
    Detector,
    MaskVault,
    PlaceholderCodec,
    Span,
    StreamUnmasker,
)
from .policy import MaskAction, MaskEvent, MaskingPolicy
from .provider import PLACEHOLDER_HINT, MaskingLLM

__all__ = [
    "Detector",
    "DictionaryDetector",
    "MaskAction",
    "MaskBlocked",
    "MaskEvent",
    "MaskLimitExceeded",
    "MaskStorage",
    "MaskVault",
    "MaskingError",
    "MaskingLLM",
    "MaskingPolicy",
    "PLACEHOLDER_HINT",
    "PlaceholderCodec",
    "RegexDetector",
    "Span",
    "StreamUnmasker",
]
