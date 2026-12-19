"""Backend-neutral sandbox protocol.

Implementations choose the isolation substrate (Docker/Podman, microVM,
remote service, fake in tests); reactifact only relies on this small async
surface. `Sandbox` is an external resource, not a Context artifact.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from types import TracebackType
from typing import ClassVar, Protocol, runtime_checkable

from .models import SandboxPolicy, SandboxResult

Command = str | Sequence[str]


@runtime_checkable
class Sandbox(Protocol):
    """One live isolated execution environment."""

    id: str
    backend: str

    async def run(
        self,
        command: Command,
        *,
        cwd: str | None = None,
        timeout: float | None = None,
        env: Mapping[str, str] | None = None,
        stdin: bytes | str | None = None,
    ) -> SandboxResult: ...

    async def read_file(self, path: str) -> bytes: ...

    async def write_file(self, path: str, data: bytes | str) -> None: ...

    async def close(self) -> None: ...

    async def __aenter__(self) -> Sandbox: ...

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None: ...


@runtime_checkable
class SandboxBackend(Protocol):
    """Factory of isolated sandbox sessions.

    Register an instance on `RuntimeResources` under the `SandboxBackend`
    type (or a concrete subclass) and inject it into a Flow node or pass it to
    `SandboxTool`.

    Each backend declares its accepted policy class in `policy_type` and must
    reject another policy type rather than silently ignoring constraints.
    """

    name: str
    policy_type: ClassVar[type[SandboxPolicy]]

    async def open(self, policy: SandboxPolicy | None = None) -> Sandbox: ...


__all__ = ["Command", "Sandbox", "SandboxBackend"]
