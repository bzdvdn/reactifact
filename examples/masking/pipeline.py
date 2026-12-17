"""Two pipelines over the same prompt: free text and typed output.

The prompt is identical (`prompts.py`); only the output contract differs. Both
go through the same `MaskingLLM`, so both get placeholders on the wire and
originals in the artifact.
"""

from __future__ import annotations

from reactifact import Message
from reactifact.flow.legacy import Flow
from reactifact.flow.nodes import BaseNode
from reactifact.providers import LLMProvider

from .models import Analysis, DirectoryRequest, Report
from .prompts import SYSTEM, build_user


class AnalyzeDirectory(BaseNode):
    """Free-text path: `llm.chat` and a text artifact."""

    async def run(self, request: DirectoryRequest, llm: LLMProvider) -> Analysis:
        response = await llm.chat(
            [
                Message.system(SYSTEM),
                Message.user(build_user(request.table, request.question)),
            ]
        )
        return Analysis(text=response.text if response is not None else "")


class AnalyzeDirectoryJson(BaseNode):
    """Typed path: `llm.structured` and a validated `Report`."""

    async def run(self, request: DirectoryRequest, llm: LLMProvider) -> Report:
        report = await llm.structured(
            Report,
            system=SYSTEM,
            user=build_user(request.table, request.question),
            temperature=0.0,
        )
        if report is None:
            raise ValueError("the model did not return a valid Report")
        return report


TEXT_FLOW = Flow(name="masking-text")
_TEXT_NODE = AnalyzeDirectory()
TEXT_FLOW.node(_TEXT_NODE)
TEXT_FLOW.start(_TEXT_NODE).finish(_TEXT_NODE)

JSON_FLOW = Flow(name="masking-json")
_JSON_NODE = AnalyzeDirectoryJson()
JSON_FLOW.node(_JSON_NODE)
JSON_FLOW.start(_JSON_NODE).finish(_JSON_NODE)


__all__ = [
    "AnalyzeDirectory",
    "AnalyzeDirectoryJson",
    "JSON_FLOW",
    "TEXT_FLOW",
]
