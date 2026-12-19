"""Optional sandbox boundary: models, fake/backend protocols, Docker backend,
tool integration and trace recording."""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Sequence
from typing import Any

import pytest
from pydantic import BaseModel, ValidationError
from reactifact import Flow, RuntimeResources
from reactifact.redaction import RegexRedactor
from reactifact.sandbox import (
    DockerSandbox,
    DockerSandboxBackend,
    DockerSandboxPolicy,
    E2BSandboxPolicy,
    FakeSandbox,
    FakeSandboxBackend,
    Sandbox,
    SandboxBackend,
    SandboxClosed,
    SandboxError,
    SandboxPolicy,
    SandboxResult,
    SandboxTool,
    SandboxUnavailable,
    normalize_command,
    sandbox_resource,
)
from reactifact.sandbox.docker import _OutputLimitExceeded
from reactifact.tools import execute_tool
from reactifact.tracing import Tracer, TraceStore


class Prompt(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


# ---------------------------------------------------------------------------
# models / protocol


def test_sandbox_policy_and_command_normalization() -> None:
    policy = SandboxPolicy()
    assert policy.timeout == 60.0
    assert policy.network is False
    assert policy.workdir == "/workspace"
    assert policy.max_output_chars == 20_000
    assert policy.max_output_bytes == 1_000_000

    docker = DockerSandboxPolicy()
    assert isinstance(docker, SandboxPolicy)
    assert docker.image == "python:3.12-slim"
    assert docker.read_only_root is True
    assert docker.user == "1000:1000"
    assert docker.memory == "512m"
    assert docker.cpus == 1.0
    assert docker.pids_limit == 128
    assert docker.workspace_size == "256m"
    assert docker.tmp_size == "64m"
    assert docker.nofile_limit == 1024

    e2b = E2BSandboxPolicy()
    assert isinstance(e2b, SandboxPolicy)
    assert e2b.template == "base"
    with pytest.raises(ValueError, match="template"):
        E2BSandboxPolicy(template="")

    assert normalize_command("echo hi") == ("/bin/sh", "-lc", "echo hi")
    assert normalize_command(["echo", "hi"]) == ("echo", "hi")
    assert normalize_command(("echo", "hi")) == ("echo", "hi")

    for bad in ("", "   ", "a\x00b"):
        with pytest.raises(ValueError):
            normalize_command(bad)
    with pytest.raises(ValueError):
        normalize_command([])
    with pytest.raises(ValueError):
        normalize_command(["", "x"])
    with pytest.raises(ValueError):
        normalize_command(["echo", "a\x00b"])

    for kwargs in (
        {"timeout": 0},
        {"workdir": "relative"},
        {"max_output_chars": 0},
        {"max_output_bytes": 0},
    ):
        with pytest.raises(ValueError):
            SandboxPolicy(**kwargs)
    for kwargs in (
        {"image": ""},
        {"memory": ""},
        {"cpus": 0},
        {"pids_limit": 0},
        {"user": ""},
        {"workspace_size": ""},
        {"tmp_size": ""},
        {"nofile_limit": 0},
    ):
        with pytest.raises(ValueError):
            DockerSandboxPolicy(**kwargs)


def test_sandbox_result_ok_property_and_serialization() -> None:
    ok = SandboxResult(command=["true"], exit_code=0)
    assert ok.ok is True
    assert SandboxResult(exit_code=2).ok is False
    assert SandboxResult(timed_out=True).ok is False
    assert SandboxResult(exit_code=0, output_limit_exceeded=True).ok is False
    assert SandboxResult(exit_code=0).model_dump(mode="json")["exit_code"] == 0


# ---------------------------------------------------------------------------
# fake sandbox


def test_fake_sandbox_files_lifecycle_and_responders() -> None:
    async def scenario() -> None:
        backend = FakeSandboxBackend(files={"/workspace/base.txt": b"base"})
        sandbox = await backend.open()
        assert isinstance(sandbox, FakeSandbox)
        assert isinstance(sandbox, Sandbox)
        assert isinstance(backend, SandboxBackend)
        assert sandbox.backend == "fake"
        assert sandbox.id.startswith("fake-")
        assert await sandbox.read_file("/workspace/base.txt") == b"base"
        await sandbox.write_file("/workspace/a.txt", "hello")
        await sandbox.write_file("/workspace/b.bin", b"\x00\x01")
        assert await sandbox.read_file("/workspace/a.txt") == b"hello"
        assert await sandbox.read_file("/workspace/b.bin") == b"\x00\x01"
        with pytest.raises(FileNotFoundError):
            await sandbox.read_file("/workspace/missing")
        result = await sandbox.run(["echo", "hi"])
        assert result.ok is True and result.stdout == ""
        assert result.backend == "fake" and result.sandbox_id == sandbox.id
        assert result.duration_ms >= 0
        assert sandbox.commands == [["echo", "hi"]]
        await sandbox.close()
        await sandbox.close()  # idempotent
        for call in (
            sandbox.run("echo hi"),
            sandbox.read_file("/workspace/a.txt"),
            sandbox.write_file("/workspace/c", "x"),
        ):
            with pytest.raises(SandboxClosed):
                await call

    asyncio.run(scenario())


def test_fake_sandbox_response_coercion_errors_and_open_failure() -> None:
    async def scenario() -> None:
        with pytest.raises(SandboxUnavailable):
            await FakeSandboxBackend(available=False).open()

        # string response
        b1 = FakeSandboxBackend(responder=lambda sb, cmd: f"ran:{' '.join(cmd)}")
        sb1 = await b1.open()
        r1 = await sb1.run("echo hi")
        assert r1.stdout == "ran:/bin/sh -lc echo hi"
        assert r1.command == ["/bin/sh", "-lc", "echo hi"]

        # integer response -> exit code
        b2 = FakeSandboxBackend(responses=[3, SandboxResult(exit_code=0, stdout="x")])
        sb2 = await b2.open()
        r2 = await sb2.run("false")
        assert r2.exit_code == 3 and r2.ok is False
        r3 = await sb2.run("next")
        assert r3.stdout == "x"

        # awaitable responder
        async def respond(sb: FakeSandbox, cmd: list[str]) -> None:
            del sb, cmd
            return None

        b3 = FakeSandboxBackend(responder=respond)
        assert (await (await b3.open()).run("true")).ok is True

        # exception response is raised
        err = RuntimeError("boom")
        b4 = FakeSandboxBackend(responder=lambda sb, cmd: err)
        with pytest.raises(RuntimeError, match="boom"):
            await (await b4.open()).run("x")

        # bad response type
        b5 = FakeSandboxBackend(responder=lambda sb, cmd: object())
        with pytest.raises(TypeError, match="FakeSandbox responder"):
            await (await b5.open()).run("x")

        b6 = FakeSandboxBackend()
        sb6 = await b6.open()
        with pytest.raises(ValueError, match="timeout"):
            await sb6.run("x", timeout=0)

        async with await b6.open() as ctx:
            assert ctx.closed is False
        assert ctx.closed is True

    asyncio.run(scenario())


def test_sandbox_resource_helper_registers_typed_backend() -> None:
    backend = FakeSandboxBackend()
    resources = sandbox_resource(backend)
    assert resources.get(SandboxBackend) is backend  # type: ignore[type-abstract]
    assert SandboxBackend in resources.registered_types


# ---------------------------------------------------------------------------
# Flow + trace integration


def test_flow_node_sandbox_operations_are_traced_and_redacted() -> None:
    async def run_node(prompt: Prompt, sandbox: SandboxBackend) -> Answer:
        async with await sandbox.open() as box:
            await box.write_file("/workspace/input.txt", prompt.text)
            result = await box.run(["cat", "/workspace/input.txt"])
        return Answer(text=result.stdout)

    flow = Flow("sandbox-trace")
    prompt = flow.input(Prompt)
    answer = flow.node(
        run_node,
        inputs={"prompt": prompt},
        name="run_sandbox",
    )
    flow.output(answer)

    backend = FakeSandboxBackend(
        responder=lambda sb, cmd: SandboxResult(
            exit_code=0,
            stdout=f"{sb.files['/workspace/input.txt'].decode()} a@b.com",
            stderr="warning",
        )
    )
    store = TraceStore(":memory:")
    resources = RuntimeResources(redactor=RegexRedactor())
    resources.register(SandboxBackend, backend)
    result = flow.run(
        Prompt(text="hi"),
        resources=resources,
        tracer=Tracer(store=store),
    )
    art = result.latest(Answer)
    assert art is not None and art.data.text == "hi a@b.com"

    items = asyncio.run(store.query())["items"]
    trace = asyncio.run(store.get(items[0]["id"]))
    assert trace is not None
    span = trace.spans[0]
    ops = [op for op in span.operations if op.kind == "sandbox"]
    assert len(ops) == 1
    op = ops[0]
    assert op.name == "sandbox.run"
    assert op.ok is True
    assert op.step == "run_sandbox"
    attrs = op.attributes
    assert attrs["exit_code"] == 0
    assert attrs["backend"] == "fake"
    assert attrs["sandbox_id"].startswith("fake-")
    assert attrs["env_keys"] == []
    assert attrs["policy_type"] == "SandboxPolicy"
    assert attrs["timed_out"] is False
    assert "REDACTED" in attrs["stdout"]
    assert "a@b.com" not in attrs["stdout"]
    assert attrs["stderr"] == "warning"
    assert "cat /workspace/input.txt" in attrs["command"]
    store.close()


def test_flow_node_nonzero_timeout_and_backend_error_operations() -> None:
    async def run_node(prompt: Prompt, sandbox: SandboxBackend) -> Answer:
        async with await sandbox.open() as box:
            result = await box.run("exit 2", timeout=5)
        return Answer(text=str(result.exit_code))

    flow = Flow("sandbox-errors")
    prompt = flow.input(Prompt)
    answer = flow.node(run_node, inputs={"prompt": prompt}, name="run")
    flow.output(answer)

    def _run(response: Any) -> tuple[Any, Any]:
        backend = FakeSandboxBackend(responder=response)
        store = TraceStore(":memory:")
        from reactifact import Context

        resources = RuntimeResources()
        resources.register(SandboxBackend, backend)
        ctx = Context(resources=resources)
        ctx.create(Prompt(text="x"))
        from reactifact.runtime import Runtime

        rt = Runtime(ctx, groups=flow.groups, tracer=Tracer(store=store))
        try:
            asyncio.run(rt.arun())
        finally:
            items = asyncio.run(store.query())["items"]
            trace = asyncio.run(store.get(items[0]["id"])) if items else None
            store.close()
        assert trace is not None
        return rt, trace

    _rt, trace = _run(
        lambda sb, cmd: SandboxResult(exit_code=2, stderr="bad"),
    )
    op = [o for o in trace.spans[0].operations if o.kind == "sandbox"][0]
    assert op.ok is False and op.error == "exit code 2"

    _rt, trace = _run(
        lambda sb, cmd: SandboxResult(exit_code=124, timed_out=True),
    )
    op = [o for o in trace.spans[0].operations if o.kind == "sandbox"][0]
    assert op.ok is False and op.error == "timed out"

    def boom(sb: FakeSandbox, cmd: list[str]) -> Any:
        del sb, cmd
        raise SandboxError("infra down")

    with pytest.raises(SandboxError, match="infra down"):
        _run(boom)


def test_flow_sandbox_nested_operation_children_and_filters() -> None:
    # `SandboxBackend` injection also accepts an explicitly registered resource
    # from a context builder / runtime; the operation is nested under the span.
    async def run_node(prompt: Prompt, sandbox: SandboxBackend) -> Answer:
        async with await sandbox.open() as box:
            r = await box.run("echo hi")
        return Answer(text=r.stdout)

    flow = Flow("sandbox-nested")
    prompt = flow.input(Prompt)
    out = flow.node(run_node, inputs={"prompt": prompt}, name="run")
    flow.output(out)
    backend = FakeSandboxBackend(responder=lambda sb, cmd: "ok")
    resources = RuntimeResources()
    resources.register(SandboxBackend, backend)
    result = flow.run(Prompt(text="x"), resources=resources)
    assert result.latest(Answer).data.text == "ok"  # type: ignore[union-attr]


# ---------------------------------------------------------------------------
# SandboxTool


def test_sandbox_tool_contract_and_ephemeral_execution() -> None:
    with pytest.raises(ValueError, match="exactly one"):
        SandboxTool()
    sandbox = asyncio.run(FakeSandboxBackend().open())
    with pytest.raises(ValueError, match="exactly one"):
        SandboxTool(backend=FakeSandboxBackend(), sandbox=sandbox)

    backend = FakeSandboxBackend(
        responder=lambda sb, cmd: SandboxResult(exit_code=0, stdout="out", stderr="err")
    )
    tool = SandboxTool(
        backend=backend,
        name="run",
        description="Run it",
        env={"TOKEN": "secret"},
        destructive=True,
    )
    assert tool.name == "run" and tool.description == "Run it"
    assert tool.destructive is True
    assert "command" in tool.schema["properties"]
    assert tool.schema["required"] == ["command"]
    assert "cwd" in tool.schema["properties"]

    output = asyncio.run(
        execute_tool(tool, {"command": "echo hi", "cwd": "/workspace"})
    )
    assert output.ok and output.data["stdout"] == "out"
    assert output.text == "out\nerr"
    assert output.data["exit_code"] == 0
    assert backend.sessions and backend.sessions[0].closed is True
    assert backend.sessions[0].commands == [["/bin/sh", "-lc", "echo hi"]]

    # nonzero / timed out formatting and JSON fallback when text is empty
    backend.responder = None
    backend.responses = [SandboxResult(exit_code=2, stderr="bad")]
    output = asyncio.run(execute_tool(tool, {"command": "false"}))
    assert output.ok and output.data["exit_code"] == 2
    assert output.text == "bad\n[exit code 2]"

    backend.responses = [SandboxResult(exit_code=0)]
    output = asyncio.run(execute_tool(tool, {"command": "true"}))
    assert output.text == ""
    assert output.data["command"] == ["/bin/sh", "-lc", "true"]

    backend.responses = [SandboxResult(exit_code=124, timed_out=True)]
    output = asyncio.run(execute_tool(tool, {"command": "sleep"}))
    assert "[command timed out]" in output.text

    backend.responses = [
        SandboxResult(exit_code=137, output_limit_exceeded=True, stderr="too much")
    ]
    output = asyncio.run(execute_tool(tool, {"command": "yes"}))
    assert output.text == "too much\n[output limit exceeded]"

    with pytest.raises(ValidationError):
        asyncio.run(execute_tool(tool, {"command": "x", "bad": 1}))


def test_sandbox_tool_shared_sandbox_and_backend_errors() -> None:
    shared = asyncio.run(FakeSandboxBackend().open())
    tool = SandboxTool(sandbox=shared, name="shared")
    asyncio.run(execute_tool(tool, {"command": "true"}))
    assert shared.closed is False
    assert shared.commands == [["/bin/sh", "-lc", "true"]]
    asyncio.run(shared.close())

    bad = FakeSandboxBackend()
    with pytest.raises(TypeError, match="SandboxPolicy"):
        asyncio.run(bad.open("not-a-policy"))  # type: ignore[arg-type]

    unavailable = SandboxTool(backend=FakeSandboxBackend(available=False))
    with pytest.raises(SandboxUnavailable):
        asyncio.run(unavailable.execute({"command": "true"}))

    # missing required command is a validation error
    with pytest.raises(ValidationError):
        asyncio.run(SandboxTool(backend=FakeSandboxBackend()).execute({}))


# ---------------------------------------------------------------------------
# Docker backend (unit + real local subprocess helper; no Docker daemon needed)


def test_docker_backend_missing_runtime_and_container_args(monkeypatch: Any) -> None:
    monkeypatch.setattr("shutil.which", lambda exe: None)
    backend = DockerSandboxBackend(runtime="docker", executable="missing-docker")
    with pytest.raises(SandboxUnavailable, match="not found"):
        asyncio.run(backend.open())

    with pytest.raises(ValueError, match="runtime"):
        DockerSandboxBackend(runtime="")
    with pytest.raises(ValueError, match="operation_timeout"):
        DockerSandboxBackend(operation_timeout=0)

    b = DockerSandboxBackend()
    assert b.policy_type is DockerSandboxPolicy
    with pytest.raises(TypeError, match="DockerSandboxPolicy"):
        asyncio.run(b.open(SandboxPolicy()))
    with pytest.raises(TypeError, match="DockerSandboxPolicy"):
        DockerSandboxBackend(default_policy=SandboxPolicy())  # type: ignore[arg-type]
    args = b._container_args("sbx", DockerSandboxPolicy(image="img", memory="1g"))
    joined = " ".join(args)
    for needle in (
        "--detach",
        "--name sbx",
        "--network none",
        "--read-only",
        "--cap-drop ALL",
        "--security-opt no-new-privileges",
        "--user 1000:1000",
        "--workdir /workspace",
        "--init",
        "--memory 1g",
        "--memory-swap 1g",
        "--pids-limit 128",
        "--cpus 1",
        "--ulimit nofile=1024:1024",
        "--tmpfs /workspace:rw,exec,nosuid,size=256m,mode=1777",
        "--tmpfs /tmp:rw,exec,nosuid,size=64m,mode=1777",
        "img sleep infinity",
    ):
        assert needle in joined
    assert "1 " not in joined or "--cpus 1 " in joined

    looser = b._container_args(
        "s",
        DockerSandboxPolicy(
            network=True,
            read_only_root=False,
            memory=None,
            cpus=None,
            pids_limit=None,
        ),
    )
    assert "--network" not in looser
    assert "--read-only" not in looser
    assert "--memory" not in looser
    assert "--cpus" not in looser
    assert "--pids-limit" not in looser
    assert "--memory-swap" not in looser

    custom = b._container_args(
        "custom",
        DockerSandboxPolicy(
            workspace_size="64m",
            tmp_size="16m",
            nofile_limit=None,
        ),
    )
    joined_custom = " ".join(custom)
    assert "--tmpfs /workspace:rw,exec,nosuid,size=64m,mode=1777" in joined_custom
    assert "--tmpfs /tmp:rw,exec,nosuid,size=16m,mode=1777" in joined_custom
    assert "--ulimit" not in joined_custom


def test_docker_backend_open_run_files_close(monkeypatch: Any) -> None:
    monkeypatch.setattr("shutil.which", lambda exe: exe)
    backend = DockerSandboxBackend(
        default_policy=DockerSandboxPolicy(image="python:3.12-slim", max_output_chars=4)
    )
    calls: list[list[str]] = []

    async def fake_cli(
        args: Sequence[str],
        *,
        input: bytes | None = None,
        timeout: float | None = None,
        max_output_bytes: int | None = None,
    ) -> tuple[int, bytes, bytes]:
        calls.append(list(args))
        if args[0] == "run":
            return 0, b"container123\n", b""
        if "echo" in args:
            return 0, b"hello world", b"warning"
        if args[0] == "rm":
            return 0, b"", b""
        return 0, b"file-bytes", b""

    monkeypatch.setattr(backend, "_run_cli", fake_cli)
    sandbox = asyncio.run(backend.open())
    assert isinstance(sandbox, DockerSandbox)
    assert sandbox.id.startswith("reactifact-sbx-")
    assert sandbox.container_id == "container123"
    assert sandbox.backend == "docker"
    assert calls and calls[0][0] == "run"

    result = asyncio.run(
        sandbox.run(
            ["echo", "hi"],
            cwd="/workspace/sub",
            timeout=12,
            env={"B": "2", "A": "1"},
            stdin="input",
        )
    )
    assert result.exit_code == 0
    assert result.stdout.startswith("hell") and result.truncated is True
    assert result.stderr.startswith("warn") and result.truncated is True
    assert result.backend == "docker" and result.sandbox_id == sandbox.id
    exec_args = calls[1]
    assert exec_args[:2] == ["exec", "-i"]
    assert "--workdir" in exec_args and "/workspace/sub" in exec_args
    assert "--env" in exec_args and "A=1" in exec_args and "B=2" in exec_args
    assert exec_args[-3:] == ["echo", "hi"] or exec_args[-2:] == ["echo", "hi"]

    # read/write success
    assert asyncio.run(sandbox.read_file("/workspace/a")) == b"file-bytes"
    asyncio.run(sandbox.write_file("/workspace/a", "write-me"))
    assert any('cat > "$1"' in part for part in calls[-1])
    assert calls[-1][0] == "exec" and calls[-1][1] == "-i"

    # close + closed methods
    asyncio.run(sandbox.close())
    asyncio.run(sandbox.close())
    with pytest.raises(SandboxClosed):
        asyncio.run(sandbox.run("true"))
    with pytest.raises(SandboxClosed):
        asyncio.run(sandbox.read_file("/x"))
    with pytest.raises(SandboxClosed):
        asyncio.run(sandbox.write_file("/x", "y"))

    # context manager
    sandbox2 = asyncio.run(backend.open())

    async def use() -> None:
        async with sandbox2:
            pass

    asyncio.run(use())
    assert sandbox2.closed is True


def test_docker_backend_failure_paths_and_run_timeout(monkeypatch: Any) -> None:
    monkeypatch.setattr("shutil.which", lambda exe: exe)

    # open failure cleans up and surfaces stderr
    b = DockerSandboxBackend()
    calls: list[list[str]] = []

    async def fail_run(
        args: Sequence[str],
        *,
        input: bytes | None = None,
        timeout: float | None = None,
        max_output_bytes: int | None = None,
    ) -> tuple[int, bytes, bytes]:
        calls.append(list(args))
        if args[0] == "run":
            return 1, b"", b"daemon unavailable"
        return 0, b"", b""

    monkeypatch.setattr(b, "_run_cli", fail_run)
    with pytest.raises(SandboxUnavailable, match="daemon unavailable"):
        asyncio.run(b.open())
    assert calls[-1][:3] == ["rm", "-f", calls[1][2]]

    # open timeout
    async def timeout_run(
        args: Sequence[str],
        *,
        input: bytes | None = None,
        timeout: float | None = None,
        max_output_bytes: int | None = None,
    ) -> tuple[int, bytes, bytes]:
        if args[0] in {"run", "exec"}:
            raise TimeoutError
        return 0, b"", b""

    monkeypatch.setattr(b, "_run_cli", timeout_run)
    with pytest.raises(SandboxUnavailable, match="within"):
        asyncio.run(b.open())

    # open re-raises SandboxError from CLI
    async def sandbox_error(
        args: Sequence[str],
        *,
        input: bytes | None = None,
        timeout: float | None = None,
        max_output_bytes: int | None = None,
    ) -> tuple[int, bytes, bytes]:
        raise SandboxError("weird")

    monkeypatch.setattr(b, "_run_cli", sandbox_error)
    with pytest.raises(SandboxError, match="weird"):
        asyncio.run(b.open())

    # run timeout closes sandbox and returns structured result
    sandbox = DockerSandbox(
        b, name="while-running", policy=DockerSandboxPolicy(), container_id="cid"
    )
    monkeypatch.setattr(b, "_run_cli", timeout_run)
    result = asyncio.run(sandbox.run("sleep 99", timeout=1))
    assert result.timed_out is True and result.exit_code == 124
    assert "timed out" in result.stderr
    assert sandbox.closed is True

    # backend error during run records and propagates
    sandbox2 = DockerSandbox(
        b, name="err-run", policy=DockerSandboxPolicy(), container_id="cid2"
    )
    monkeypatch.setattr(b, "_run_cli", sandbox_error)
    with pytest.raises(SandboxError, match="weird"):
        asyncio.run(sandbox2.run("true"))

    # read/write error branches
    async def rc_fail(
        args: Sequence[str],
        *,
        input: bytes | None = None,
        timeout: float | None = None,
        max_output_bytes: int | None = None,
    ) -> tuple[int, bytes, bytes]:
        return 2, b"", b"missing"

    sandbox3 = DockerSandbox(
        b, name="files", policy=DockerSandboxPolicy(), container_id="cid3"
    )
    monkeypatch.setattr(b, "_run_cli", rc_fail)
    with pytest.raises(SandboxError, match="could not read"):
        asyncio.run(sandbox3.read_file("/missing"))
    with pytest.raises(SandboxError, match="could not write"):
        asyncio.run(sandbox3.write_file("/missing", "x"))

    # validation branches
    with pytest.raises(ValueError, match="environment key"):
        asyncio.run(sandbox3.run("true", env={"BAD-KEY": "x"}))
    with pytest.raises(ValueError, match="NUL"):
        asyncio.run(sandbox3.run("true", env={"OK": "a\x00b"}))
    with pytest.raises(ValueError, match="cwd"):
        asyncio.run(sandbox3.run("true", cwd="/a\x00b"))
    with pytest.raises(ValueError, match="timeout"):
        asyncio.run(sandbox3.run("true", timeout=0))


def test_docker_output_limit_paths(monkeypatch: Any) -> None:
    monkeypatch.setattr("shutil.which", lambda exe: exe)
    b = DockerSandboxBackend()
    policy = DockerSandboxPolicy(max_output_chars=4, max_output_bytes=10)

    async def too_much(
        args: Sequence[str],
        *,
        input: bytes | None = None,
        timeout: float | None = None,
        max_output_bytes: int | None = None,
    ) -> tuple[int, bytes, bytes]:
        del args, input, timeout, max_output_bytes
        raise _OutputLimitExceeded(b"out-bytes", b"err-bytes")

    monkeypatch.setattr(b, "_run_cli", too_much)
    sandbox = DockerSandbox(b, name="limited", policy=policy, container_id="cid")
    result = asyncio.run(sandbox.run("spew"))
    assert result.ok is False
    assert result.exit_code == 137
    assert result.output_limit_exceeded is True
    assert result.truncated is True
    assert result.stdout.startswith("out-")
    assert "command output exceeded 10 bytes" in result.stderr
    assert sandbox.closed is True

    sandbox2 = DockerSandbox(b, name="limited-read", policy=policy, container_id="cid2")
    with pytest.raises(SandboxError, match="exceeds 10 bytes"):
        asyncio.run(sandbox2.read_file("/big"))
    sandbox3 = DockerSandbox(
        b, name="limited-write", policy=policy, container_id="cid3"
    )
    with pytest.raises(SandboxError, match="exceeds 10 bytes"):
        asyncio.run(sandbox3.write_file("/big", "x"))

    with pytest.raises(SandboxUnavailable, match="too much output"):
        asyncio.run(b.open(policy))


def test_docker_run_cli_real_subprocess_and_timeout(tmp_path: Any) -> None:
    backend = DockerSandboxBackend(executable=sys.executable)
    code, stdout, stderr = asyncio.run(
        backend._run_cli(
            ["-c", "import sys; print(sys.stdin.read().upper())"], input=b"hi"
        )
    )
    assert code == 0 and stdout == b"HI\n" and stderr == b""
    code, stdout, stderr = asyncio.run(
        backend._run_cli(["-c", "import sys; sys.exit(3)"])
    )
    assert code == 3 and stdout == b"" and stderr == b""
    with pytest.raises(TimeoutError):
        asyncio.run(
            backend._run_cli(["-c", "import time; time.sleep(2)"], timeout=0.05)
        )

    code, stdout, stderr = asyncio.run(
        backend._run_cli(
            ["-c", "import sys; print(sys.stdin.read().upper())"],
            input=b"bounded",
            max_output_bytes=100,
        )
    )
    assert code == 0 and stdout == b"BOUNDED\n" and stderr == b""
    with pytest.raises(_OutputLimitExceeded) as info:
        asyncio.run(
            backend._run_cli(
                ["-c", "import sys; sys.stdout.write('x' * 1000)"],
                max_output_bytes=16,
            )
        )
    assert info.value.stdout == b"x" * 16
    with pytest.raises(TimeoutError):
        asyncio.run(
            backend._run_cli(
                ["-c", "import time; time.sleep(2)"],
                timeout=0.05,
                max_output_bytes=16,
            )
        )

    missing = DockerSandboxBackend(executable="/no/such/docker-binary")
    with pytest.raises(SandboxUnavailable, match="not found"):
        asyncio.run(missing._run_cli(["version"]))

    # bad permission path surfaces OSError
    script = tmp_path / "not-executable"
    script.write_text("#!/bin/sh\n")
    noexec = DockerSandboxBackend(executable=str(script))
    with pytest.raises(SandboxUnavailable, match="could not start"):
        asyncio.run(noexec._run_cli(["version"]))
