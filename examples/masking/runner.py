"""Run the demo, record what crossed the wire, and check the invariant."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass

from reactifact import RunConfig, RuntimeResources
from reactifact.masking import MaskEvent
from reactifact.providers import LLMProvider

from .directory import EMPLOYEES, employee_table
from .models import Analysis, DirectoryRequest, Report, TopEmployee
from .offline import OfflineAnalyst, RecordingProvider
from .pipeline import JSON_PIPELINE, TEXT_PIPELINE
from .policy import build_llm

PII_FIELDS = ("name", "email", "phone", "ssn")


@dataclass(frozen=True)
class DemoResult:
    wire: str
    masked_answer: str
    answer: str
    counts: Mapping[str, int]
    report: Report | None = None
    structured: bool = False
    model: str = ""


def run_demo(
    inner: LLMProvider | None = None,
    *,
    structured: bool = False,
) -> DemoResult:
    """Run the analysis; `inner=None` uses the offline stand-in.

    `structured=True` asks for the typed `Report` through `llm.structured()`;
    the default keeps the free-text `Analysis` that a chat-style app uses.
    """
    provider = RecordingProvider(inner if inner is not None else OfflineAnalyst())
    events: list[MaskEvent] = []
    pipeline = JSON_PIPELINE if structured else TEXT_PIPELINE
    app = pipeline.to_application(
        config=RunConfig(
            resources=RuntimeResources(llm=build_llm(provider, events.append))
        )
    )
    result = app.run(DirectoryRequest(table=employee_table()))

    report: Report | None = None
    answer = ""
    if structured:
        report_artifact = result.context.latest(Report)
        if report_artifact is not None:
            report = report_artifact.data
            answer = render(report)
    else:
        text_artifact = result.context.latest(Analysis)
        if text_artifact is not None:
            answer = text_artifact.data.text
    return DemoResult(
        wire=provider.last_payload,
        masked_answer=provider.last_answer,
        answer=answer,
        counts=events[-1].counts if events else {},
        report=report,
        structured=structured,
        model=str(getattr(inner, "model", "") or ""),
    )


def expected_report() -> Report:
    """The correct answer, computed from the sample data itself."""
    ranked = sorted(EMPLOYEES, key=lambda employee: employee.salary, reverse=True)
    top = ranked[0]
    totals: Counter[str] = Counter()
    for employee in EMPLOYEES:
        totals[employee.department] += employee.salary
    department, cost = totals.most_common(1)[0]
    average = sum(employee.salary for employee in EMPLOYEES) / len(EMPLOYEES)
    return Report(
        highest=TopEmployee(
            name=top.name,
            email=top.email,
            phone=top.phone,
            salary=top.salary,
        ),
        top3=[employee.name for employee in ranked[:3]],
        department=department,
        department_cost=cost,
        average_salary=round(average),
    )


def render(report: Report) -> str:
    podium = "; ".join(
        f"{index}. {name}" for index, name in enumerate(report.top3, start=1)
    )
    return "\n".join(
        [
            f"highest: {report.highest.name} "
            f"({report.highest.email}, {report.highest.phone}) — "
            f"{report.highest.salary}",
            f"top3: {podium}",
            f"department: {report.department} — {report.department_cost}",
            f"average: {report.average_salary}",
        ]
    )


def compare(report: Report) -> list[str]:
    """Field-by-field differences from the correct answer, for `--live`."""
    expected = expected_report()
    problems: list[str] = []
    for field in ("highest", "top3", "department", "department_cost", "average_salary"):
        got = getattr(report, field)
        want = getattr(expected, field)
        if got != want:
            problems.append(f"{field}: expected {want!r}, got {got!r}")
    return problems


def reference() -> str:
    report = expected_report()
    return (
        f"reference: highest {report.highest.name}/{report.highest.salary}; "
        f"top3 {', '.join(report.top3)}; "
        f"department {report.department}/{report.department_cost}; "
        f"average {report.average_salary}"
    )


def check(result: DemoResult, *, live: bool = False) -> list[str]:
    """The demo's contract: no original leaves, no placeholder comes back.

    Correctness is checked offline only. A live model may refuse, reformat or
    simply be wrong; `--live` reports that separately instead of failing the
    privacy invariant.
    """
    problems: list[str] = []
    for employee in EMPLOYEES:
        for field in PII_FIELDS:
            value = getattr(employee, field)
            if value in result.wire:
                problems.append(f"leaked to the vendor: {value}")
        token = f"[[PERSON:{employee.id}]]"
        if (
            not live
            and not result.structured
            and token in result.masked_answer
            and employee.name not in result.answer
        ):
            problems.append(f"not restored: {employee.name}")
    for marker in ("[[PERSON:", "[[EMAIL:", "[[PHONE:", "[[US_SSN:"):
        if marker in result.answer:
            problems.append(f"placeholder left in the artifact: {marker}")
    if not live and result.structured:
        if result.report is None:
            problems.append("no Report")
        else:
            problems.extend(compare(result.report))
    return problems


__all__ = [
    "DemoResult",
    "check",
    "compare",
    "expected_report",
    "reference",
    "render",
    "run_demo",
]
