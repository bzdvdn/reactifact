"""Two flows over the same prompt: free text and typed output.

The prompt is identical (`prompts.py`); only the output contract differs. Both
go through the same `MaskingLLM`, so both get placeholders on the wire and
originals in the artifact.
"""

from __future__ import annotations

from reactifact import Flow, Message
from reactifact.providers import LLMProvider

from .models import Analysis, DirectoryRequest, Report
from .prompts import SYSTEM, build_user


async def analyze_directory(
    request: DirectoryRequest,
    llm: LLMProvider,
) -> Analysis:
    """Free-text path: `llm.chat` and a text artifact."""
    response = await llm.chat(
        [
            Message.system(SYSTEM),
            Message.user(build_user(request.table, request.question)),
        ]
    )
    return Analysis(text=response.text if response is not None else "")


async def analyze_directory_json(
    request: DirectoryRequest,
    llm: LLMProvider,
) -> Report:
    """Typed path: `llm.structured` and a validated `Report`."""
    report = await llm.structured(
        Report,
        system=SYSTEM,
        user=build_user(request.table, request.question),
        temperature=0.0,
    )
    if report is None:
        raise ValueError("the model did not return a valid Report")
    return report


flow_text = Flow(name="masking-text")
_text_request = flow_text.input(DirectoryRequest)
flow_text.output(
    flow_text.node(
        analyze_directory,
        inputs={"request": _text_request},
        name="analyze_directory",
    )
)
TEXT_FLOW = flow_text

flow_json = Flow(name="masking-json")
_json_request = flow_json.input(DirectoryRequest)
flow_json.output(
    flow_json.node(
        analyze_directory_json,
        inputs={"request": _json_request},
        name="analyze_directory_json",
    )
)
JSON_FLOW = flow_json

__all__ = [
    "JSON_FLOW",
    "TEXT_FLOW",
    "analyze_directory",
    "analyze_directory_json",
    "flow_json",
    "flow_text",
]
