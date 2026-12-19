"""Optional Docker/Podman sandbox backend (uses the external CLI, no SDK).

The backend fails closed: if the CLI/daemon is unavailable it raises
`SandboxUnavailable` and never falls back to running commands in-process.
Containers use a read-only root filesystem, non-root user, no network by
default, dropped capabilities, bounded memory/CPU/PIDs and tmpfs for `/tmp`
and the workspace.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import shutil
import time
import uuid
from asyncio.subprocess import DEVNULL, PIPE
from collections.abc import Mapping, Sequence
from types import TracebackType
from typing import Any, ClassVar

from ..logging import get_logger
from .errors import SandboxClosed, SandboxError, SandboxUnavailable
from .models import DockerSandboxPolicy, SandboxPolicy, SandboxResult, normalize_command
from .observe import record_sandbox_run
from .protocol import Command

_ENV_KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_IO_CHUNK = 8192

logger = get_logger(__name__)


class _OutputLimitExceeded(Exception):
    """Raised internally when a subprocess exceeds the output byte budget."""

    def __init__(self, stdout: bytes, stderr: bytes) -> None:
        super().__init__("sandbox process output exceeded limit")
        self.stdout = stdout
        self.stderr = stderr


async def _read_limited(
    stream: asyncio.StreamReader,
    limit: int,
    overflow: asyncio.Event,
) -> bytes:
    buf = bytearray()
    while True:
        chunk = await stream.read(_IO_CHUNK)
        if not chunk:
            return bytes(buf)
        remaining = limit - len(buf)
        if remaining <= 0:
            overflow.set()
            return bytes(buf)
        if len(chunk) > remaining:
            buf.extend(chunk[:remaining])
            overflow.set()
            return bytes(buf)
        buf.extend(chunk)


async def _write_stdin(stream: asyncio.StreamWriter | None, data: bytes) -> None:
    if stream is None:
        return
    try:
        if data:
            stream.write(data)
            await stream.drain()
    except (BrokenPipeError, ConnectionResetError):
        pass
    finally:
        with contextlib.suppress(Exception):
            stream.close()


async def _communicate_limited(
    process: asyncio.subprocess.Process,
    input_data: bytes | None,
    limit: int,
) -> tuple[bytes, bytes]:
    assert process.stdout is not None and process.stderr is not None
    overflow = asyncio.Event()
    stdout_task = asyncio.create_task(_read_limited(process.stdout, limit, overflow))
    stderr_task = asyncio.create_task(_read_limited(process.stderr, limit, overflow))
    overflow_task = asyncio.create_task(overflow.wait())
    stdin_task = (
        asyncio.create_task(_write_stdin(process.stdin, input_data))
        if input_data is not None
        else None
    )
    watchers: set[asyncio.Task[Any]] = {stdout_task, stderr_task, overflow_task}
    try:
        while not (stdout_task.done() and stderr_task.done()):
            done, watchers = await asyncio.wait(
                watchers, return_when=asyncio.FIRST_COMPLETED
            )
            if overflow_task in done:
                break
        if overflow.is_set():
            if process.returncode is None:
                process.kill()
                await process.wait()
            results = await asyncio.gather(
                stdout_task, stderr_task, return_exceptions=True
            )
            out = results[0] if isinstance(results[0], bytes) else b""
            err = results[1] if isinstance(results[1], bytes) else b""
            raise _OutputLimitExceeded(out, err)
        await process.wait()
        return await stdout_task, await stderr_task
    finally:
        tasks = [stdout_task, stderr_task, overflow_task]
        if stdin_task is not None:
            tasks.append(stdin_task)
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def _clip_output(text: str, limit: int) -> tuple[str, bool]:
    if len(text) <= limit:
        return text, False
    return (
        f"{text[:limit]}\n…[truncated {len(text) - limit} chars]",
        True,
    )


class DockerSandboxBackend:
    """Sandbox backend using `docker` or `podman` CLI.

    Example:
        backend = DockerSandboxBackend(
            default_policy=DockerSandboxPolicy(image="python:3.12-slim")
        )
        resources.register(SandboxBackend, backend)
    """

    policy_type: ClassVar[type[SandboxPolicy]] = DockerSandboxPolicy

    def __init__(
        self,
        *,
        runtime: str = "docker",
        executable: str | None = None,
        default_policy: DockerSandboxPolicy | None = None,
        operation_timeout: float = 120.0,
    ) -> None:
        if not runtime:
            raise ValueError("runtime must be non-empty")
        if operation_timeout <= 0:
            raise ValueError("operation_timeout must be positive")
        if default_policy is not None and not isinstance(
            default_policy, DockerSandboxPolicy
        ):
            raise TypeError(
                "DockerSandboxBackend requires DockerSandboxPolicy, got "
                f"{type(default_policy).__name__}"
            )
        self.name = runtime
        self.executable = executable or runtime
        self.default_policy = default_policy or DockerSandboxPolicy()
        self.operation_timeout = operation_timeout

    async def open(self, policy: SandboxPolicy | None = None) -> DockerSandbox:
        selected = policy if policy is not None else self.default_policy
        if not isinstance(selected, DockerSandboxPolicy):
            raise TypeError(
                "DockerSandboxBackend requires DockerSandboxPolicy, got "
                f"{type(selected).__name__}; pass DockerSandboxPolicy(...) or "
                "leave policy=None to use the backend default"
            )
        if shutil.which(self.executable) is None:
            raise SandboxUnavailable(
                f"sandbox runtime {self.executable!r} was not found on PATH; "
                "install Docker/Podman or provide another SandboxBackend"
            )
        name = f"reactifact-sbx-{uuid.uuid4().hex[:12]}"
        args = ["run", *self._container_args(name, selected)]
        try:
            code, stdout, stderr = await self._run_cli(
                args,
                timeout=self.operation_timeout,
                max_output_bytes=selected.max_output_bytes,
            )
        except _OutputLimitExceeded as exc:
            await self._cleanup(name)
            raise SandboxUnavailable(
                f"{self.name} produced too much output while starting sandbox "
                f"{name!r} (limit {selected.max_output_bytes} bytes)"
            ) from exc
        except SandboxError:
            raise
        except TimeoutError as exc:
            await self._cleanup(name)
            raise SandboxUnavailable(
                f"{self.name} did not start sandbox {name!r} within "
                f"{self.operation_timeout:g}s"
            ) from exc
        if code != 0:
            await self._cleanup(name)
            detail = stderr.decode("utf-8", "replace").strip()
            raise SandboxUnavailable(
                f"{self.name} could not start sandbox {name!r}: "
                f"{detail or f'exit code {code}'}"
            )
        container_id = stdout.decode("utf-8", "replace").strip() or name
        return DockerSandbox(
            self,
            name=name,
            policy=selected,
            container_id=container_id,
        )

    def _container_args(self, name: str, policy: DockerSandboxPolicy) -> list[str]:
        args = [
            "--detach",
            "--name",
            name,
            "--label",
            "reactifact.sandbox=1",
            "--init",
            "--workdir",
            policy.workdir,
            "--user",
            policy.user,
            "--env",
            "HOME=/tmp",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--tmpfs",
            f"{policy.workdir}:rw,exec,nosuid,size={policy.workspace_size},mode=1777",
            "--tmpfs",
            f"/tmp:rw,exec,nosuid,size={policy.tmp_size},mode=1777",
        ]
        if not policy.network:
            args += ["--network", "none"]
        if policy.read_only_root:
            args.append("--read-only")
        if policy.memory is not None:
            args += ["--memory", policy.memory, "--memory-swap", policy.memory]
        if policy.cpus is not None:
            args += ["--cpus", _format_number(policy.cpus)]
        if policy.pids_limit is not None:
            args += ["--pids-limit", str(policy.pids_limit)]
        if policy.nofile_limit is not None:
            limit = str(policy.nofile_limit)
            args += ["--ulimit", f"nofile={limit}:{limit}"]
        args += [policy.image, "sleep", "infinity"]
        return args

    async def _cleanup(self, name: str) -> None:
        try:
            await self._run_cli(["rm", "-f", name], timeout=30.0)
        except Exception as exc:
            logger.warning(
                "sandbox cleanup failed for %r: %r",
                name,
                exc,
            )

    async def _run_cli(
        self,
        args: Sequence[str],
        *,
        input: bytes | None = None,
        timeout: float | None = None,
        max_output_bytes: int | None = None,
    ) -> tuple[int, bytes, bytes]:
        try:
            process = await asyncio.create_subprocess_exec(
                self.executable,
                *args,
                stdin=PIPE if input is not None else DEVNULL,
                stdout=PIPE,
                stderr=PIPE,
            )
        except FileNotFoundError as exc:
            raise SandboxUnavailable(
                f"sandbox runtime {self.executable!r} was not found"
            ) from exc
        except OSError as exc:
            raise SandboxUnavailable(
                f"could not start sandbox runtime {self.executable!r}: {exc}"
            ) from exc

        async def _communicate() -> tuple[bytes, bytes]:
            if max_output_bytes is not None:
                return await _communicate_limited(process, input, max_output_bytes)
            return await process.communicate(input)

        try:
            if timeout is not None:
                stdout, stderr = await asyncio.wait_for(_communicate(), timeout=timeout)
            else:
                stdout, stderr = await _communicate()
        except TimeoutError:
            if process.returncode is None:
                process.kill()
                await process.wait()
            raise
        except asyncio.CancelledError:
            if process.returncode is None:
                process.kill()
                with contextlib.suppress(Exception):
                    await process.wait()
            raise
        return process.returncode or 0, stdout, stderr


def _format_number(value: float) -> str:
    return f"{value:g}"


class DockerSandbox:
    """One running Docker/Podman container managed by a `DockerSandbox`."""

    def __init__(
        self,
        backend: DockerSandboxBackend,
        *,
        name: str,
        policy: DockerSandboxPolicy,
        container_id: str,
    ) -> None:
        self.backend_ref = backend
        self.id = name
        self.backend = backend.name
        self.image = policy.image
        self.policy = policy
        self.container_id = container_id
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
        workdir = cwd or self.policy.workdir
        effective_timeout = self.policy.timeout if timeout is None else timeout
        if effective_timeout <= 0:
            raise ValueError("sandbox timeout must be positive")
        env_map = dict(env or {})
        for key, value in env_map.items():
            if not _ENV_KEY.match(key):
                raise ValueError(f"invalid sandbox environment key {key!r}")
            if "\x00" in value:
                raise ValueError(f"sandbox environment value for {key!r} has NUL")
        if "\x00" in workdir:
            raise ValueError("sandbox cwd cannot contain NUL")
        stdin_bytes: bytes | None
        if stdin is None:
            stdin_bytes = None
        elif isinstance(stdin, str):
            stdin_bytes = stdin.encode("utf-8")
        else:
            stdin_bytes = bytes(stdin)
        args = ["exec"]
        if stdin_bytes is not None:
            args.append("-i")
        args += ["--workdir", workdir]
        for key in sorted(env_map):
            args += ["--env", f"{key}={env_map[key]}"]
        args += [self.id, *argv]
        started = time.monotonic()
        try:
            try:
                code, stdout, stderr = await self.backend_ref._run_cli(
                    args,
                    input=stdin_bytes,
                    timeout=effective_timeout,
                    max_output_bytes=self.policy.max_output_bytes,
                )
            except TimeoutError:
                await self.close()
                elapsed_ms = round((time.monotonic() - started) * 1000.0, 1)
                result = SandboxResult(
                    command=argv,
                    exit_code=124,
                    stderr=f"command timed out after {effective_timeout:g}s",
                    duration_ms=elapsed_ms,
                    timed_out=True,
                    backend=self.backend,
                    sandbox_id=self.id,
                    image=self.image,
                )
            except _OutputLimitExceeded as exc:
                await self.close()
                elapsed_ms = round((time.monotonic() - started) * 1000.0, 1)
                out_text, out_clipped = _clip_output(
                    exc.stdout.decode("utf-8", "replace"),
                    self.policy.max_output_chars,
                )
                err_text, err_clipped = _clip_output(
                    exc.stderr.decode("utf-8", "replace"),
                    self.policy.max_output_chars,
                )
                detail = f"command output exceeded {self.policy.max_output_bytes} bytes"
                err_text = f"{err_text}\n{detail}" if err_text else detail
                result = SandboxResult(
                    command=argv,
                    exit_code=137,
                    stdout=out_text,
                    stderr=err_text,
                    duration_ms=elapsed_ms,
                    truncated=True,
                    output_limit_exceeded=True,
                    backend=self.backend,
                    sandbox_id=self.id,
                    image=self.image,
                )
            else:
                elapsed_ms = round((time.monotonic() - started) * 1000.0, 1)
                out_text = stdout.decode("utf-8", "replace")
                err_text = stderr.decode("utf-8", "replace")
                out_text, out_clipped = _clip_output(
                    out_text, self.policy.max_output_chars
                )
                err_text, err_clipped = _clip_output(
                    err_text, self.policy.max_output_chars
                )
                result = SandboxResult(
                    command=argv,
                    exit_code=code,
                    stdout=out_text,
                    stderr=err_text,
                    duration_ms=elapsed_ms,
                    truncated=out_clipped or err_clipped,
                    backend=self.backend,
                    sandbox_id=self.id,
                    image=self.image,
                )
        except BaseException as exc:
            record_sandbox_run(
                sandbox=self,
                command=argv,
                cwd=workdir,
                env=env_map,
                started=started,
                error=exc,
            )
            raise
        record_sandbox_run(
            sandbox=self,
            command=argv,
            cwd=workdir,
            env=env_map,
            started=started,
            result=result,
        )
        return result

    async def read_file(self, path: str) -> bytes:
        self._ensure_open()
        args = ["exec", self.id, "sh", "-lc", 'cat -- "$1"', "reactifact", path]
        try:
            code, stdout, stderr = await self.backend_ref._run_cli(
                args,
                timeout=self.policy.timeout,
                max_output_bytes=self.policy.max_output_bytes,
            )
        except _OutputLimitExceeded as exc:
            raise SandboxError(
                f"could not read {path!r} from sandbox {self.id!r}: "
                f"file exceeds {self.policy.max_output_bytes} bytes"
            ) from exc
        if code != 0:
            detail = stderr.decode("utf-8", "replace").strip()
            raise SandboxError(
                f"could not read {path!r} from sandbox {self.id!r}: "
                f"{detail or f'exit code {code}'}"
            )
        return stdout

    async def write_file(self, path: str, data: bytes | str) -> None:
        self._ensure_open()
        payload = data.encode("utf-8") if isinstance(data, str) else bytes(data)
        args = [
            "exec",
            "-i",
            self.id,
            "sh",
            "-lc",
            'mkdir -p -- "$(dirname -- "$1")" && cat > "$1"',
            "reactifact",
            path,
        ]
        try:
            code, _, stderr = await self.backend_ref._run_cli(
                args,
                input=payload,
                timeout=self.policy.timeout,
                max_output_bytes=self.policy.max_output_bytes,
            )
        except _OutputLimitExceeded as exc:
            raise SandboxError(
                f"could not write {path!r} in sandbox {self.id!r}: "
                f"output exceeds {self.policy.max_output_bytes} bytes"
            ) from exc
        if code != 0:
            detail = stderr.decode("utf-8", "replace").strip()
            raise SandboxError(
                f"could not write {path!r} in sandbox {self.id!r}: "
                f"{detail or f'exit code {code}'}"
            )

    async def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        try:
            await self.backend_ref._run_cli(["rm", "-f", self.id], timeout=30.0)
        except Exception as exc:
            logger.warning("sandbox cleanup failed for %r: %r", self.id, exc)

    async def __aenter__(self) -> DockerSandbox:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.close()


__all__ = ["DockerSandbox", "DockerSandboxBackend"]
