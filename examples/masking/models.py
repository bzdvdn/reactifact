"""Artifacts for the directory analysis.

`Analysis` is the free-text path (chat-style); `Report` is the typed path used
with `structured()`. Both end up with real values because restoration happens
at the provider boundary, before the runtime commits anything.
"""

from __future__ import annotations

from pydantic import BaseModel

from .prompts import QUESTIONS


class DirectoryRequest(BaseModel):
    """The seed: the table to analyse plus the questions about it."""

    table: str
    question: str = QUESTIONS


class Analysis(BaseModel):
    """Free-text answer (the `--json`-less path)."""

    text: str


class TopEmployee(BaseModel):
    name: str
    email: str
    phone: str
    salary: int


class Report(BaseModel):
    """Typed answer (the `--json` path), ready for a UI or a check."""

    highest: TopEmployee
    top3: list[str]
    department: str
    department_cost: int
    average_salary: int


__all__ = ["Analysis", "DirectoryRequest", "Report", "TopEmployee"]
