"""Canonical JSON and versioned content hashing for portable artifacts.

A single canonicalization contract so artifacts, envelopes and external
systems agree on bytes before they agree on hashes:

- `canonical_json` — sorted keys, compact separators, UTF-8, no NaN/Infinity;
- `content_hash` — sha256 hex of canonical JSON, optionally domain-separated;
- `domain_hash` / `verify_domain_hash` — `sha256:<hex>` with a scheme/domain
  prefix baked into the hashed bytes (not just the string).

Existing `ArtifactVersion.content_hash` keeps its historical bare-hex payload
hash; new portable formats (see `reactifact.exchange.ArtifactEnvelope`) use
`envelope_hash` with a domain so a payload hash can never be confused with an
envelope hash.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from typing import Any

#: Versioned canonical JSON profile (sorted keys, compact, UTF-8).
CANONICAL_SCHEME = "reactifact-canonical-v1"

#: Domain for `ArtifactEnvelope.content_hash`.
ENVELOPE_SCHEME = "reactifact-envelope-v1"

#: Prefix used by the domain-hash helpers.
HASH_PREFIX = "sha256:"


def canonical_json(value: Any) -> str:
    """Return the canonical JSON text for a JSON-compatible value."""
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def sha256_hex(data: str | bytes) -> str:
    """Lowercase sha256 hex digest of UTF-8 text or raw bytes."""
    raw = data.encode("utf-8") if isinstance(data, str) else data
    return hashlib.sha256(raw).hexdigest()


def content_hash(value: Any, *, domain: str | None = None) -> str:
    """Bare-hex sha256 of a value's canonical JSON.

    With `domain`, the domain string and a newline precede the canonical JSON
    in the hashed bytes, separating this use from a plain content hash.
    """
    payload = canonical_json(value)
    if domain is not None:
        payload = f"{domain}\n{payload}"
    return sha256_hex(payload)


def domain_hash(domain: str, value: Any) -> str:
    """Prefixed `sha256:<hex>` of canonical JSON under an explicit domain."""
    return f"{HASH_PREFIX}{content_hash(value, domain=domain)}"


def verify_domain_hash(digest: str, domain: str, value: Any) -> bool:
    """Constant-time check that `digest` matches `domain_hash(domain, value)`."""
    expected = domain_hash(domain, value)
    return hmac.compare_digest(digest, expected)


__all__ = [
    "CANONICAL_SCHEME",
    "ENVELOPE_SCHEME",
    "HASH_PREFIX",
    "canonical_json",
    "content_hash",
    "domain_hash",
    "sha256_hex",
    "verify_domain_hash",
]
