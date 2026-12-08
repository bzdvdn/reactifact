"""masking — prompt masking at the provider boundary.

The model analyses an employee directory without ever seeing a name, email,
phone or SSN: `MaskingLLM` sends typed placeholders and restores them in the
reply, so the committed artifact keeps the originals.

    python -m examples.masking               # free text, offline
    python -m examples.masking --json        # typed Report, offline
    python -m examples.masking --live        # OpenRouter / OpenAI-compatible
"""

from __future__ import annotations

from .directory import EMPLOYEES, Employee, employee_table
from .kinds import Kind
from .models import Analysis, DirectoryRequest, Report, TopEmployee
from .offline import OfflineAnalyst, RecordingProvider, analyse, report
from .pipeline import (
    JSON_PIPELINE,
    TEXT_PIPELINE,
    AnalyzeDirectory,
    AnalyzeDirectoryJson,
)
from .policy import PHONE, aliases, build_llm
from .prompts import QUESTIONS, SYSTEM, build_user
from .runner import (
    DemoResult,
    check,
    compare,
    expected_report,
    reference,
    render,
    run_demo,
)

__all__ = [
    "AnalyzeDirectory",
    "AnalyzeDirectoryJson",
    "Analysis",
    "OfflineAnalyst",
    "DemoResult",
    "DirectoryRequest",
    "EMPLOYEES",
    "Employee",
    "JSON_PIPELINE",
    "Kind",
    "PHONE",
    "QUESTIONS",
    "RecordingProvider",
    "Report",
    "SYSTEM",
    "TEXT_PIPELINE",
    "TopEmployee",
    "aliases",
    "analyse",
    "build_llm",
    "build_user",
    "check",
    "compare",
    "employee_table",
    "expected_report",
    "reference",
    "render",
    "report",
    "run_demo",
]
