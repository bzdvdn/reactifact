"""The masking policy: identity and contact data out, analysis data stays.

- **people** are matched from a dictionary, not by a regex: the HR system knows
  its employees. The label is the business ID (`[[PERSON:EMP-010]]`), so the
  model can join a placeholder with the readable `EMP-010` column.
- **emails / SSNs** use the conservative defaults from `reactifact.redaction`.
- **phones** need an explicit pattern: the defaults deliberately do not guess
  at phone numbers.
- **role, department, project and salary** stay readable — the questions are
  about them, and they identify nobody.
- **API keys** are blocked outright: a detected secret never leaves at all.
"""

from __future__ import annotations

from collections.abc import Callable

from reactifact.masking import (
    DictionaryDetector,
    MaskEvent,
    MaskingLLM,
    MaskingPolicy,
    RegexDetector,
)
from reactifact.providers import LLMProvider

from .directory import EMPLOYEES
from .kinds import Kind

#: Loosely formatted international numbers: +1-555-123-4567, +44-20-7946-0123.
PHONE = r"\+\d[\d\s-]{7,}\d"


def aliases() -> dict[str, str]:
    """Full name -> business ID, used as the placeholder label."""
    return {employee.name: employee.id for employee in EMPLOYEES}


def build_llm(
    provider: LLMProvider,
    on_event: Callable[[MaskEvent], None] | None = None,
) -> MaskingLLM:
    """Wrap a provider: the model sees placeholders, the app sees originals.

    This is the whole integration a real application writes::

        resources = RuntimeResources(llm=build_llm(from_env()))

    No provider subclass is needed. The prompt is not touched here either:
    `MaskingLLM` adds its own short placeholder hint to the request. Department
    and project are not detected at all, which is why the analysis can still
    name them.
    """
    return MaskingLLM(
        provider,
        detectors=[
            DictionaryDetector(aliases(), kind=Kind.PERSON),
            RegexDetector(),
            RegexDetector(patterns=[(Kind.PHONE, PHONE)]),
        ],
        policy=MaskingPolicy(
            actions={
                Kind.PERSON: "mask",
                Kind.EMAIL: "mask",
                Kind.PHONE: "mask",
                Kind.SSN: "mask",
                "api_key": "block",
                "bearer": "block",
            }
        ),
        on_event=on_event,
        scope="directory",
    )


__all__ = ["PHONE", "aliases", "build_llm"]
