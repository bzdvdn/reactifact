"""Spans, placeholder codecs and the reversible per-request vault."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from .errors import MaskingError, MaskLimitExceeded


@dataclass(frozen=True)
class Span:
    """One detected sensitive value inside a text."""

    start: int
    end: int
    value: str
    kind: str
    #: A stable, readable placeholder label (dictionary entries only). Empty
    #: means "derive one from the value".
    label: str = ""


@runtime_checkable
class Detector(Protocol):
    """Structural detector contract: find spans in a text, in any order.

    Implementations must be side-effect free and synchronous. A detector that
    raises aborts the call (fail closed) — masking is a policy boundary, not
    best-effort observability.
    """

    name: str

    def find(self, text: str) -> Iterable[Span]: ...


#: Produced by `PlaceholderCodec.render`, but tolerant on restore: one or two
#: brackets, optional spaces, a `:` (ASCII or fullwidth), and any case. A model
#: that writes ``[email : ab12cd]`` still gets its value back.
TOKEN_RE = re.compile(
    r"\[{1,2}\s*([A-Za-z][A-Za-z0-9_]*)\s*[:：]\s*([^\s\[\]:：]{1,64})\s*\]{1,2}"
)

#: A conservative kind tag: ASCII letters/digits/underscore, starts with a
#: letter so `TOKEN_RE` can always parse it back.
_KIND_UNSAFE_RE = re.compile(r"[^A-Za-z0-9_]+")


def kind_tag(kind: str) -> str:
    tag = _KIND_UNSAFE_RE.sub("_", kind).strip("_").upper() or "MASK"
    if not tag[0].isalpha():
        tag = f"MASK_{tag}"
    return tag[:24]


def slugify(label: str) -> str:
    """A readable, token-safe label for a dictionary alias."""
    slug = re.sub(r"[^\w.-]+", "-", label.strip(), flags=re.UNICODE).strip("-")
    if not slug:
        return ""
    if len(slug) > 40:
        digest = hashlib.sha1(label.encode("utf-8")).hexdigest()[:6]
        slug = f"{slug[:32].rstrip('-')}-{digest}"
    return slug


def strip_placeholders(text: str) -> str:
    """Blank out every placeholder, keeping offsets, for detector re-checks."""
    return TOKEN_RE.sub(lambda match: " " * len(match.group(0)), text)


class PlaceholderCodec:
    """Renders and parses placeholders; owns the per-scope HMAC key.

    With a deterministic digest the reverse map never has to contain the whole
    dictionary: a token is a pure function of `(scope, kind, value)`, so the
    vault can be per-call and still stable across turns.
    """

    def __init__(
        self,
        *,
        key: bytes | str | None = None,
        scope: str = "default",
        size: int = 8,
    ):
        if isinstance(key, str):
            key = key.encode("utf-8")
        #: A random key per instance is fine: tokens never leave the provider
        #: boundary, and the `Context` stores originals, not placeholders.
        self._key = key or secrets.token_bytes(32)
        self._scope = scope
        self.size = max(4, min(40, size))
        self.scope = scope
        self.scope_hash = hashlib.sha256(scope.encode("utf-8")).hexdigest()[:12]

    def digest(self, kind: str, value: str, size: int | None = None) -> str:
        payload = f"{self._scope}\x00{kind_tag(kind)}\x00{value}".encode(
            "utf-8", "surrogatepass"
        )
        raw = hmac.new(self._key, payload, hashlib.sha256).digest()
        text = base64.b32encode(raw).decode("ascii").lower().rstrip("=")
        return text[: size or self.size]

    def render(self, kind: str, label: str) -> str:
        return f"[[{kind_tag(kind)}:{label}]]"

    @staticmethod
    def key_of(kind: str, label: str) -> tuple[str, str]:
        return kind_tag(kind), label.casefold()


class MaskVault:
    """Reverse map for one request: placeholder -> original value.

    Entries are added only for spans that matched, so `len(vault)` is bounded
    by the prompt, not by the detector dictionary.
    """

    def __init__(
        self,
        codec: PlaceholderCodec,
        *,
        max_entries: int = 50_000,
    ):
        self._codec = codec
        self._max_entries = max_entries
        #: key -> (canonical value used for the digest, text to restore)
        self._entries: dict[tuple[str, str], tuple[str, str]] = {}
        self._canonical: dict[tuple[str, str], str] = {}
        self._memo: dict[tuple[str, str, str], str] = {}
        self.unknown_placeholders = 0
        self.repaired_placeholders = 0

    @property
    def scope_hash(self) -> str:
        return self._codec.scope_hash

    def __len__(self) -> int:
        return len(self._entries)

    def token(
        self,
        kind: str,
        value: str,
        label: str = "",
        original: str | None = None,
    ) -> str:
        """Placeholder for `value`; `original` is what restore returns.

        The digest comes from the canonical `value`, so a term written with
        different punctuation or casing keeps one placeholder; the covered
        text (`original`) is what comes back, so formatting survives.
        """
        memo_key = (kind, value, label)
        cached = self._memo.get(memo_key)
        if cached is not None:
            return cached

        explicit = bool(label)
        sizes = [self._codec.size] if explicit else list(range(self._codec.size, 33, 2))
        token = ""
        key = ("", "")
        for size in sizes:
            text = label or self._codec.digest(kind, value, size)
            token = self._codec.render(kind, text)
            key = PlaceholderCodec.key_of(kind, text)
            owner = self._entries.get(key)
            if owner is None:
                break
            if owner[0] == value:
                token = self._canonical[key]
                break
            if explicit:
                raise MaskingError(
                    f"placeholder label {label!r} is already used for another value"
                )
        else:
            raise MaskingError("could not derive a collision-free placeholder")

        if key not in self._entries:
            if len(self._entries) >= self._max_entries:
                raise MaskLimitExceeded("placeholders", self._max_entries)
            self._entries[key] = (
                value,
                original if original is not None else value,
            )
            self._canonical[key] = token
        self._memo[memo_key] = token
        return token

    def restore_text(self, text: str) -> tuple[str, int, int]:
        """Restore placeholders in a text; returns `(text, unknown, repaired)`."""
        if "[" not in text:
            return text, 0, 0

        unknown = 0
        repaired = 0

        def _replace(match: re.Match[str]) -> str:
            nonlocal unknown, repaired
            key = PlaceholderCodec.key_of(match.group(1), match.group(2))
            entry = self._entries.get(key)
            if entry is None:
                unknown += 1
                return match.group(0)
            if match.group(0) != self._canonical.get(key):
                repaired += 1
            return entry[1]

        return TOKEN_RE.sub(_replace, text), unknown, repaired

    def restore_json(self, text: str) -> tuple[str, int, int] | None:
        """Restore inside JSON string values; `None` when `text` is not JSON.

        Value-level replacement keeps a term that contains `"` or `\\` from
        breaking the document after a text-level substitution.
        """
        try:
            data: Any = json.loads(text)
        except (TypeError, ValueError):
            return None

        unknown = 0
        repaired = 0

        def _walk(value: Any) -> Any:
            nonlocal unknown, repaired
            if isinstance(value, str):
                restored, found_unknown, found_repaired = self.restore_text(value)
                unknown += found_unknown
                repaired += found_repaired
                return restored
            if isinstance(value, dict):
                return {
                    _walk(key) if isinstance(key, str) else key: _walk(item)
                    for key, item in value.items()
                }
            if isinstance(value, list):
                return [_walk(item) for item in value]
            return value

        return json.dumps(_walk(data), ensure_ascii=False), unknown, repaired


class StreamUnmasker:
    """Incremental restore that survives a placeholder split across chunks.

    Holds back a trailing partial token (up to `max_hold` chars), restores the
    safe prefix, and flushes the remainder at the end of the stream.
    """

    def __init__(self, vault: MaskVault, *, max_hold: int = 256):
        self._vault = vault
        self._max_hold = max_hold
        self._buffer = ""

    def feed(self, text: str) -> str:
        if not text and not self._buffer:
            return ""
        buffer = self._buffer + text
        cut = self._safe_cut(buffer)
        self._buffer = buffer[cut:]
        restored, unknown, repaired = self._vault.restore_text(buffer[:cut])
        self._vault.unknown_placeholders += unknown
        self._vault.repaired_placeholders += repaired
        return restored

    def flush(self) -> str:
        if not self._buffer:
            return ""
        restored, unknown, repaired = self._vault.restore_text(self._buffer)
        self._buffer = ""
        self._vault.unknown_placeholders += unknown
        self._vault.repaired_placeholders += repaired
        return restored

    def _safe_cut(self, buffer: str) -> int:
        start = buffer.rfind("[[")
        if start != -1 and "]]" not in buffer[start:]:
            return start if len(buffer) - start <= self._max_hold else len(buffer)
        start = buffer.rfind("[")
        if start != -1 and "]" not in buffer[start:]:
            return start if len(buffer) - start <= self._max_hold else len(buffer)
        return len(buffer)


__all__ = [
    "Detector",
    "MaskVault",
    "PlaceholderCodec",
    "Span",
    "StreamUnmasker",
    "kind_tag",
    "slugify",
    "strip_placeholders",
]
