"""Native compiled-Flow scheduler package facade.

The public import path is still ``reactifact.flow.compiled``; implementation is
split into cohesive internal modules.
"""

from __future__ import annotations

from .compile import compile_flow as compile_flow
from .compiled_flow import CompiledFlow
from .group import CompiledGroup
from .node import CompiledNode
from .params import _annotation_types as _annotation_types
from .params import _is_unscoped as _is_unscoped
from .params import _service_for as _service_for
from .signature import _return_info as _return_info

__all__ = ["CompiledFlow", "CompiledGroup", "CompiledNode"]
