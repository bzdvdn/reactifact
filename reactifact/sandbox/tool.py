"""`SandboxTool`: expose a sandbox command runner to an LLM tool loop."""

from __future__ import annotations

from collections.abc import Mapping

from pydantic import BaseModel, ConfigDict, Field

from ..resources import RuntimeResources
from ..tools import Tool, ToolOutput
from .models import SandboxPolicy, SandboxResult
from .protocol import Sandbox, SandboxBackend


class _SandboxArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    command: str = Field(
        description=(
            "Shell command to execute inside the isolated sandbox; it runs "
            "with /bin/sh -lc in the sandbox workspace."
        )
    )
    cwd: str | None = Field(
        default=None,
        description="Optional working directory inside the sandbox.",
    )
    timeout: float | None = Field(
        default=None,
        gt=0,
        description="Optional command timeout in seconds.",
    )


class SandboxTool(Tool):
    """Run commands in a `SandboxBackend` on behalf of an LLM agent.

    With `backend=` each tool call opens and closes an isolated sandbox
    (ephemeral by default). Pass an already-open `sandbox=` instead when
    commands must share files/state across calls; the caller owns its
    lifetime. A nonzero command exit code is returned as structured output,
    while backend failures raise `SandboxError` (the tool loop reports them as
    tool failures).
    """

    _args_validated_by_pydantic = True

    def __init__(
        self,
        *,
        backend: SandboxBackend | None = None,
        sandbox: Sandbox | None = None,
        policy: SandboxPolicy | None = None,
        name: str = "run_in_sandbox",
        description: str | None = None,
        env: Mapping[str, str] | None = None,
        destructive: bool = False,
        timeout: float | None = None,
    ) -> None:
        if (backend is None) == (sandbox is None):
            raise ValueError("SandboxTool requires exactly one of backend= or sandbox=")
        self.backend = backend
        self.sandbox = sandbox
        self.policy = policy
        self.env = dict(env or {})
        self.name = name
        self.description = description or (
            "Run a shell command inside an isolated sandbox workspace."
        )
        self.schema = _SandboxArgs.model_json_schema()
        self.destructive = destructive
        self.timeout = timeout
        self.args_model = _SandboxArgs

    async def execute(self, args: dict[str, object]) -> ToolOutput:
        validated = _SandboxArgs.model_validate(args)
        close = False
        if self.sandbox is not None:
            sandbox = self.sandbox
        else:
            assert self.backend is not None
            sandbox = await self.backend.open(self.policy)
            close = True
        try:
            result = await sandbox.run(
                validated.command,
                cwd=validated.cwd,
                timeout=validated.timeout,
                env=self.env or None,
            )
        finally:
            if close:
                await sandbox.close()
        return _result_output(result)


def _result_output(result: SandboxResult) -> ToolOutput:
    payload = result.model_dump(mode="json")
    parts: list[str] = []
    if result.stdout:
        parts.append(result.stdout)
    if result.stderr:
        parts.append(result.stderr)
    if result.output_limit_exceeded:
        parts.append("[output limit exceeded]")
    elif result.timed_out:
        parts.append("[command timed out]")
    elif result.exit_code != 0:
        parts.append(f"[exit code {result.exit_code}]")
    text = "\n".join(parts)
    return ToolOutput(text=text, data=payload)


def sandbox_resource(backend: SandboxBackend) -> RuntimeResources:
    """Convenience: `RuntimeResources` with `backend` registered as `SandboxBackend`."""
    resources = RuntimeResources()
    resources.register(SandboxBackend, backend)
    return resources


__all__ = ["SandboxTool", "sandbox_resource"]
