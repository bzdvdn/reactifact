"""Static agent contracts: the OpenAPI-shaped view of a reactifact graph."""

from .report import (
    AgentContract,
    ConsumeContract,
    ContractReport,
    PortContract,
    StageContract,
    StepContract,
    ToolContract,
    describe_contracts,
)
from .serialize import (
    CONTRACT_REPORT_SCHEMA_VERSION,
    parse_as_of,
    parse_review_within,
    review_view_from_payload,
)
from .wiring import (
    ArtifactWiring,
    StepOverlay,
    StepWiring,
    WiringOverlay,
    WiringReport,
    build_wiring,
)

__all__ = [
    "AgentContract",
    "ArtifactWiring",
    "CONTRACT_REPORT_SCHEMA_VERSION",
    "ConsumeContract",
    "StepOverlay",
    "ContractReport",
    "PortContract",
    "StageContract",
    "StepContract",
    "StepWiring",
    "ToolContract",
    "WiringOverlay",
    "WiringReport",
    "build_wiring",
    "describe_contracts",
    "parse_as_of",
    "parse_review_within",
    "review_view_from_payload",
]
