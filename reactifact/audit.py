"""reactifact.audit — answer provenance and reproducibility (§34, §55, §56).

Two things an auditable agent needs, both offline and dependency-free:

1. `build_report(context, answer)` — a self-contained record of *why* an answer
   exists: the answer's content hash, the provenance chain behind it
   (`supported_by` / `derived_from` / `materialized_from` / …), each artifact's
   version, author and content hash, and the source locators it rests on.
   Exportable as JSON (machine-checkable) or Markdown (human/regulator-readable).

2. `context_hash(context)` — a sha256 over the run's canonical state
   (artifacts + relations + version). Two runs that produce the same state hash
   the same; recording it with a `ReplayLLM` recording turns "is this run
   reproducible?" into a string comparison (`reactifact replay --verify <hash>`,
   and the `fintech_audit` example).

Hashes are sha256 over canonical (sorted, JSON-safe) content, so the *hash*
fields are reproducible: the same state yields the same `context_sha256` and
per-artifact hashes, run to run. The report also carries `created_at` values
for a human reader, so the full JSON is not byte-identical across runs — the
fingerprint is.
"""

from __future__ import annotations

import functools
import hashlib
import json
import os
import shutil
import subprocess
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from .artifacts import Artifact
from .capture import (
    Attestation,
    CaptureStatus,
    ExtractionKind,
    ExtractorIdentity,
    SourceCapture,
    TableSnapshot,
    duplicate_attestation_keys,
    duplicate_attestation_outputs,
)
from .consume.correlated import ReplayRecord
from .context import Context
from .expectations import ExpectationManifest, ExpectationResult
from .legacy.canonical_json_v1 import (
    CANONICALIZATION_VERSION as LEGACY_CANONICALIZATION_VERSION,
)
from .legacy.canonical_json_v1 import canonical_json_v1

#: Relations followed by default when walking an answer's provenance chain.
from .provenance import DEFAULT_RELATIONS as DEFAULT_RELATIONS
from .provenance import RelationRef, default_relations, relation_name

HASH_ALGORITHM = "sha256"
CONTEXT_HASH_ALGORITHM = HASH_ALGORITHM
#: Tag of the canonicalization used by `data_hash`/`context_hash` today.
CANONICALIZATION_VERSION = LEGACY_CANONICALIZATION_VERSION
CONTEXT_HASH_SCOPE = (
    "state: context.version + sorted artifacts (id, type, version, "
    "content_sha256) + sorted relations (source, relation, target); "
    "excludes timestamps and code/model/prompt/policy versions"
)
Canonicalizer = Callable[[Any], str]
_CANONICALIZERS: dict[str, Canonicalizer] = {}


def register_canonicalizer(version: str, canonicalizer: Canonicalizer) -> None:
    """Register a named canonicalizer so old receipts stay re-verifiable.

    Receipts carry `hash_canonicalization`; verifying one only needs that old
    canonicalizer registered under its tag, not old code branches in the main
    path.
    """
    if not version.strip():
        raise ValueError("canonicalization version must be non-empty")
    _CANONICALIZERS[version] = canonicalizer


def canonical_json(value: Any, *, version: str = CANONICALIZATION_VERSION) -> str:
    """Canonical text for hashing under a registered canonicalization tag."""
    canonicalizer = _CANONICALIZERS.get(version)
    if canonicalizer is None:
        raise ValueError(f"unknown canonicalization version {version!r}")
    return canonicalizer(value)


register_canonicalizer(CANONICALIZATION_VERSION, canonical_json_v1)


def data_hash(value: Any, *, canonicalization: str = CANONICALIZATION_VERSION) -> str:
    """sha256 of a value's canonical JSON — a stable content fingerprint."""
    return hashlib.sha256(
        canonical_json(value, version=canonicalization).encode("utf-8")
    ).hexdigest()


def artifact_hash(
    artifact: Artifact[Any],
    *,
    canonicalization: str = CANONICALIZATION_VERSION,
) -> str:
    """Content hash of one artifact's data (its type + id are not included)."""
    return data_hash(artifact.data, canonicalization=canonicalization)


def context_hash(
    context: Context,
    *,
    canonicalization: str = CANONICALIZATION_VERSION,
) -> str:
    """sha256 over the run's canonical state: version, artifacts, relations.

    Includes each artifact's id, type, version and canonical content hash, plus
    every relation edge — everything that makes two runs' states the same or
    different. Timestamps are deliberately excluded, so a re-run that reaches
    the same state hashes identically.

    This is a fingerprint of the *state*, not of the code, model or prompt that
    produced it: those live on `RunTrace` (`LLMCall.provider`/`model`/
    `prompt_hash`/`response_format`) and, for portable audit receipts, on
    `AuditReport.code_version`/`model_id`/`prompt_version`.
    """
    artifacts = [
        {
            "id": artifact.id,
            "type": type(artifact.data).__name__,
            "version": artifact.version,
            "sha256": artifact_hash(artifact, canonicalization=canonicalization),
        }
        for artifact in sorted(context.list_artifacts(), key=lambda a: a.id)
    ]
    relations = sorted(
        (rel.source_id, rel.relation, rel.target_id) for rel in context.relations()
    )
    payload = {
        "version": context.version,
        "artifacts": artifacts,
        "relations": relations,
    }
    return hashlib.sha256(
        canonical_json(payload, version=canonicalization).encode("utf-8")
    ).hexdigest()


class ProvenanceEntry(BaseModel):
    """One artifact in an answer's provenance chain, with its content hash."""

    artifact_id: str
    data_type: str
    version: int
    sha256: str
    produced_by: str = ""
    created_at: datetime | None = None


def _inspect_git_tree(root: Path) -> tuple[str, bool] | None:
    """`(describe, dirty)` for the git work tree containing `root`, if any.

    Uses `git describe --tags --always --dirty` so a checkout at a tagged
    release reports the tag and a checkout with uncommitted changes is marked
    dirty. Returns `None` outside a git work tree (for example an installed
    wheel) or when git is unavailable.
    """
    git = shutil.which("git")
    if git is None:
        return None
    try:
        completed = subprocess.run(
            [git, "-C", str(root), "describe", "--tags", "--always", "--dirty"],
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    described = completed.stdout.strip()
    if completed.returncode != 0 or not described:
        return None
    dirty = described.endswith("-dirty")
    if dirty:
        described = described[: -len("-dirty")]
    return described, dirty


@functools.lru_cache(maxsize=1)
def _git_code_state() -> tuple[str, bool] | None:
    """Cached `(describe, dirty)` for the reactifact package's work tree."""
    return _inspect_git_tree(Path(__file__).resolve().parent)


def _default_code_version() -> str:
    """Deployment code version for receipts.

    `REACTIFACT_CODE_VERSION` (e.g. a git SHA injected by CI/deploy) wins;
    otherwise a source checkout reports `git describe` (tag or commit, without
    the `-dirty` suffix — dirty is a separate field); an installed distribution
    falls back to the reactifact version.
    """
    configured = os.getenv("REACTIFACT_CODE_VERSION", "").strip()
    if configured:
        return configured
    git_state = _git_code_state()
    if git_state is not None:
        return git_state[0]
    try:
        from . import __version__
    except Exception:  # pragma: no cover - package metadata is best-effort
        return ""
    return str(__version__)


def _default_code_version_dirty() -> bool | None:
    """Whether the deployed code tree was dirty; `None` when unknown.

    `REACTIFACT_CODE_VERSION_DIRTY` wins; otherwise a git checkout reports
    `git describe --dirty`, and a non-git install stays unknown (`None`) rather
    than claiming a clean tree.
    """
    raw = os.getenv("REACTIFACT_CODE_VERSION_DIRTY", "").strip().lower()
    if raw in {"1", "true", "yes", "on"}:
        return True
    if raw in {"0", "false", "no", "off"}:
        return False
    git_state = _git_code_state()
    if git_state is not None:
        return git_state[1]
    return None


def _default_model_id(context: Context) -> str:
    llm = getattr(getattr(context, "resources", None), "llm", None)
    if llm is None:
        return ""
    model = getattr(llm, "model", None)
    if isinstance(model, str) and model:
        return model
    return type(llm).__name__


class CaptureReceipt(BaseModel):
    """One `SourceCapture` found in the answer's provenance chain."""

    artifact_id: str
    artifact_sha256: str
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
    attestation_key_collisions: list[str] = Field(default_factory=list)
    attestation_output_collisions: list[str] = Field(default_factory=list)


class AuditReport(BaseModel):
    """A reproducible record of an answer and the evidence behind it.

    `context_sha256` covers canonical state (artifact ids/types/versions/content
    hashes and relations). The versions of the code, model and prompt that
    produced that state are recorded separately here, so a receipt from one
    deployment can be told apart from another even when the state matches.
    """

    session_id: str = ""
    context_version: int
    context_sha256: str
    answer: ProvenanceEntry
    provenance: list[ProvenanceEntry] = []
    relations: list[tuple[str, str, str]] = []
    sources: list[str] = []
    code_version: str = ""
    code_version_dirty: bool | None = None
    model_id: str = ""
    prompt_version: str = ""
    metadata: dict[str, str] = Field(default_factory=dict)
    captures: list[CaptureReceipt] = Field(default_factory=list)
    table_snapshots: list[TableSnapshot] = Field(default_factory=list)
    replays: list[ReplayRecord] = Field(default_factory=list)
    expectation_manifests: list[ExpectationManifest] = Field(default_factory=list)
    expectation_results: list[ExpectationResult] = Field(default_factory=list)
    hash_algorithm: str = HASH_ALGORITHM
    hash_canonicalization: str = CANONICALIZATION_VERSION
    hash_scope: str = CONTEXT_HASH_SCOPE


def _entry(
    artifact: Artifact[Any],
    produced_by: str,
    *,
    canonicalization: str = CANONICALIZATION_VERSION,
) -> ProvenanceEntry:
    return ProvenanceEntry(
        artifact_id=artifact.id,
        data_type=type(artifact.data).__name__,
        version=artifact.version,
        sha256=artifact_hash(artifact, canonicalization=canonicalization),
        produced_by=produced_by,
        created_at=artifact.created_at,
    )


def _capture_receipt(
    artifact: Artifact[SourceCapture],
    *,
    canonicalization: str = CANONICALIZATION_VERSION,
) -> CaptureReceipt:
    data = artifact.data
    key_collisions = sorted(duplicate_attestation_keys(data.attestations))
    # Byte-identical output is expected from deterministic verifiers; only
    # flag it for model/attested extraction or when the kind is unknown.
    deterministic = (
        data.extractor is not None
        and data.extractor.kind is ExtractionKind.DETERMINISTIC
    )
    output_collisions = (
        []
        if deterministic
        else sorted(duplicate_attestation_outputs(data.attestations))
    )
    return CaptureReceipt(
        artifact_id=artifact.id,
        artifact_sha256=artifact_hash(artifact, canonicalization=canonicalization),
        source_id=data.source_id,
        locator=data.locator,
        fragment=data.fragment,
        status=data.status,
        raw_sha256=data.raw_sha256,
        raw_bytes=data.raw_bytes,
        content_type=data.content_type,
        source_revision=data.source_revision,
        extractor=data.extractor,
        retrieval=dict(data.retrieval),
        raw_archived=data.raw_archived,
        error=data.error,
        attestations=list(data.attestations),
        attestation_key_collisions=key_collisions,
        attestation_output_collisions=output_collisions,
    )


def _producers(context: Context) -> dict[str, str]:
    """artifact_id → author of the commit that last wrote it (from history)."""
    producers: dict[str, str] = {}
    for commit in context.history():
        for write in commit.writes:
            producers[write.artifact_id] = commit.author
    return producers


def _resolve_answer(context: Context, answer: Artifact[Any] | str) -> Artifact[Any]:
    if isinstance(answer, Artifact):
        return answer
    artifact = context.get(answer)
    if artifact is None:
        raise KeyError(f"answer artifact {answer!r} not found in context")
    return artifact


def build_report(
    context: Context,
    answer: Artifact[Any] | str,
    *,
    relations: Sequence[RelationRef] | None = None,
    session_id: str = "",
    code_version: str | None = None,
    model_id: str | None = None,
    prompt_version: str | None = None,
    metadata: Mapping[str, str] | None = None,
    code_version_dirty: bool | None = None,
    canonicalization: str | None = None,
) -> AuditReport:
    """Walks the provenance chain behind `answer` into a verifiable report.

    Breadth-first over `context.relations()`, following `relations` (all by
    default), so every artifact that contributed to the answer is included with
    its content hash and producing author. `SourceRef` locators in the chain
    become `sources`.

    `code_version=` defaults to `REACTIFACT_CODE_VERSION`, then `git describe`
    in a source checkout, then the reactifact version; `code_version_dirty=`
    defaults to `REACTIFACT_CODE_VERSION_DIRTY`, then `git describe --dirty`
    (`None` when neither applies); `model_id=` defaults to the configured
    provider's model (or class name); `prompt_version=` and `metadata=` are
    explicit caller-supplied version markers (e.g. policy_version). They are
    recorded alongside the state hash, not inside it. `canonicalization=` selects a
    registered canonicalizer tag (defaults to `canonical-json-v1`) so an old
    receipt can be re-derived after the default form changes.
    """
    followed = (
        {relation_name(item) for item in relations}
        if relations is not None
        else set(default_relations())
    )
    version = CANONICALIZATION_VERSION if canonicalization is None else canonicalization
    answer_artifact = _resolve_answer(context, answer)
    producers = _producers(context)

    entries: list[ProvenanceEntry] = []
    edges: list[tuple[str, str, str]] = []
    sources: list[str] = []
    captures: list[CaptureReceipt] = []
    visited: set[str] = set()
    queue = [answer_artifact]
    while queue:
        artifact = queue.pop(0)
        if artifact.id in visited:
            continue
        visited.add(artifact.id)
        entries.append(
            _entry(
                artifact,
                producers.get(artifact.id, ""),
                canonicalization=version,
            )
        )
        if isinstance(artifact.data, SourceCapture):
            captures.append(_capture_receipt(artifact, canonicalization=version))
        locator = getattr(artifact.data, "locator", None)
        if isinstance(locator, str) and locator and locator not in sources:
            sources.append(locator)
        for rel in context.relations(source_id=artifact.id):
            if rel.relation not in followed:
                continue
            edges.append((rel.source_id, rel.relation, rel.target_id))
            target = context.get(rel.target_id)
            if target is not None and target.id not in visited:
                queue.append(target)

    return AuditReport(
        session_id=session_id,
        context_version=context.version,
        context_sha256=context_hash(context, canonicalization=version),
        answer=entries[0],
        provenance=entries[1:],
        relations=edges,
        sources=sources,
        code_version=(
            _default_code_version() if code_version is None else str(code_version)
        ),
        code_version_dirty=(
            _default_code_version_dirty()
            if code_version_dirty is None
            else bool(code_version_dirty)
        ),
        model_id=_default_model_id(context) if model_id is None else str(model_id),
        prompt_version="" if prompt_version is None else str(prompt_version),
        metadata=dict(metadata or {}),
        captures=captures,
        table_snapshots=[
            artifact.data for artifact in context.list_artifacts(TableSnapshot)
        ],
        replays=[artifact.data for artifact in context.list_artifacts(ReplayRecord)],
        expectation_manifests=[
            artifact.data for artifact in context.list_artifacts(ExpectationManifest)
        ],
        expectation_results=[
            artifact.data for artifact in context.list_artifacts(ExpectationResult)
        ],
        hash_canonicalization=version,
    )


def report_to_json(report: AuditReport, *, indent: int | None = 2) -> str:
    """The report as canonical JSON (sorted keys → reproducible bytes)."""
    return json.dumps(
        report.model_dump(mode="json"),
        indent=indent,
        sort_keys=True,
        ensure_ascii=False,
    )


def report_to_markdown(report: AuditReport) -> str:
    """The report as Markdown — for a PR comment, a ticket, or a regulator."""
    lines = [
        "# Audit report",
        "",
        f"- context version: {report.context_version}",
        f"- context sha256: `{report.context_sha256}`",
        f"- hash algorithm: {report.hash_algorithm}",
        f"- hash canonicalization: {report.hash_canonicalization}",
        f"- hash scope: {report.hash_scope}",
        f"- session: {report.session_id or '(none)'}",
    ]
    for label, value in (
        ("code version", report.code_version),
        ("model", report.model_id),
        ("prompt version", report.prompt_version),
    ):
        if value:
            lines.append(f"- {label}: `{value}`")
    if report.code_version_dirty is not None:
        lines.append(
            f"- code version dirty: {'yes' if report.code_version_dirty else 'no'}"
        )
    if report.metadata:
        rendered = ", ".join(
            f"{key}=`{value}`" for key, value in sorted(report.metadata.items())
        )
        lines.append(f"- metadata: {rendered}")
    lines += [
        "",
        "## Answer",
        "",
        f"- `{report.answer.artifact_id}` ({report.answer.data_type}, "
        f"v{report.answer.version})",
        f"- sha256: `{report.answer.sha256}`",
        f"- produced by: {report.answer.produced_by or '(seed)'}",
        "",
        "## Provenance",
        "",
        "| artifact | type | v | sha256 | produced by |",
        "| --- | --- | --- | --- | --- |",
    ]
    for entry in [report.answer, *report.provenance]:
        lines.append(
            f"| `{entry.artifact_id}` | {entry.data_type} | {entry.version} | "
            f"`{entry.sha256[:12]}…` | {entry.produced_by or '(seed)'} |"
        )
    if report.relations:
        lines += ["", "## Edges", ""]
        lines += [f"- `{s}` —{r}→ `{t}`" for s, r, t in report.relations]
    if report.captures:
        lines += [
            "",
            "## Captures",
            "",
            "| capture | locator | status | raw sha256 | extractor | revision |",
            "| --- | --- | --- | --- | --- | --- |",
        ]
        for capture in report.captures:
            extractor = capture.extractor
            label = (
                f"{extractor.id}@{extractor.version or '?'}"
                if extractor is not None
                else "(unknown)"
            )
            if extractor is not None and extractor.config_sha256:
                label += f" cfg:{extractor.config_sha256[:8]}"
            raw_sha = f"`{capture.raw_sha256[:12]}…`" if capture.raw_sha256 else "—"
            lines.append(
                f"| `{capture.artifact_id}` | `{capture.locator}` | "
                f"{capture.status.value} | {raw_sha} | `{label}` | "
                f"{capture.source_revision or '—'} |"
            )
    if report.table_snapshots:
        lines += [
            "",
            "## Table snapshots",
            "",
            "| snapshot | table | snapshot id | as-of | query sha256 | result sha256 | capture sha256 |",
            "| --- | --- | --- | --- | --- | --- | --- |",
        ]
        for snapshot in report.table_snapshots:
            lines.append(
                f"| `{snapshot.source_id}` | `{snapshot.locator}` | "
                f"`{snapshot.snapshot_id or '—'}` | `{snapshot.as_of or '—'}` | "
                f"`{snapshot.query_sha256[:12]}…` | "
                f"`{snapshot.result_sha256[:12]}…` | "
                f"`{snapshot.capture_sha256[:12]}…` |"
            )
    if report.replays:
        lines += [
            "",
            "## Replay provenance",
            "",
            "| mode | accepted | expected | actual | actor | code | reason |",
            "| --- | --- | --- | --- | --- | --- | --- |",
        ]
        for record in report.replays:
            drift = record.drift
            expected = (
                f"`{drift.expected_sha256[:12]}…`" if drift.expected_sha256 else "—"
            )
            actual = f"`{drift.actual_sha256[:12]}…`" if drift.actual_sha256 else "—"
            code = drift.reason_code or "—"
            if drift.reason_code and drift.reason_code_status == "unclassified":
                code = f"{code} (unclassified)"
            lines.append(
                f"| {drift.mode} | {'yes' if drift.accepted else 'no'} | "
                f"{expected} | {actual} | {drift.actor or '—'} | "
                f"{code} | {drift.reason or '—'} |"
            )
    if report.expectation_manifests:
        lines += ["", "## Expectations", ""]
        for manifest in report.expectation_manifests:
            lines.append(
                f"- manifest `{manifest.manifest_sha256}` "
                f"({len(manifest.expectations)} expectation(s))"
            )
            for expectation in manifest.expectations:
                target = expectation.artifact_type or "*"
                field_name = f".{expectation.field}" if expectation.field else ""
                op = expectation.op.value
                lines.append(
                    f"  - `{expectation.id}`: `{target}{field_name}` `{op}` "
                    f"{expectation.value!r}"
                )
    if report.expectation_results:
        lines += [
            "",
            "### Expectation results",
            "",
            "| expectation | artifact | passed | message |",
            "| --- | --- | --- | --- |",
        ]
        for item in report.expectation_results:
            lines.append(
                f"| `{item.expectation_id}` | `{item.artifact_id}` | "
                f"{'yes' if item.passed else 'no'} | {item.message or '—'} |"
            )
    if report.sources:
        lines += ["", "## Sources", ""]
        lines += [f"- `{source}`" for source in report.sources]
    return "\n".join(lines) + "\n"


__all__ = [
    "CANONICALIZATION_VERSION",
    "CONTEXT_HASH_ALGORITHM",
    "CONTEXT_HASH_SCOPE",
    "HASH_ALGORITHM",
    "DEFAULT_RELATIONS",
    "AuditReport",
    "CaptureReceipt",
    "ProvenanceEntry",
    "artifact_hash",
    "build_report",
    "canonical_json",
    "context_hash",
    "data_hash",
    "register_canonicalizer",
    "report_to_json",
    "report_to_markdown",
]
