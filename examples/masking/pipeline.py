"""Two pipelines over the same prompt: free text and typed output.

The prompt is identical (`prompts.py`); only the output contract differs. Both
go through the same `MaskingLLM`, so both get placeholders on the wire and
originals in the artifact.
"""

from __future__ import annotations

from reactifact import Message, Pipeline, Step
from reactifact.providers import LLMProvider

from .models import Analysis, DirectoryRequest, Report
from .prompts import SYSTEM, build_user


class AnalyzeDirectory(Step):
    """Free-text path: `llm.chat` and a text artifact."""

    async def run(self, request: DirectoryRequest, llm: LLMProvider) -> Analysis:
        response = await llm.chat(
            [
                Message.system(SYSTEM),
                Message.user(build_user(request.table, request.question)),
            ]
        )
        return Analysis(text=response.text if response is not None else "")


class AnalyzeDirectoryJson(Step):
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


TEXT_PIPELINE = Pipeline(seed_type=DirectoryRequest, answer_type=Analysis)
TEXT_PIPELINE.on(DirectoryRequest, AnalyzeDirectory(), name="analyze")

JSON_PIPELINE = Pipeline(seed_type=DirectoryRequest, answer_type=Report)
JSON_PIPELINE.on(DirectoryRequest, AnalyzeDirectoryJson(), name="analyze")


__all__ = [
    "AnalyzeDirectory",
    "AnalyzeDirectoryJson",
    "JSON_PIPELINE",
    "TEXT_PIPELINE",
]
