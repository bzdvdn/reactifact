"""Audit receipt helpers for the support example.

The receipt is the reviewable artifact behind a Reply: provenance entries,
sources, the state hash with its algorithm/canonicalization/scope, code/model/
prompt markers and the pre-registered expectation manifest.
"""

from __future__ import annotations

from typing import Any

from reactifact import Context
from reactifact.artifacts import Artifact
from reactifact.audit import AuditReport, build_report

from examples.support.models import Decision, Reply

#: Example prompt marker; recorded beside the state hash, not inside it.
PROMPT_VERSION = "support-reply-v1"


def latest_reply(context: Context) -> Artifact[Reply] | None:
    replies = context.list_artifacts(Reply)
    return max(replies, key=lambda item: item.created_at) if replies else None


def _decision_for_reply(
    context: Context, reply: Artifact[Reply]
) -> Artifact[Decision] | None:
    decisions = context.list_artifacts(Decision)
    if not decisions:
        return None
    matching = [item for item in decisions if item.data.query_id == reply.data.query_id]
    if not matching and reply.data.order_id:
        matching = [
            item for item in decisions if item.data.order_id == reply.data.order_id
        ]
    if not matching:
        return None
    return max(matching, key=lambda item: item.created_at)


def build_support_receipt(
    context: Context,
    reply: Artifact[Reply],
    *,
    prompt_version: str = PROMPT_VERSION,
    model_id: str | None = None,
) -> AuditReport:
    """Builds the audit receipt for a support reply."""
    decision = _decision_for_reply(context, reply)
    metadata: dict[str, str] = {}
    if decision is not None and decision.data.policy_version:
        metadata["policy_version"] = decision.data.policy_version
    return build_report(
        context,
        reply,
        metadata=metadata,
        model_id=model_id,
        prompt_version=prompt_version,
    )


def receipt_payload(report: AuditReport) -> dict[str, Any]:
    """JSON-safe receipt payload with content-addressed manifest digests."""
    payload = report.model_dump(mode="json")
    payload["expectation_manifests"] = [
        manifest.to_dict() for manifest in report.expectation_manifests
    ]
    return payload


def receipt_summary(report: AuditReport) -> list[str]:
    """Compact, human-readable lines for the CLI and diagnostics."""
    scope = report.hash_scope.split(":", 1)[0] if report.hash_scope else ""
    lines = [
        f"context_sha256={report.context_sha256}",
        (
            f"hash={report.hash_algorithm}/{report.hash_canonicalization} "
            f"scope={scope or '-'} (full scope in JSON receipt)"
        ),
        (
            f"code={report.code_version or '-'} "
            f"dirty={report.code_version_dirty} "
            f"model={report.model_id or '-'} "
            f"prompt={report.prompt_version or '-'}"
        ),
    ]
    if report.metadata:
        rendered = ", ".join(
            f"{key}={value}" for key, value in sorted(report.metadata.items())
        )
        lines.append(f"metadata: {rendered}")
    if report.expectation_manifests:
        manifests = ", ".join(
            manifest.manifest_sha256 for manifest in report.expectation_manifests
        )
        lines.append(
            f"expectations: manifest={manifests} "
            f"results={len(report.expectation_results)}"
        )
    if report.captures:
        lines.append(f"captures={len(report.captures)}")
    if report.replays:
        lines.append(f"replays={len(report.replays)}")
    return lines


__all__ = [
    "PROMPT_VERSION",
    "build_support_receipt",
    "latest_reply",
    "receipt_payload",
    "receipt_summary",
]
