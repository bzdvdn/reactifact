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
import hashlib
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


__all__ = [
    "Attestation",
    "AttestationVerifier",
    "CaptureStatus",
    "CaptureStore",
    "ExtractionCheck",
    "ExtractionKind",
    "ExtractorIdentity",
    "FileCaptureStore",
    "InMemoryCaptureStore",
    "ResolvedSource",
    "SourceCapture",
    "build_capture",
    "canonical_content_bytes",
    "capture_from_metadata",
    "duplicate_attestation_keys",
    "duplicate_attestation_outputs",
    "package_version",
    "raw_digest",
    "verify_attestation",
    "verify_capture_bytes",
    "verify_extraction",
]
