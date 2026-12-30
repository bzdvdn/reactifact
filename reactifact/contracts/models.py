"""Typed contract models and the public `ContractReport` value object."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from ..flow.specs import SelectSpec

if TYPE_CHECKING:
    from ..expectations import (
        ExpectationStageAck,
        ExpectationWaiver,
        ExpectationWaiverPolicy,
    )
    from .wiring import WiringReport


@dataclass(frozen=True)
class PortContract:
    """One typed input or output port with its lifecycle contract."""

    artifact: str
    events: tuple[str, ...] = ("created",)
    required: bool = True
    collection: bool = False
    unscoped: bool = False
    read_only: bool = False
    debounce: bool = False
    condition: str = ""
    include_subclasses: bool = False
    join: bool = False


@dataclass(frozen=True)
class ConsumeContract:
    artifact: str
    kind: str = "Consume"
    wakes: bool = True
    condition: str = ""
    debounce: bool = False
    include_subclasses: bool = False
    events: tuple[str, ...] = ()


@dataclass(frozen=True)
class ToolContract:
    name: str
    description: str = ""
    destructive: bool = False
    timeout: float | None = None
    retry: dict[str, Any] | None = None
    schema: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class StepContract:
    name: str
    kind: str
    on: tuple[ConsumeContract, ...] = ()
    consumes: tuple[ConsumeContract, ...] = ()
    produces: tuple[str, ...] = ()
    deletes: tuple[str, ...] = ()
    tools: tuple[ToolContract, ...] = ()
    priority: int = 0
    timeout: float | None = None
    retry: dict[str, Any] | None = None
    reads: tuple[SelectSpec, ...] = ()
    inputs: tuple[PortContract, ...] = ()
    outputs: tuple[PortContract, ...] = ()


@dataclass(frozen=True)
class AgentContract:
    name: str
    kind: str
    stage: str = ""
    consumes: tuple[ConsumeContract, ...] = ()
    produces: tuple[str, ...] = ()
    deletes: tuple[str, ...] = ()
    steps: tuple[StepContract, ...] = ()


@dataclass(frozen=True)
class StageContract:
    """One ordered execution stage and the nodes it contains."""

    name: str
    order: int = 0
    reopen: bool = False
    wake: str = "turn"
    nodes: tuple[str, ...] = ()


@dataclass(frozen=True)
class BranchCaseContract:
    case: str
    outputs: tuple[str, ...] = ()
    agents: tuple[str, ...] = ()
    default: bool = False


@dataclass(frozen=True)
class BranchContract:
    name: str
    on: str
    cases: tuple[BranchCaseContract, ...] = ()
    default: str | None = None


@dataclass(frozen=True)
class ExpectationContract:
    """Declared stage/status of one expectation in `flow.describe()`."""

    id: str
    kind: str = "artifact"
    artifact_type: str = ""
    artifact_type_id: str = ""
    aggregate: str = ""
    severity: str = "warning"
    effective_severity: str = "warning"
    warn_until: str = ""
    owner: str = ""
    promoted: bool = False
    acknowledged: bool = False


@dataclass(frozen=True)
class ContractReport:
    """The declared contract of one or more Flow nodes.

    `seed_schema` / `answer_schema` are optional JSON Schemas attached by
    `Flow.describe()`; a plain `describe_contracts()` call leaves them `None`,
    so existing callers and pages are unchanged.

    The dataclass field and JSON key are `agents` for compatibility with the
    pre-Flow contract API; the human-facing pages call these units nodes.
    """

    agents: tuple[AgentContract, ...] = ()
    seed_schema: dict[str, Any] | None = None
    answer_schema: dict[str, Any] | None = None
    branches: tuple[BranchContract, ...] = ()
    #: The reading view (`Flow.wiring()`/`build_wiring`), when available.
    wiring: WiringReport | None = None
    stages: tuple[StageContract, ...] = ()
    #: Explicit expectation waivers visible in `flow.describe()`.
    expectation_waivers: tuple[ExpectationWaiver, ...] = ()
    #: Content-addressed expectation manifest hash for this flow (or empty).
    expectation_manifest_sha256: str = ""
    #: Waiver renewal policy configured on the flow.
    waiver_policy: ExpectationWaiverPolicy | None = None
    #: Expectation stage/status rows (effective severity, owner, promotion).
    expectations: tuple[ExpectationContract, ...] = ()
    #: Scoped acknowledgments of stage promotions.
    expectation_stage_acks: tuple[ExpectationStageAck, ...] = ()
    #: Derived counts for stage acknowledgments, shared by JSON/HTML/Markdown.
    expectation_stage_ack_summary: dict[str, int] = field(default_factory=dict)

    def to_dict(
        self,
        *,
        as_of: datetime | None = None,
        review_within: timedelta | int | float | None = None,
        generated_at: datetime | None = None,
    ) -> dict[str, Any]:
        from .serialize import report_to_dict

        return report_to_dict(
            self,
            as_of=as_of,
            review_within=review_within,
            generated_at=generated_at,
        )

    def to_json(
        self,
        *,
        indent: int | None = 2,
        as_of: datetime | None = None,
        review_within: timedelta | int | float | None = None,
        generated_at: datetime | None = None,
    ) -> str:
        return json.dumps(
            self.to_dict(
                as_of=as_of,
                review_within=review_within,
                generated_at=generated_at,
            ),
            ensure_ascii=False,
            indent=indent,
        )

    def to_mermaid(
        self,
        *,
        max_nodes: int | None = None,
        max_edges: int | None = None,
        view: str = "flow",
    ) -> str:
        """A static typed-Flow graph (or artifact-only transition view)."""
        from .mermaid import report_to_mermaid

        return report_to_mermaid(
            self, max_nodes=max_nodes, max_edges=max_edges, view=view
        )

    def to_html(
        self,
        *,
        title: str = "reactifact contracts",
        as_of: datetime | None = None,
        review_within: timedelta | int | float | None = None,
        generated_at: datetime | None = None,
        traces_url: str | None = None,
    ) -> str:
        """A self-contained HTML page (no external CSS/JS, dark-mode aware)."""
        from .html import report_to_html

        return report_to_html(
            self,
            title=title,
            as_of=as_of,
            review_within=review_within,
            generated_at=generated_at,
            traces_url=traces_url,
        )

    def to_markdown(
        self,
        *,
        as_of: datetime | None = None,
        review_within: timedelta | int | float | None = None,
        generated_at: datetime | None = None,
    ) -> str:
        from .markdown import report_to_markdown

        return report_to_markdown(
            self,
            as_of=as_of,
            review_within=review_within,
            generated_at=generated_at,
        )


__all__ = [
    "AgentContract",
    "BranchCaseContract",
    "BranchContract",
    "ConsumeContract",
    "ContractReport",
    "ExpectationContract",
    "PortContract",
    "StageContract",
    "StepContract",
    "ToolContract",
]
