"""Public facade for static Flow contracts.

The implementation is split by concern:

- `models` — typed contract dataclasses and `ContractReport`;
- `describe` — derive contracts from compiled Flow nodes;
- `serialize` — JSON-ready dict snapshots;
- `ports` — shared typed-port labels/signatures;
- `mermaid`, `html`, `markdown` — report renderers.

Existing imports from `reactifact.contracts.report` keep working through this
module.
"""

from __future__ import annotations

from .describe import describe_contracts
from .models import (
    AgentContract,
    BranchCaseContract,
    BranchContract,
    ConsumeContract,
    ContractReport,
    ExpectationContract,
    PortContract,
    StageContract,
    StepContract,
    ToolContract,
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
    "describe_contracts",
]
