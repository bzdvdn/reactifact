"""Typed artifacts for the sandbox execution example."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class CodeTask(BaseModel):
    """A Python snippet to execute inside the sandbox."""

    title: str = "compound growth"
    code: str = Field(
        description="Python source; it should print a JSON object to stdout."
    )


class CodeResult(BaseModel):
    """Typed result of running `CodeTask.code` in the sandbox."""

    title: str
    exit_code: int
    stdout: str = ""
    stderr: str = ""
    output: dict[str, Any] | None = None
