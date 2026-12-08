"""The production-shaped prompt: role, data, questions — and nothing else.

There is no mention of placeholders here. `MaskingLLM` adds its own short system
hint when a request actually contains them, so the application's prompt stays
about the task no matter how masking is configured.
"""

from __future__ import annotations

SYSTEM = (
    "You are a compensation analyst at Northwind. Answer strictly from the "
    "directory you are given; do not invent rows. Amounts are whole USD."
)

QUESTIONS = """\
- Who is the highest paid employee? Include their name, email and phone.
- The top 3 employees by salary.
- The department with the largest total salary cost.
- The average salary across all employees."""


def build_user(table: str, question: str = QUESTIONS) -> str:
    return f"{table}\n\n{question}"


__all__ = ["QUESTIONS", "SYSTEM", "build_user"]
