"""Source capture receipts: pin the extraction layer of an auditable record.

A `context_hash`/`AuditReport` certifies what was computed from artifacts in the
`Context`. This module adds the other half of a self-pinning record: a
`SourceCapture` artifact records which raw source bytes (digest), which
extractor identity/config and which retrieval parameters produced a
materialized document. It does not assert the outside world is truthful; it
makes the transition from raw bytes to artifact inspectable and, for
deterministic extractors, re-runnable.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import sqlite3
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, Field

from .hashing import canonical_json


class CaptureStatus(StrEnum):
    """Whether a capture pinned enough to be checked later."""

    OK = "ok"
    PARTIAL = "partial"
    FAILED = "failed"
    SKIPPED = "skipped"


class ExtractionKind(StrEnum):
    """How the extraction can be verified."""

    DETERMINISTIC = "deterministic"
    MODEL = "model"
    ATTESTED = "attested"


class ExtractorIdentity(BaseModel):
    """Identity/version of the code (or model) that produced an artifact."""

    id: str
    kind: ExtractionKind = ExtractionKind.DETERMINISTIC
    version: str = ""
    implementation_sha256: str = ""
    config_sha256: str = ""
    model_id: str = ""
    prompt_hash: str = ""


class Attestation(BaseModel):
    """Optional signed/verified claim by an external attestor.

    The framework records the identity fields and lets the caller supply the
    cryptographic verifier; it does not claim that independence or truth can be
    proven from inside the provenance chain.
    """

    attestor_id: str
    key_id: str = ""
    nonce: str = ""
    subject_sha256: str = ""
    algorithm: str = ""
    signature: str = ""
    #: Digest of the verdict/output bytes (for byte-identical collapse checks).
    output_sha256: str = ""


@runtime_checkable
class AttestationVerifier(Protocol):
    """Verifies one attestation over `subject_sha256` (keys are app-owned)."""

    def verify(self, attestation: Attestation, subject_sha256: str) -> bool: ...


class SourceCapture(BaseModel):
    """Pins one source -> artifact extraction step.

    Stored as an ordinary artifact and linked to the materialized document
    (`extracted_from`) and the source reference (`materialized_from`). No
    wall-clock timestamp is stored inside the model so `context_hash` stays
    reproducible; artifact `created_at` carries the operational time.
    """

    schema_version: int = 1
    source_id: str
    locator: str
    fragment: str = ""
    status: CaptureStatus = CaptureStatus.OK
    raw_sha256: str = ""
    raw_bytes: int = 0
    content_type: str = ""
    source_revision: str = ""
    extractor: ExtractorIdentity | None = None
    retrieval: dict[str, Any] = Field(default_factory=dict)
    raw_archived: bool = False
    error: str = ""
    attestations: list[Attestation] = Field(default_factory=list)


@dataclass(frozen=True)
class ResolvedSource:
    """Result of `Source.resolve_captured(ref)`.

    `raw` is the original source bytes when the source can expose them; a
    generic source that only implements `resolve()` returns canonical content
    bytes with `complete=False`, which produces a `PARTIAL` capture.
    """

    content: Any
    raw: bytes | None = None
    content_type: str = ""
    source_revision: str = ""
    complete: bool = True
    notes: dict[str, Any] = field(default_factory=dict)


def package_version() -> str:
    """Installed reactifact version (best-effort, no import cycle at init)."""
    try:
        from . import __version__
    except Exception:  # pragma: no cover - package metadata is best-effort
        return ""
    return str(__version__)


def raw_digest(raw: bytes) -> str:
    """sha256 hex of raw source bytes."""
    return hashlib.sha256(raw).hexdigest()


def canonical_content_bytes(content: Any) -> bytes:
    """Stable bytes for a source that does not expose original raw bytes."""
    if isinstance(content, bytes):
        return content
    if isinstance(content, str):
        return content.encode("utf-8")
    if isinstance(content, BaseModel):
        content = content.model_dump(mode="json")
    return canonical_json(content).encode("utf-8")


@runtime_checkable
class CaptureStore(Protocol):
    """Content-addressed archive for raw source bytes."""

    async def put(self, raw: bytes) -> str:
        """Store `raw` and return its sha256 digest."""
        ...

    async def get(self, digest: str) -> bytes | None:
        """Fetch bytes by sha256 digest, or `None` when absent."""
        ...


class InMemoryCaptureStore:
    """In-process `CaptureStore` (tests and local runs)."""

    def __init__(self) -> None:
        self._items: dict[str, bytes] = {}

    async def put(self, raw: bytes) -> str:
        digest = raw_digest(raw)
        self._items.setdefault(digest, bytes(raw))
        return digest

    async def get(self, digest: str) -> bytes | None:
        return self._items.get(digest)

    def __len__(self) -> int:
        return len(self._items)


class FileCaptureStore:
    """Filesystem content-addressed capture archive (`root/<sha[:2]>/<sha>`)."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)

    def _path(self, digest: str) -> Path:
        return self.root / digest[:2] / digest

    async def put(self, raw: bytes) -> str:
        return await asyncio.to_thread(self._put, raw)

    def _put(self, raw: bytes) -> str:
        digest = raw_digest(raw)
        target = self._path(digest)
        if target.exists():
            return digest
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(".tmp")
        tmp.write_bytes(raw)
        tmp.replace(target)
        return digest

    async def get(self, digest: str) -> bytes | None:
        return await asyncio.to_thread(self._get, digest)

    def _get(self, digest: str) -> bytes | None:
        if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
            return None
        target = self._path(digest)
        return target.read_bytes() if target.exists() else None


def build_capture(
    *,
    source_id: str,
    locator: str,
    fragment: str = "",
    resolution: ResolvedSource | None,
    extractor: ExtractorIdentity | None = None,
    status: CaptureStatus | None = None,
    error: str = "",
    retrieval: Mapping[str, Any] | None = None,
    content_type: str = "",
    source_revision: str = "",
    raw_archived: bool = False,
) -> SourceCapture:
    """Build a `SourceCapture` from a source resolution (or failure)."""
    raw = resolution.raw if resolution is not None else None
    raw_sha = raw_digest(raw) if raw is not None else ""
    revision = (
        resolution.source_revision if resolution is not None else ""
    ) or source_revision
    resolved_content_type = (
        resolution.content_type if resolution is not None else ""
    ) or content_type
    if status is None:
        if resolution is None:
            status = CaptureStatus.FAILED
        elif resolution.complete and (raw_sha or revision):
            status = CaptureStatus.OK
        else:
            status = CaptureStatus.PARTIAL
    merged_retrieval: dict[str, Any] = dict(retrieval or {})
    if resolution is not None:
        merged_retrieval.update(resolution.notes)
    return SourceCapture(
        source_id=source_id,
        locator=locator,
        fragment=fragment,
        status=status,
        raw_sha256=raw_sha,
        raw_bytes=len(raw) if raw is not None else 0,
        content_type=resolved_content_type,
        source_revision=revision,
        extractor=extractor,
        retrieval=merged_retrieval,
        raw_archived=raw_archived,
        error=error,
    )


def verify_capture_bytes(capture: SourceCapture, raw: bytes) -> bool:
    """Whether `raw` matches the digest pinned in `capture`."""
    return bool(capture.raw_sha256) and raw_digest(raw) == capture.raw_sha256


class ExtractionCheck(BaseModel):
    """Result of re-running a deterministic extractor against pinned bytes."""

    status: Literal["match", "drift", "unverifiable"]
    reason: str = ""
    expected_sha256: str = ""
    actual_sha256: str = ""


def verify_extraction(
    capture: SourceCapture,
    raw: bytes,
    *,
    artifact_hash: str,
    extractor: Callable[[bytes], Any] | None = None,
) -> ExtractionCheck:
    """Re-run a deterministic extractor and compare its canonical content hash.

    `match` proves the extraction is reproducible under the pinned extractor
    identity — not that the interpretation is correct. `unverifiable` is the
    honest outcome for partial captures, model extraction and missing
    extractor/attestation.
    """
    if not verify_capture_bytes(capture, raw):
        return ExtractionCheck(
            status="drift",
            reason="raw bytes do not match the pinned raw_sha256",
            expected_sha256=capture.raw_sha256,
        )
    identity = capture.extractor
    if identity is None:
        return ExtractionCheck(
            status="unverifiable",
            reason="capture has no extractor identity",
            expected_sha256=artifact_hash,
        )
    if identity.kind is not ExtractionKind.DETERMINISTIC:
        return ExtractionCheck(
            status="unverifiable",
            reason=f"extractor kind is {identity.kind.value}, not deterministically re-derivable",
            expected_sha256=artifact_hash,
        )
    if capture.status is not CaptureStatus.OK:
        return ExtractionCheck(
            status="unverifiable",
            reason=f"capture status is {capture.status.value}",
            expected_sha256=artifact_hash,
        )
    if extractor is None:
        return ExtractionCheck(
            status="unverifiable",
            reason="no extractor callable supplied to re-run",
            expected_sha256=artifact_hash,
        )
    try:
        extracted = extractor(raw)
    except Exception as exc:  # noqa: BLE001 — a failed re-run is a check result
        return ExtractionCheck(
            status="unverifiable",
            reason=f"extractor failed: {type(exc).__name__}: {exc}",
            expected_sha256=artifact_hash,
        )
    actual = hashlib.sha256(canonical_content_bytes(extracted)).hexdigest()
    if actual != artifact_hash:
        return ExtractionCheck(
            status="drift",
            reason="re-extracted content hash differs from the materialized artifact",
            expected_sha256=artifact_hash,
            actual_sha256=actual,
        )
    return ExtractionCheck(
        status="match",
        expected_sha256=artifact_hash,
        actual_sha256=actual,
    )


def verify_attestation(
    attestation: Attestation,
    subject_sha256: str,
    verifier: Callable[[Attestation, str], bool],
) -> bool:
    """Check an attestation's subject binding and delegate signature checking."""
    if attestation.subject_sha256 and attestation.subject_sha256 != subject_sha256:
        return False
    return bool(verifier(attestation, subject_sha256))


def attestation_signing_payload(attestation: Attestation, subject_sha256: str) -> bytes:
    """Canonical bytes signed/verified by built-in attestation adapters."""
    payload = {
        "attestor_id": attestation.attestor_id,
        "key_id": attestation.key_id,
        "nonce": attestation.nonce,
        "subject_sha256": subject_sha256,
        "algorithm": attestation.algorithm,
        "output_sha256": attestation.output_sha256,
    }
    return canonical_json(payload).encode("utf-8")


class HmacAttestationVerifier:
    """Standard-library HMAC-SHA256 `AttestationVerifier` adapter.

    Keys are app-owned and keyed by `key_id` so rotation is explicit: pass a
    mapping of `{key_id: secret}` (or one secret with `key_id=`). `sign()`
    produces an `Attestation` with a hex HMAC over
    `attestation_signing_payload`; `verify()` binds the attestation subject to
    `subject_sha256`, requires `algorithm="hmac-sha256"`, looks up the key and
    compares signatures in constant time. It verifies key possession/identity
    only — not external-world truth.
    """

    algorithm = "hmac-sha256"

    def __init__(
        self,
        keys: Mapping[str, str | bytes] | str | bytes,
        *,
        key_id: str = "default",
    ) -> None:
        if isinstance(keys, (str, bytes)):
            normalized = {key_id: self._key_bytes(keys)}
        else:
            normalized = {
                str(name): self._key_bytes(secret) for name, secret in keys.items()
            }
        if not normalized or any(not secret for secret in normalized.values()):
            raise ValueError("HmacAttestationVerifier requires non-empty key(s)")
        self._keys = normalized
        self.default_key_id = key_id

    @staticmethod
    def _key_bytes(secret: str | bytes) -> bytes:
        if isinstance(secret, bytes):
            return secret
        return str(secret).encode("utf-8")

    def _signature(
        self, key: bytes, attestation: Attestation, subject_sha256: str
    ) -> str:
        return hmac.new(
            key,
            attestation_signing_payload(attestation, subject_sha256),
            hashlib.sha256,
        ).hexdigest()

    def sign(
        self,
        *,
        attestor_id: str,
        subject_sha256: str,
        key_id: str | None = None,
        nonce: str = "",
        output_sha256: str = "",
    ) -> Attestation:
        """Build and sign an `Attestation` for `subject_sha256`."""
        resolved_key_id = key_id or self.default_key_id
        key = self._keys.get(resolved_key_id)
        if key is None:
            raise ValueError(f"unknown attestation key_id: {resolved_key_id!r}")
        unsigned = Attestation(
            attestor_id=attestor_id,
            key_id=resolved_key_id,
            nonce=nonce,
            subject_sha256=subject_sha256,
            algorithm=self.algorithm,
            output_sha256=output_sha256,
        )
        return unsigned.model_copy(
            update={"signature": self._signature(key, unsigned, subject_sha256)}
        )

    def verify(self, attestation: Attestation, subject_sha256: str) -> bool:
        if attestation.algorithm not in ("", self.algorithm):
            return False
        if attestation.subject_sha256 and attestation.subject_sha256 != subject_sha256:
            return False
        key = self._keys.get(attestation.key_id or self.default_key_id)
        if key is None or not attestation.signature:
            return False
        expected = self._signature(key, attestation, subject_sha256)
        return hmac.compare_digest(expected, attestation.signature)


class HttpAttestationVerifier:
    """`AttestationVerifier` adapter calling an external verification endpoint.

    POSTs `{"attestation": ..., "subject_sha256": ...}` to `url` and expects a
    JSON object with a boolean `valid` field. Network/HTTP/parse failures are
    fail-closed (`False`), never an exception. `transport=` accepts an
    `httpx` transport (e.g. `MockTransport`) for hermetic tests.
    """

    def __init__(
        self,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        timeout: float = 10.0,
        transport: Any | None = None,
    ) -> None:
        if not url:
            raise ValueError("HttpAttestationVerifier requires a non-empty url")
        self.url = url
        self.headers = dict(headers or {})
        self.timeout = timeout
        self.transport = transport

    def verify(self, attestation: Attestation, subject_sha256: str) -> bool:
        import httpx

        payload = {
            "attestation": attestation.model_dump(mode="json"),
            "subject_sha256": subject_sha256,
        }
        try:
            with httpx.Client(
                timeout=self.timeout,
                headers=self.headers,
                transport=self.transport,
            ) as client:
                response = client.post(self.url, json=payload)
            if response.status_code != 200:
                return False
            body = response.json()
        except Exception:  # noqa: BLE001 — verifier boundary fails closed
            return False
        return bool(body.get("valid")) if isinstance(body, dict) else False


def duplicate_attestation_keys(
    attestations: Sequence[Attestation],
) -> dict[str, list[Attestation]]:
    """Group attestations sharing a key/identity to flag aliased attestors."""
    groups: dict[str, list[Attestation]] = {}
    for attestation in attestations:
        key = attestation.key_id or attestation.attestor_id
        if key:
            groups.setdefault(key, []).append(attestation)
    return {key: items for key, items in groups.items() if len(items) > 1}


def duplicate_attestation_outputs(
    attestations: Sequence[Attestation],
) -> dict[str, list[Attestation]]:
    """Group byte-identical outputs produced under distinct principals.

    This is a flagged signal, not an unconditional verdict: deterministic
    verifiers can legitimately agree byte-for-byte. Pair it with the
    extraction/task kind when deciding whether a collision is suspicious.
    """
    groups: dict[str, list[Attestation]] = {}
    for attestation in attestations:
        if attestation.output_sha256:
            groups.setdefault(attestation.output_sha256, []).append(attestation)
    suspicious: dict[str, list[Attestation]] = {}
    for digest, items in groups.items():
        principals = {(item.attestor_id, item.key_id) for item in items}
        if len(principals) > 1:
            suspicious[digest] = items
    return suspicious


def capture_from_metadata(
    metadata: Mapping[str, Any] | None,
) -> SourceCapture | None:
    """Read a `SourceCapture` stored under `metadata['capture']`."""
    if not metadata:
        return None
    raw = metadata.get("capture")
    if isinstance(raw, SourceCapture):
        return raw
    if isinstance(raw, Mapping):
        try:
            return SourceCapture.model_validate(raw)
        except Exception:  # noqa: BLE001 — malformed metadata is absent
            return None
    return None


class TableSnapshot(BaseModel):
    """Pinned warehouse/table read with separate semantic/content/temporal ids.

    `query_sha256` identifies the canonical query + bound params + extraction
    contract; `result_sha256` pins exact result bytes; `snapshot_id`/`as_of`
    are source-authoritative temporal identity; `environment` is attestable
    engine/schema/planner metadata, never folded into the semantic query hash.
    `capture_sha256` binds all identity pieces so corrected-then-reverted
    tables at different times do not collapse into one receipt.
    """

    schema_version: int = 1
    source_id: str
    warehouse: str = ""
    table: str
    partition: str = ""
    snapshot_id: str = ""
    as_of: str = ""
    query: str = ""
    query_params: dict[str, Any] = Field(default_factory=dict)
    extraction_contract: dict[str, Any] = Field(default_factory=dict)
    query_sha256: str = ""
    result_sha256: str = ""
    capture_sha256: str = ""
    row_count: int = 0
    columns: list[str] = Field(default_factory=list)
    extractor: ExtractorIdentity | None = None
    environment: dict[str, Any] = Field(default_factory=dict)
    raw_archived: bool = False
    complete: bool = False
    notes: dict[str, Any] = Field(default_factory=dict)

    @property
    def locator(self) -> str:
        parts = [self.warehouse, self.table]
        if self.partition:
            parts.append(self.partition)
        return ".".join(part for part in parts if part)

    def identity_digest(self) -> str:
        extractor = self.extractor.model_dump(mode="json") if self.extractor else None
        payload = {
            "query_sha256": self.query_sha256,
            "result_sha256": self.result_sha256,
            "snapshot_id": self.snapshot_id,
            "as_of": self.as_of,
            "extractor": extractor,
        }
        return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


def table_query_digest(
    query: str,
    params: Mapping[str, Any] | None = None,
    extraction_contract: Mapping[str, Any] | None = None,
) -> str:
    """Engine-agnostic identity of one extraction (query + params + contract)."""
    payload = {
        "query": query,
        "params": dict(params or {}),
        "extraction_contract": dict(extraction_contract or {}),
    }
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


def build_table_snapshot(
    *,
    source_id: str,
    table: str,
    warehouse: str = "",
    partition: str = "",
    snapshot_id: str = "",
    as_of: str = "",
    query: str = "",
    params: Mapping[str, Any] | None = None,
    extraction_contract: Mapping[str, Any] | None = None,
    rows: Any = None,
    raw_bytes: bytes | None = None,
    columns: Sequence[str] = (),
    extractor: ExtractorIdentity | None = None,
    environment: Mapping[str, Any] | None = None,
    raw_archived: bool = False,
    notes: Mapping[str, Any] | None = None,
) -> TableSnapshot:
    """Build a `TableSnapshot` with semantic/content/temporal ids separated."""
    if raw_bytes is not None:
        result_bytes = raw_bytes
    elif rows is not None:
        result_bytes = canonical_content_bytes(rows)
    else:
        result_bytes = b""
    result_sha = raw_digest(result_bytes) if result_bytes else ""
    query_sha = table_query_digest(query, params, extraction_contract)
    derived_columns = list(columns)
    if not derived_columns and isinstance(rows, Sequence) and rows:
        first = rows[0]
        if isinstance(first, BaseModel):
            derived_columns = list(type(first).model_fields)
        elif isinstance(first, Mapping):
            derived_columns = [str(key) for key in first]
    row_count = (
        len(rows)
        if isinstance(rows, Sequence) and not isinstance(rows, (str, bytes, bytearray))
        else 0
    )
    complete = bool(snapshot_id or as_of or raw_archived)
    snapshot = TableSnapshot(
        source_id=source_id,
        warehouse=warehouse,
        table=table,
        partition=partition,
        snapshot_id=snapshot_id,
        as_of=as_of,
        query=query,
        query_params=dict(params or {}),
        extraction_contract=dict(extraction_contract or {}),
        query_sha256=query_sha,
        result_sha256=result_sha,
        row_count=row_count,
        columns=derived_columns,
        extractor=extractor,
        environment=dict(environment or {}),
        raw_archived=raw_archived,
        complete=complete,
        notes=dict(notes or {}),
    )
    return snapshot.model_copy(update={"capture_sha256": snapshot.identity_digest()})


@dataclass
class TableRead:
    """One raw warehouse read returned by a `WarehouseSource`."""

    rows: Any = None
    raw_bytes: bytes | None = None
    snapshot_id: str = ""
    as_of: str = ""
    columns: Sequence[str] = ()
    environment: Mapping[str, Any] | None = None
    notes: Mapping[str, Any] | None = None


class WarehouseSource(ABC):
    """Small warehouse adapter that captures `TableSnapshot`s.

    Implement `read_table` for your engine; this base class computes the
    canonical query/result/identity hashes and optionally archives raw result
    bytes in a `CaptureStore`. Any direct DB read that bypasses this helper is
    not magically snapshot-pinned.
    """

    def __init__(self, source_id: str, *, warehouse: str = "") -> None:
        self.source_id = source_id
        self.warehouse = warehouse

    @abstractmethod
    def read_table(
        self,
        *,
        table: str,
        query: str,
        params: Mapping[str, Any],
        partition: str = "",
    ) -> TableRead: ...

    async def capture(
        self,
        *,
        table: str,
        query: str,
        params: Mapping[str, Any] | None = None,
        partition: str = "",
        extraction_contract: Mapping[str, Any] | None = None,
        extractor: ExtractorIdentity | None = None,
        capture_store: CaptureStore | None = None,
    ) -> TableSnapshot:
        read = self.read_table(
            table=table,
            query=query,
            params=dict(params or {}),
            partition=partition,
        )
        result_bytes = read.raw_bytes
        if result_bytes is None and read.rows is not None:
            result_bytes = canonical_content_bytes(read.rows)
        raw_archived = False
        if capture_store is not None and result_bytes is not None:
            await capture_store.put(result_bytes)
            raw_archived = True
        return build_table_snapshot(
            source_id=self.source_id,
            warehouse=self.warehouse,
            table=table,
            partition=partition,
            snapshot_id=read.snapshot_id,
            as_of=read.as_of,
            query=query,
            params=params,
            extraction_contract=extraction_contract,
            rows=read.rows,
            raw_bytes=result_bytes,
            columns=read.columns,
            extractor=extractor,
            environment=read.environment,
            raw_archived=raw_archived,
            notes=read.notes,
        )


class SQLiteWarehouseSource(WarehouseSource):
    """Live SQLite warehouse adapter implementing `read_table`.

    Executes the supplied SQL against a SQLite database (read-only URI by
    default for file paths) and returns rows/columns plus engine environment
    metadata. SQLite has no source-authoritative snapshot id/as_of, so they
    stay empty unless you pass your own `TableRead` adapter; archive raw bytes
    with `capture(..., capture_store=...)` when a complete receipt is needed.
    """

    def __init__(
        self,
        database: str | Path = ":memory:",
        *,
        source_id: str = "warehouse:sqlite",
        warehouse: str = "sqlite",
        read_only: bool = True,
    ) -> None:
        super().__init__(source_id, warehouse=warehouse)
        self.database = str(database)
        self.read_only = read_only

    def _connect(self) -> sqlite3.Connection:
        if self.database == ":memory:":
            return sqlite3.connect(":memory:")
        if self.read_only:
            path = Path(self.database).resolve()
            connection = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
        else:
            connection = sqlite3.connect(self.database)
        connection.row_factory = sqlite3.Row
        return connection

    def read_table(
        self,
        *,
        table: str,
        query: str,
        params: Mapping[str, Any],
        partition: str = "",
    ) -> TableRead:
        connection = self._connect()
        try:
            cursor = connection.execute(query, dict(params or {}))
            columns = (
                [str(description[0]) for description in cursor.description]
                if cursor.description
                else []
            )
            rows = [dict(row) for row in cursor.fetchall()]
        finally:
            connection.close()
        notes: dict[str, Any] = {"table": table}
        if partition:
            notes["partition"] = partition
        return TableRead(
            rows=rows,
            columns=columns,
            environment={
                "engine": "sqlite",
                "engine_version": sqlite3.sqlite_version,
            },
            notes=notes,
        )


class PostgresWarehouseSource(WarehouseSource):
    """Live PostgreSQL warehouse adapter implementing `read_table`.

    Requires the `pg` extra (`psycopg`). Uses named placeholders `%(name)s` in
    `query` with `params=` and sets the transaction read-only. When available,
    `txid_current_snapshot()` / `CURRENT_TIMESTAMP` supply source-authoritative
    temporal identity; otherwise those fields stay blank.
    """

    def __init__(
        self,
        dsn: str,
        *,
        source_id: str = "warehouse:postgres",
        warehouse: str = "postgres",
    ) -> None:
        super().__init__(source_id, warehouse=warehouse)
        if not dsn:
            raise ValueError("PostgresWarehouseSource requires a dsn")
        self.dsn = dsn

    def _connect(self) -> Any:
        from ._extras import require_extra

        psycopg = require_extra("PostgresWarehouseSource", "psycopg", "pg")
        connection = psycopg.connect(self.dsn)
        with contextlib.suppress(Exception):
            connection.read_only = True
        return connection

    def read_table(
        self,
        *,
        table: str,
        query: str,
        params: Mapping[str, Any],
        partition: str = "",
    ) -> TableRead:
        connection = self._connect()
        try:
            snapshot_id = ""
            as_of = ""
            try:
                info = connection.execute(
                    "SELECT txid_current_snapshot()::text, CURRENT_TIMESTAMP::text"
                )
                row = info.fetchone()
                if row is not None:
                    snapshot_id = str(row[0] or "")
                    timestamp = row[1]
                    as_of = (
                        timestamp.isoformat()
                        if hasattr(timestamp, "isoformat")
                        else str(timestamp or "")
                    )
            except Exception:
                pass
            cursor = connection.execute(query, dict(params or {}))
            columns = (
                [str(description.name) for description in cursor.description]
                if cursor.description
                else []
            )
            rows = [dict(zip(columns, row, strict=False)) for row in cursor.fetchall()]
            try:
                version_row = connection.execute(
                    "SELECT current_setting('server_version')"
                ).fetchone()
                engine_version = str(version_row[0]) if version_row else ""
            except Exception:
                engine_version = ""
        finally:
            connection.close()
        notes: dict[str, Any] = {"table": table}
        if partition:
            notes["partition"] = partition
        return TableRead(
            rows=rows,
            columns=columns,
            snapshot_id=snapshot_id,
            as_of=as_of,
            environment={
                "engine": "postgres",
                "engine_version": engine_version,
            },
            notes=notes,
        )


class TableSnapshotCheck(BaseModel):
    """Verification verdict for a table snapshot vs a restated live read."""

    status: Literal[
        "match",
        "drift",
        "unverifiable",
        "same_extraction_newer_engine",
        "environment_drift",
    ]
    reason: str = ""
    expected_sha256: str = ""
    actual_sha256: str = ""
    content_matches: bool | None = None
    temporal_matches: bool | None = None
    environment_matches: bool | None = None
    environment_diff: list[str] = Field(default_factory=list)


_ENGINE_KEYS = frozenset(
    {
        "engine",
        "engine_version",
        "schema_version",
        "column_version",
        "warehouse_version",
        "planner_settings",
    }
)


def verify_table_snapshot(
    snapshot: TableSnapshot,
    *,
    live: TableSnapshot | None = None,
    rows: Any = None,
    raw_bytes: bytes | None = None,
    query: str | None = None,
    query_params: Mapping[str, Any] | None = None,
    extraction_contract: Mapping[str, Any] | None = None,
    snapshot_id: str | None = None,
    as_of: str | None = None,
    environment: Mapping[str, Any] | None = None,
    extractor: ExtractorIdentity | None = None,
) -> TableSnapshotCheck:
    """Compare a pinned `TableSnapshot` with an as-now restated read.

    Semantics are checked first, then content, then temporal identity, then
    environment metadata. A changed engine/schema is reported as
    `same_extraction_newer_engine` (or `environment_drift`), not erased into
    `unverifiable`. Matching content with a different snapshot_id/as_of is
    `drift`, with `content_matches=True` and `temporal_matches=False`.
    """
    expected = snapshot.result_sha256
    live_extractor = extractor
    if live_extractor is None and live is not None:
        live_extractor = live.extractor
    if (
        snapshot.extractor is not None
        and live_extractor is not None
        and snapshot.extractor.model_dump(mode="json")
        != live_extractor.model_dump(mode="json")
    ):
        return TableSnapshotCheck(
            status="drift",
            reason="extractor identity differs from the pinned snapshot",
            expected_sha256=expected,
        )

    live_query_sha = ""
    if live is not None and live.query_sha256:
        live_query_sha = live.query_sha256
    elif query is not None:
        live_query_sha = table_query_digest(
            query,
            query_params if query_params is not None else snapshot.query_params,
            (
                extraction_contract
                if extraction_contract is not None
                else snapshot.extraction_contract
            ),
        )
    if (
        live_query_sha
        and snapshot.query_sha256
        and live_query_sha != snapshot.query_sha256
    ):
        return TableSnapshotCheck(
            status="drift",
            reason="canonical query/extraction contract differs",
            expected_sha256=snapshot.query_sha256,
            actual_sha256=live_query_sha,
        )

    if raw_bytes is not None:
        live_sha = raw_digest(raw_bytes)
    elif rows is not None:
        live_sha = raw_digest(canonical_content_bytes(rows))
    elif live is not None:
        live_sha = live.result_sha256
    else:
        live_sha = ""
    if not live_sha:
        return TableSnapshotCheck(
            status="unverifiable",
            reason="no live result supplied to compare with the pinned snapshot",
            expected_sha256=expected,
        )
    content_matches = live_sha == expected
    if not content_matches:
        return TableSnapshotCheck(
            status="drift",
            reason="result bytes differ from the pinned result_sha256",
            expected_sha256=expected,
            actual_sha256=live_sha,
            content_matches=False,
        )

    live_snapshot_id = snapshot_id
    live_as_of = as_of
    if live is not None:
        if live_snapshot_id is None and live.snapshot_id:
            live_snapshot_id = live.snapshot_id
        if live_as_of is None and live.as_of:
            live_as_of = live.as_of
    temporal_matches: bool | None = None
    if snapshot.snapshot_id or snapshot.as_of:
        live_has_temporal = bool(live_snapshot_id or live_as_of)
        if not live_has_temporal:
            if not snapshot.raw_archived:
                return TableSnapshotCheck(
                    status="unverifiable",
                    reason=(
                        "live read carries no snapshot_id/as_of; cannot establish "
                        "temporal identity"
                    ),
                    expected_sha256=expected,
                    actual_sha256=live_sha,
                    content_matches=True,
                    temporal_matches=None,
                )
        else:
            sid_matches = not snapshot.snapshot_id or (
                bool(live_snapshot_id) and live_snapshot_id == snapshot.snapshot_id
            )
            asof_matches = not snapshot.as_of or (
                bool(live_as_of) and live_as_of == snapshot.as_of
            )
            temporal_matches = sid_matches and asof_matches
            if not temporal_matches:
                return TableSnapshotCheck(
                    status="drift",
                    reason="content matches, temporal identity differs",
                    expected_sha256=expected,
                    actual_sha256=live_sha,
                    content_matches=True,
                    temporal_matches=False,
                )
    elif not snapshot.complete:
        return TableSnapshotCheck(
            status="unverifiable",
            reason=(
                "snapshot has no snapshot_id/as_of and no archived result; "
                "cannot verify a restated read"
            ),
            expected_sha256=expected,
            actual_sha256=live_sha,
            content_matches=True,
        )

    live_environment = environment
    if live_environment is None and live is not None:
        live_environment = live.environment
    environment_diff: list[str] = []
    environment_matches: bool | None = None
    if live_environment is not None:
        keys = set(snapshot.environment) | set(live_environment)
        environment_diff = sorted(
            key
            for key in keys
            if snapshot.environment.get(key) != dict(live_environment).get(key)
        )
        environment_matches = not environment_diff
        if environment_diff:
            engine_changed = bool(_ENGINE_KEYS & set(environment_diff))
            keys_text = ", ".join(environment_diff)
            return TableSnapshotCheck(
                status=(
                    "same_extraction_newer_engine"
                    if engine_changed
                    else "environment_drift"
                ),
                reason=f"content matches; environment differs: {keys_text}",
                expected_sha256=expected,
                actual_sha256=live_sha,
                content_matches=True,
                temporal_matches=temporal_matches,
                environment_matches=False,
                environment_diff=environment_diff,
            )

    return TableSnapshotCheck(
        status="match",
        expected_sha256=expected,
        actual_sha256=live_sha,
        content_matches=True,
        temporal_matches=temporal_matches,
        environment_matches=environment_matches,
    )


def verify_table_snapshot_bytes(snapshot: TableSnapshot, raw: bytes) -> bool:
    """Whether archived result bytes match `snapshot.result_sha256`."""
    return bool(snapshot.result_sha256) and raw_digest(raw) == snapshot.result_sha256


__all__ = [
    "Attestation",
    "AttestationVerifier",
    "HttpAttestationVerifier",
    "HmacAttestationVerifier",
    "CaptureStatus",
    "CaptureStore",
    "ExtractionCheck",
    "ExtractionKind",
    "ExtractorIdentity",
    "FileCaptureStore",
    "InMemoryCaptureStore",
    "ResolvedSource",
    "SourceCapture",
    "PostgresWarehouseSource",
    "SQLiteWarehouseSource",
    "TableRead",
    "TableSnapshot",
    "TableSnapshotCheck",
    "WarehouseSource",
    "attestation_signing_payload",
    "build_capture",
    "build_table_snapshot",
    "canonical_content_bytes",
    "capture_from_metadata",
    "duplicate_attestation_keys",
    "duplicate_attestation_outputs",
    "package_version",
    "raw_digest",
    "table_query_digest",
    "verify_attestation",
    "verify_capture_bytes",
    "verify_extraction",
    "verify_table_snapshot",
    "verify_table_snapshot_bytes",
]
