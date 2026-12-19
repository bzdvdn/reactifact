"""Best-effort trace recording for sandbox operations."""

from __future__ import annotations

import contextlib
import shlex
import time
from collections.abc import Mapping, Sequence
from typing import Any

from ..observe import OperationKind, current_run_tracer
from .models import SandboxResult
from .protocol import Sandbox


def _command_text(command: str | Sequence[str] | None) -> str:
    if command is None:
        return ""
    if isinstance(command, str):
        return command
    try:
        return shlex.join(str(part) for part in command)
    except Exception:  # noqa: BLE001 — trace formatting is best-effort
        return " ".join(str(part) for part in command)


def record_sandbox_run(
    *,
    sandbox: Sandbox,
    command: str | Sequence[str] | None,
    cwd: str | None = None,
    env: Mapping[str, str] | None = None,
    started: float | None = None,
    result: SandboxResult | None = None,
    error: BaseException | None = None,
) -> None:
    """Record one sandbox command as `OperationRun(kind=OperationKind.SANDBOX)`.

    The tracer redacts/clips attributes and output via the run's redactor and
    trace limits, so secrets and stdout never leak through this hook.
    """
    tracer = current_run_tracer()
    if tracer is None:
        return
    with contextlib.suppress(Exception):  # observability is best-effort
        if result is not None and result.duration_ms > 0:
            latency_ms = result.duration_ms
        elif started is not None:
            latency_ms = (time.monotonic() - started) * 1000.0
        else:
            latency_ms = 0.0
        policy = getattr(sandbox, "policy", None)
        attributes: dict[str, Any] = {
            "command": _command_text(command),
            "cwd": cwd or "",
            "env_keys": sorted((env or {}).keys()),
            "backend": getattr(sandbox, "backend", ""),
            "sandbox_id": getattr(sandbox, "id", ""),
            "image": getattr(sandbox, "image", ""),
            "policy_type": type(policy).__name__ if policy is not None else "",
        }
        ok = True
        error_text: str | None = None
        if error is not None:
            ok = False
            error_text = f"{type(error).__name__}: {error}"
        elif result is not None:
            ok = result.ok
            attributes.update(
                {
                    "exit_code": result.exit_code,
                    "timed_out": result.timed_out,
                    "truncated": result.truncated,
                    "output_limit_exceeded": result.output_limit_exceeded,
                    "stdout": result.stdout,
                    "stderr": result.stderr,
                }
            )
            if result.timed_out:
                error_text = "timed out"
            elif result.exit_code != 0:
                error_text = f"exit code {result.exit_code}"
        tracer.record_operation(
            kind=OperationKind.SANDBOX,
            name="sandbox.run",
            latency_ms=latency_ms,
            ok=ok,
            error=error_text,
            attributes=attributes,
        )


__all__ = ["record_sandbox_run"]
