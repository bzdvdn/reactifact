"""Public type aliases shared by the Flow authoring surface."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any, TypeAlias

from .._step.select import Select, TypedSelect
from ..artifacts import Artifact, ArtifactType
from ..branching.cases import Case
from ..consume import Consume
from ..effects import Handle
from ..provenance import RelationName

#: A plain typed Python callable accepted as a Flow node.
NodeCallable: TypeAlias = Callable[..., object]

#: One artifact type / selector / wake contract accepted by ``on=``.
WakeItem: TypeAlias = "ArtifactType | str | Consume | Select[Any] | TypedSelect"
#: The ``on=`` argument: one wake item or a sequence of them.
WakeSpec: TypeAlias = "WakeItem | Sequence[WakeItem]"

#: Per-parameter selection override accepted by ``Flow.node(selects=...)``.
ParamSelect: TypeAlias = "Select[Any] | TypedSelect"
ParamSelects: TypeAlias = "Mapping[str, ParamSelect]"

#: Branch labels are strings or members of one Enum.
BranchCase: TypeAlias = Case

#: A provenance link target: an artifact handle, planned handle, or id.
LinkTarget: TypeAlias = "Artifact[Any] | Handle[Any] | str"
LinkSpec: TypeAlias = "tuple[RelationName | str, LinkTarget]"

__all__ = [
    "BranchCase",
    "LinkSpec",
    "LinkTarget",
    "NodeCallable",
    "ParamSelect",
    "ParamSelects",
    "WakeItem",
    "WakeSpec",
]
