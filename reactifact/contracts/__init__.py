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
]
