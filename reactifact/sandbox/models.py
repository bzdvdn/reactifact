"""Typed policy, command contract and result for sandbox execution."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, Field


@dataclass(frozen=True)
class SandboxPolicy:
    """Backend-neutral execution constraints.

    These fields should be meaningful (or explicitly rejected/mapped) for
    every sandbox backend. Backend-specific constraints live in subclasses:

    - `DockerSandboxPolicy` — image, root filesystem, container user, memory,
      CPU/PID limits;
    - `E2BSandboxPolicy` — the remote template name.
    """

    timeout: float = 60.0
    network: bool = False
    workdir: str = "/workspace"
    max_output_chars: int = 20_000
    max_output_bytes: int = 1_000_000

    def __post_init__(self) -> None:
        if self.timeout <= 0:
            raise ValueError("SandboxPolicy.timeout must be positive")
        if not self.workdir.startswith("/"):
            raise ValueError("SandboxPolicy.workdir must be an absolute path")
        if self.max_output_chars <= 0:
            raise ValueError("SandboxPolicy.max_output_chars must be positive")
        if self.max_output_bytes <= 0:
            raise ValueError("SandboxPolicy.max_output_bytes must be positive")


@dataclass(frozen=True)
class DockerSandboxPolicy(SandboxPolicy):
    """Docker/Podman constraints on top of the generic `SandboxPolicy`."""

    image: str = "python:3.12-slim"
    user: str = "1000:1000"
    memory: str | None = "512m"
    cpus: float | None = 1.0
    pids_limit: int | None = 128
    read_only_root: bool = True
    workspace_size: str = "256m"
    tmp_size: str = "64m"
    nofile_limit: int | None = 1024

    def __post_init__(self) -> None:
        super().__post_init__()
        if not self.image:
            raise ValueError("DockerSandboxPolicy.image must be non-empty")
        if not self.user:
            raise ValueError("DockerSandboxPolicy.user must be non-empty")
        if self.memory is not None and not self.memory:
            raise ValueError("DockerSandboxPolicy.memory must be non-empty or None")
        if self.cpus is not None and self.cpus <= 0:
            raise ValueError("DockerSandboxPolicy.cpus must be positive")
        if self.pids_limit is not None and self.pids_limit <= 0:
            raise ValueError("DockerSandboxPolicy.pids_limit must be positive")
        if not self.workspace_size:
            raise ValueError("DockerSandboxPolicy.workspace_size must be non-empty")
        if not self.tmp_size:
            raise ValueError("DockerSandboxPolicy.tmp_size must be non-empty")
        if self.nofile_limit is not None and self.nofile_limit <= 0:
            raise ValueError("DockerSandboxPolicy.nofile_limit must be positive")


@dataclass(frozen=True)
class E2BSandboxPolicy(SandboxPolicy):
    """E2B-compatible remote sandbox constraints.

    `template` is the E2B template name; the generic `network` flag maps to
    the remote backend's internet-access policy when supported.
    """

    template: str = "base"

    def __post_init__(self) -> None:
        super().__post_init__()
        if not self.template:
            raise ValueError("E2BSandboxPolicy.template must be non-empty")


class SandboxResult(BaseModel):
    """Result of one command executed inside a sandbox.

    A nonzero `exit_code` is a normal *data* result, not an exception. Only
    backend failures raise `SandboxError`; a command timeout is returned with
    `timed_out=True` and exit code 124.
    """

    command: list[str] = Field(default_factory=list)
    exit_code: int = 0
    stdout: str = ""
    stderr: str = ""
    duration_ms: float = 0.0
    timed_out: bool = False
    truncated: bool = False
    output_limit_exceeded: bool = False
    backend: str = ""
    sandbox_id: str = ""
    image: str = ""
    metadata: dict[str, Any] = Field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return (
            self.exit_code == 0
            and not self.timed_out
            and not self.output_limit_exceeded
        )


def normalize_command(command: str | Sequence[str]) -> tuple[str, ...]:
    """Normalize a command into an argv tuple.

    A string is executed with `/bin/sh -lc` inside the sandbox (convenient for
    agent-authored commands); a sequence is executed directly, without a
    shell. Empty commands and NUL bytes are rejected.
    """
    if isinstance(command, str):
        if not command.strip():
            raise ValueError("sandbox command must be non-empty")
        if "\x00" in command:
            raise ValueError("sandbox command cannot contain NUL")
        return ("/bin/sh", "-lc", command)
    argv = tuple(str(part) for part in command)
    if not argv:
        raise ValueError("sandbox command must contain at least one argument")
    if any("\x00" in part for part in argv):
        raise ValueError("sandbox command cannot contain NUL")
    if not argv[0]:
        raise ValueError("sandbox executable must be non-empty")
    return argv


__all__ = [
    "DockerSandboxPolicy",
    "E2BSandboxPolicy",
    "SandboxPolicy",
    "SandboxResult",
    "normalize_command",
]
