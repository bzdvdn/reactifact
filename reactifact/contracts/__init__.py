"""Static agent contracts: the OpenAPI-shaped view of a reactifact graph."""

from .report import (
    AgentContract,
    ConsumeContract,
    ContractReport,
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
    "StepContract",
    "StepWiring",
    "ToolContract",
    "WiringOverlay",
    "WiringReport",
    "build_wiring",
    "describe_contracts",
]
