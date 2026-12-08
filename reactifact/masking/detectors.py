"""Detectors: regex patterns and a compact exact-term dictionary."""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from ..redaction import DEFAULT_PATTERNS
from .errors import MaskingError, MaskLimitExceeded
from .placeholders import Span, slugify

MaskStorage = Literal["memory", "sqlite"]


class RegexDetector:
    """Pattern-based detector; defaults to `redaction.DEFAULT_PATTERNS`.

    `patterns` is a sequence of `(kind, regex)` pairs. Pass `kind=` to force
    one kind for every pattern (e.g. a phone list), otherwise each pair's name
    is the kind. `group` selects a capture group instead of the whole match.
    """

    def __init__(
        self,
        patterns: Sequence[tuple[str, str]] | None = None,
        *,
        kind: str = "",
        group: int = 0,
        name: str = "regex",
    ):
        pairs = list(patterns) if patterns is not None else list(DEFAULT_PATTERNS)
        if not pairs:
            raise ValueError("RegexDetector needs at least one pattern")
        self.name = name
        self._kind = kind
        self._group = group
        self._patterns = [(label, re.compile(pattern)) for label, pattern in pairs]

    def find(self, text: str) -> Iterable[Span]:
        for label, pattern in self._patterns:
            kind = self._kind or label
            for match in pattern.finditer(text):
                start, end = match.span(self._group)
                if start == end:
                    continue
                yield Span(
                    start=start,
                    end=end,
                    value=match.group(self._group),
                    kind=kind,
                )


@dataclass(frozen=True, slots=True)
class _Term:
    value: str
    label: str


_WORD_RE = re.compile(r"\w+", re.UNICODE)


def _normalize_term(term: str) -> str:
    """Lowercase words joined by one space, so punctuation is not significant."""
    return " ".join(word.lower() for word in _WORD_RE.findall(term))


class DictionaryDetector:
    """Exact-term detector over a (possibly huge, dynamic) dictionary.

    Terms are matched as normalized word n-grams, not scanned character by
    character: a 100k-term dictionary stays usable and a naive trie (hundreds
    of MB in Python) is avoided. `terms` may be a mapping `term -> alias`
    (the alias becomes a readable placeholder label) or an iterable of terms.

    `storage="memory"` keeps a compact dict; `storage="sqlite"` moves the terms
    out of the process for a very large or shared set. The choice is explicit —
    nothing switches implicitly. `extend()` adds terms without rebuilding;
    `close()` closes a sqlite store, and reopening one keeps its term count. A
    load that fails (limit, bad term) poisons the detector: later calls raise
    `MaskingError`, so a partially loaded dictionary is never used for masking.
    An alias becomes a readable label, so two terms sharing one alias are
    ambiguous: masking raises `MaskingError` when both match in the same request.
    """

    def __init__(
        self,
        terms: Mapping[str, str] | Iterable[str] | None = None,
        *,
        kind: str = "term",
        max_words: int = 4,
        max_terms: int = 250_000,
        max_term_bytes: int = 256,
        storage: MaskStorage = "memory",
        path: str = ":memory:",
        name: str = "dictionary",
    ):
        if storage not in ("memory", "sqlite"):
            raise ValueError(f"unknown storage: {storage!r}")
        if max_words < 1:
            raise ValueError("max_words must be positive")
        self.name = name
        self.kind = kind
        self._max_words = max_words
        self._max_terms = max_terms
        self._max_term_bytes = max_term_bytes
        self._storage = storage
        self._terms: dict[str, _Term] = {}
        self._count = 0
        self._failed = ""
        self._conn: sqlite3.Connection | None = None
        self._source: Mapping[str, str] | Iterable[str] | None = terms
        self._built = terms is None
        if storage == "sqlite":
            self._conn = sqlite3.connect(path, check_same_thread=False)
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS terms ("
                "key TEXT PRIMARY KEY, value TEXT NOT NULL, label TEXT NOT NULL)"
            )
            self._conn.commit()
            row = self._conn.execute("SELECT COUNT(*) FROM terms").fetchone()
            # Reopening an existing store must not reset the limit to zero.
            self._count = int(row[0]) if row is not None else 0

    def __len__(self) -> int:
        self._ensure_built()
        return self._count

    # -- ingestion ---------------------------------------------------------

    def extend(self, terms: Mapping[str, str] | Iterable[str]) -> None:
        """Add terms; existing keys win (a term is never silently redefined).

        A failure poisons the detector: a partial term set must never be used
        for masking, so later calls raise `MaskingError` instead. sqlite
        storage rolls the whole `extend` back.
        """
        self._raise_if_failed()
        start_count = self._count
        if isinstance(terms, Mapping):
            pairs: Iterable[tuple[str, str]] = terms.items()
        else:
            pairs = ((term, "") for term in terms)
        if self._storage == "memory":
            added: list[str] = []
            try:
                for value, alias in pairs:
                    entry = self._entry(value, alias)
                    if entry is None:
                        continue
                    key, term = entry
                    if key in self._terms:
                        continue
                    self._check_room(key)
                    self._terms[key] = term
                    self._count += 1
                    added.append(key)
            except Exception as exc:
                for key in added:
                    self._terms.pop(key, None)
                self._count = start_count
                self._fail(exc)
                raise
            return
        assert self._conn is not None
        batch: list[tuple[str, str, str]] = []
        try:
            with self._conn:
                for value, alias in pairs:
                    entry = self._entry(value, alias)
                    if entry is None:
                        continue
                    key, term = entry
                    exists = self._conn.execute(
                        "SELECT 1 FROM terms WHERE key = ? LIMIT 1", (key,)
                    ).fetchone()
                    if exists is not None:
                        continue
                    if self._count >= self._max_terms:
                        raise MaskLimitExceeded("terms", self._max_terms)
                    self._count += 1
                    batch.append((key, term.value, term.label))
                    if len(batch) >= 1000:
                        self._conn.executemany(
                            "INSERT OR IGNORE INTO terms(key, value, label) "
                            "VALUES (?, ?, ?)",
                            batch,
                        )
                        batch.clear()
                if batch:
                    self._conn.executemany(
                        "INSERT OR IGNORE INTO terms(key, value, label) "
                        "VALUES (?, ?, ?)",
                        batch,
                    )
        except Exception as exc:
            self._count = start_count
            self._fail(exc)
            raise

    def _fail(self, exc: BaseException) -> None:
        if not self._failed:
            self._failed = f"{type(exc).__name__}: {exc}"

    def _raise_if_failed(self) -> None:
        if self._failed:
            raise MaskingError(
                f"detector {self.name!r} failed to load terms "
                f"({self._failed}); construct a new one"
            )

    def _entry(self, value: str, alias: str) -> tuple[str, _Term] | None:
        term = value.strip()
        if not term:
            return None
        if len(term.encode("utf-8")) > self._max_term_bytes:
            # Never echo the term itself: the message can reach a log.
            raise MaskLimitExceeded("term bytes", self._max_term_bytes)
        key = _normalize_term(term)
        if not key:
            return None
        if key.count(" ") + 1 > self._max_words:
            raise ValueError(
                f"a term has more than {self._max_words} words; "
                "raise max_words or split it"
            )
        return key, _Term(value=term, label=slugify(alias))

    def _check_room(self, key: str) -> None:
        if key not in self._terms and self._count >= self._max_terms:
            raise MaskLimitExceeded("terms", self._max_terms)

    def _ensure_built(self) -> None:
        self._raise_if_failed()
        if self._built:
            return
        source, self._source = self._source, None
        if source is not None:
            # `extend` poisons the detector on failure, so a retry raises
            # instead of using the terms that happened to load.
            self.extend(source)
        self._built = True

    # -- detection ---------------------------------------------------------

    def find(self, text: str) -> Iterable[Span]:
        self._ensure_built()
        words = [
            (match.group(0).lower(), match.start(), match.end())
            for match in _WORD_RE.finditer(text)
        ]
        if not words:
            return
        candidates: dict[str, list[tuple[int, int]]] = {}
        total = len(words)
        for index in range(total):
            limit = min(self._max_words, total - index)
            for size in range(1, limit + 1):
                key = " ".join(word for word, _, _ in words[index : index + size])
                candidates.setdefault(key, []).append(
                    (words[index][1], words[index + size - 1][2])
                )
        found = self._lookup(candidates)
        for key, spans in candidates.items():
            term = found.get(key)
            if term is None:
                continue
            for start, end in spans:
                yield Span(
                    start=start,
                    end=end,
                    value=term.value,
                    kind=self.kind,
                    label=term.label,
                )

    def _lookup(
        self, candidates: Mapping[str, list[tuple[int, int]]]
    ) -> dict[str, _Term]:
        if self._storage == "memory":
            return {key: self._terms[key] for key in candidates if key in self._terms}
        assert self._conn is not None
        keys = list(candidates)
        found: dict[str, _Term] = {}
        for offset in range(0, len(keys), 500):
            batch = keys[offset : offset + 500]
            placeholders = ",".join("?" for _ in batch)
            rows = self._conn.execute(
                f"SELECT key, value, label FROM terms WHERE key IN ({placeholders})",
                batch,
            ).fetchall()
            for key, value, label in rows:
                found[key] = _Term(value=value, label=label)
        return found

    def close(self) -> None:
        """Close a sqlite store (no-op for memory)."""
        if self._conn is not None:
            self._conn.close()
            self._conn = None


__all__ = ["DictionaryDetector", "MaskStorage", "RegexDetector"]
