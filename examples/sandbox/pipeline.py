"""Flow pipeline: CodeTask → sandboxed Python execution → CodeResult."""

from __future__ import annotations

import json
from typing import Any

from pydantic import BaseModel
from reactifact import Application, Flow, RunConfig, RunResult, RuntimeResources
from reactifact.sandbox import SandboxBackend
from reactifact.tracing import Tracer

from .models import CodeResult, CodeTask

DEFAULT_TASK = CodeTask(
    title="compound growth",
    code="""\
import json

principal = 1000
rate = 0.08
years = 5
future_value = round(principal * (1 + rate) ** years, 2)
print(json.dumps({
    "principal": principal,
    "rate": rate,
    "years": years,
    "future_value": future_value,
}))
""",
)


def _parse_output(stdout: str) -> dict[str, Any] | None:
    try:
        value = json.loads(stdout)
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None


async def run_code(task: CodeTask, sandbox: SandboxBackend) -> CodeResult:
    """Write the task script into a fresh sandbox, run it, return a typed artifact."""
    async with await sandbox.open() as box:
        await box.write_file("/workspace/task.py", task.code)
        result = await box.run(["python", "/workspace/task.py"], timeout=30.0)
    return CodeResult(
        title=task.title,
        exit_code=result.exit_code,
        stdout=result.stdout,
        stderr=result.stderr,
        output=_parse_output(result.stdout) if result.exit_code == 0 else None,
    )


FLOW = Flow("sandbox-demo")
_task = FLOW.input(CodeTask)
_result = FLOW.node(run_code, inputs={"task": _task}, name="run_code")
FLOW.output(_result)


def build_app(
    backend: SandboxBackend,
    *,
    tracer: Tracer | None = None,
) -> Application:
    """Compile the Flow with `backend` registered as a `SandboxBackend` resource."""
    resources = RuntimeResources()
    resources.register(SandboxBackend, backend)
    return FLOW.compile(config=RunConfig(resources=resources, tracer=tracer))


def run_task(
    task: CodeTask | BaseModel | None = None,
    *,
    backend: SandboxBackend,
    tracer: Tracer | None = None,
) -> RunResult:
    """Run the example pipeline with a concrete sandbox backend."""
    return build_app(backend, tracer=tracer).run(task or DEFAULT_TASK)
