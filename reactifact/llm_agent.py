"""Compatibility re-exports for the old LLM agent module.

New code imports from `reactifact.binding` or `reactifact.binding.tool`.
"""

from __future__ import annotations

from .binding.tool import HITLToolLoop, ToolLoop

#: Historical names: these are tool-loop groups, not `Binding` authoring units.
LLMAgent = ToolLoop
HITLLMAgent = HITLToolLoop

__all__ = [
    "HITLLMAgent",
    "HITLToolLoop",
    "LLMAgent",
    "ToolLoop",
]
