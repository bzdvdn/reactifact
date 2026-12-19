"""In-memory fake sandbox backend for tests, ScenarioLab and examples."""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from types import TracebackType
from typing import Any, ClassVar

from .errors import SandboxClosed, SandboxUnavailable
from .models import SandboxPolicy, SandboxResult, normalize_command
from .observe import record_sandbox_run
from .protocol import Command

FakeResponder = Callable[["FakeSandbox", list[str]], Any]


class FakeSandbox:
    """In-memory stand-in for a real sandbox.

    `files` stores bytes written with `write_file`; `commands` records every
    normalized argv. A `FakeSandboxBackend(responder=...)` can inspect the
    sandbox/files and return a `SandboxResult`, string or exception (or a
    plain value converted to stdout). It performs no OS execution.
    """

    def __init__(
        self,
        backend: FakeSandboxBackend,
        policy: SandboxPolicy,
        *,
        files: Mapping[str, bytes | str] | None = None,
    ) -> None:
        self.backend_ref = backend
        self.backend = backend.name
        self.id = f"fake-{uuid.uuid4().hex[:10]}"
        self.image = getattr(policy, "image", "")
        self.policy = policy
        self.files: dict[str, bytes] = {
            str(path): data.encode("utf-8") if isinstance(data, str) else bytes(data)
            for path, data in (files or {}).items()
        }
        self.commands: list[list[str]] = []
        self.closed = False

    def _ensure_open(self) -> None:
        if self.closed:
            raise SandboxClosed(f"sandbox {self.id!r} is closed")

    async def run(
        self,
        command: Command,
        *,
        cwd: str | None = None,
        timeout: float | None = None,
        env: Mapping[str, str] | None = None,
        stdin: bytes | str | None = None,
    ) -> SandboxResult:
        self._ensure_open()
        argv = list(normalize_command(command))
        effective_cwd = cwd or self.policy.workdir
        effective_timeout = self.policy.timeout if timeout is None else timeout
        if effective_timeout <= 0:
            raise ValueError("sandbox timeout must be positive")
        self.commands.append(argv)
        started = time.monotonic()
        try:
            raw = await self._respond(argv, cwd=effective_cwd, env=env, stdin=stdin)
            if isinstance(raw, BaseException):
                raise raw
            result = self._coerce_result(raw, argv)
        except BaseException as exc:
            record_sandbox_run(
                sandbox=self,
                command=argv,
                cwd=effective_cwd,
                env=env,
                started=started,
                error=exc,
            )
            raise
        elapsed = round((time.monotonic() - started) * 1000.0, 1)
        update: dict[str, Any] = {
            "backend": self.backend,
            "sandbox_id": self.id,
            "image": self.image,
        }
        if not result.command:
            update["command"] = argv
        if result.duration_ms <= 0:
            update["duration_ms"] = elapsed
        result = result.model_copy(update=update)
        record_sandbox_run(
            sandbox=self,
            command=argv,
            cwd=effective_cwd,
            env=env,
            started=started,
            result=result,
        )
        return result

    async def _respond(
        self,
        argv: list[str],
        *,
        cwd: str,
        env: Mapping[str, str] | None,
        stdin: bytes | str | None,
    ) -> Any:
        del cwd, env, stdin
        backend = self.backend_ref
        if backend.responder is not None:
            response = backend.responder(self, argv)
            if hasattr(response, "__await__"):
                return await response
            return response
        if backend.responses:
            return backend.responses.pop(0)
        return None

    def _coerce_result(self, raw: Any, argv: list[str]) -> SandboxResult:
        if raw is None:
            return SandboxResult(command=argv)
        if isinstance(raw, SandboxResult):
            return raw
        if isinstance(raw, str):
            return SandboxResult(command=argv, stdout=raw)
        if isinstance(raw, int) and not isinstance(raw, bool):
            return SandboxResult(command=argv, exit_code=raw)
        raise TypeError(
            "FakeSandbox responder must return SandboxResult, str, int, an "
            f"exception or None, got {type(raw).__name__}"
        )

    async def read_file(self, path: str) -> bytes:
        self._ensure_open()
        if path not in self.files:
            raise FileNotFoundError(path)
        return self.files[path]

    async def write_file(self, path: str, data: bytes | str) -> None:
        self._ensure_open()
        self.files[path] = (
            data.encode("utf-8") if isinstance(data, str) else bytes(data)
        )

    async def close(self) -> None:
        self.closed = True

    async def __aenter__(self) -> FakeSandbox:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.close()


class FakeSandboxBackend:
    """Deterministic in-memory `SandboxBackend` for tests and dry runs."""

    name = "fake"
    policy_type: ClassVar[type[SandboxPolicy]] = SandboxPolicy

    def __init__(
        self,
        *,
        available: bool = True,
        responder: FakeResponder | None = None,
        responses: Sequence[Any] | None = None,
        files: Mapping[str, bytes | str] | None = None,
        default_policy: SandboxPolicy | None = None,
    ) -> None:
        self.available = available
        self.responder = responder
        self.responses: list[Any] = list(responses or ())
        self.files = dict(files or {})
        self.default_policy = default_policy or SandboxPolicy()
        self.sessions: list[FakeSandbox] = []

    async def open(self, policy: SandboxPolicy | None = None) -> FakeSandbox:
        if not self.available:
            raise SandboxUnavailable("fake sandbox backend is unavailable")
        selected = policy if policy is not None else self.default_policy
        if not isinstance(selected, SandboxPolicy):
            raise TypeError(
                "FakeSandboxBackend requires SandboxPolicy, got "
                f"{type(selected).__name__}"
            )
        sandbox = FakeSandbox(
            self,
            selected,
            files=self.files,
        )
        self.sessions.append(sandbox)
        return sandbox


__all__ = ["FakeResponder", "FakeSandbox", "FakeSandboxBackend"]
