# Sandbox execution (optional)

Core tools are **trusted in-process Python callables**: a `Tool` or a Flow node
runs with the permissions of your application, and MCP tools are not isolated
either. For model-generated or untrusted code, use the optional
`reactifact.sandbox` boundary.

It is backend-neutral and **fails closed**: `reactifact` owns the
typed contract, policy, lifecycle, trace and tool integration; isolation is
delegated to a concrete backend (Docker/Podman, a microVM service, or a fake in
tests). There is **no fallback to executing code in-process**.

```bash
pip install "reactifact[sandbox]"
# The built-in DockerSandboxBackend uses the docker/podman CLI; no Python SDK is
# required. Start Docker/Podman before running the example.
python -m examples.sandbox.main
```

## Inject a sandbox into a Flow node

`SandboxBackend` is an ordinary injected resource, not a Context artifact:

```python
from pydantic import BaseModel
from reactifact import Flow, RunConfig, RuntimeResources
from reactifact.sandbox import (
    DockerSandboxBackend,
    DockerSandboxPolicy,
    SandboxBackend,
)


class CodeTask(BaseModel):
    code: str


class CodeResult(BaseModel):
    exit_code: int
    stdout: str
    stderr: str


async def run_code(task: CodeTask, sandbox: SandboxBackend) -> CodeResult:
    async with await sandbox.open() as box:
        await box.write_file("/workspace/task.py", task.code)
        result = await box.run(["python", "/workspace/task.py"], timeout=30.0)
    return CodeResult(
        exit_code=result.exit_code, stdout=result.stdout, stderr=result.stderr
    )


flow = Flow("sandbox-demo")
task = flow.input(CodeTask)
out = flow.node(run_code, inputs={"task": task}, name="run_code")
flow.output(out)

backend = DockerSandboxBackend(
    default_policy=DockerSandboxPolicy(image="python:3.12-slim", network=False)
)
resources = RuntimeResources()
resources.register(SandboxBackend, backend)
app = flow.compile(config=RunConfig(resources=resources))
result = app.run(CodeTask(code="print('hello from the sandbox')"))
```

The returned `CodeResult` is a normal typed artifact: the runtime commits it
with provenance and traces the execution as an `OperationRun` with
`kind="sandbox"` (command, exit code, duration, backend/sandbox id, clipped and
redacted stdout/stderr).

## Use it as an LLM tool

```python
from reactifact.sandbox import SandboxTool

run = SandboxTool(
    backend=backend,
    name="run_in_sandbox",
    description="Run a shell/Python command in an isolated workspace.",
)
# Pass `run` to create_tool_agent(..., tools=[run]) or a tool loop.
```

Each call opens a fresh sandbox by default. To keep files/state across calls,
pass an already-open `sandbox=` to `SandboxTool` and close it in your app
lifetime (or use `async with await backend.open() as box:` around the work).
A nonzero command exit code is returned as structured output (`exit_code`,
`stdout`, `stderr`); backend failures raise `SandboxUnavailable` /
`SandboxError`.

## Backends and policy

The policy is split into a backend-neutral base and backend-specific
subclasses:

- `SandboxPolicy` — execution limits every backend must honour: `timeout`,
  `network`, `workdir`, `max_output_chars` and `max_output_bytes` (default 60s,
  no network, `/workspace`, 20,000 chars, 1,000,000 bytes for command streams
  and file reads).
- `DockerSandboxPolicy(SandboxPolicy)` — container constraints: `image`,
  `user` (`1000:1000`), `memory` (`512m`), `cpus` (`1.0`), `pids_limit` (128),
  `read_only_root` (`True`), tmpfs sizes `workspace_size` (`256m`) /
  `tmp_size` (`64m`) and `nofile_limit` (1024).
- `E2BSandboxPolicy(SandboxPolicy)` — remote template name (`template`), ready
  for an E2B adapter; no E2B SDK or adapter is bundled with this package.

Each backend exposes `policy_type` and accepts a policy of that type (or a
subclass). Passing a policy from another family raises `TypeError` instead of
silently ignoring constraints; `default_policy` has the type of the backend's
owned policy subclass. `FakeSandboxBackend` accepts the base `SandboxPolicy`
(and subclasses). The trace records the effective `policy_type` alongside the
command and result.

`DockerSandboxBackend` runs a container with `DockerSandboxPolicy` defaults:

- `--network none` (`network=True` opts into the default network);
- read-only root filesystem (`read_only_root=False` opts out for package builds);
- non-root numeric user (`user="1000:1000"`), `--init`, dropped capabilities
  and `no-new-privileges`;
- memory limit with `--memory-swap` set to the same value, CPU/PID limits and
  `--ulimit nofile` from `nofile_limit`;
- tmpfs `/workspace` and `/tmp` (writable), sized by `workspace_size` /
  `tmp_size`, `HOME=/tmp`;
- command timeout; timed-out commands are killed and the session is closed;
- output is bounded while it is read (`max_output_bytes`); a stream exceeding
  the limit is killed and the sandbox is closed, returning
  `output_limit_exceeded=True`, `exit_code=137` and `truncated=True` (or
  `SandboxError` for file reads/writes); retained output is then clipped at
  `max_output_chars` (default 20,000).

A custom backend implements `SandboxBackend` and declares its own policy
subclass:

```python
from dataclasses import dataclass
from reactifact.sandbox import SandboxPolicy


@dataclass(frozen=True)
class MyPolicy(SandboxPolicy):
    region: str = "eu-west-1"
```

Docker/Podman is shared-kernel container isolation; for stricter isolation use
a microVM or remote backend implementing the same protocol:

```python
class MySandboxBackend:
    name = "my-isolated-backend"
    policy_type = MyPolicy

    async def open(self, policy=None):
        selected = policy or MyPolicy()
        if not isinstance(selected, MyPolicy):
            raise TypeError("MySandboxBackend requires MyPolicy")
        ...  # return an object with id/backend, run, read_file, write_file, close
```

Implement the small `SandboxBackend` / `Sandbox` protocols from
`reactifact.sandbox` and register the instance under `SandboxBackend` on
`RuntimeResources`. `FakeSandboxBackend` provides deterministic responses/files
for `ScenarioLab`, examples and tests.

## Security notes

- Local Flow nodes/tools are still trusted code; use the sandbox for untrusted
  or model-generated commands, not as a replacement for process-level trust.
- Do not pass secrets in command arguments or `env`; the backend does not store
  env values in traces, but commands/outputs are traced (clipped/redacted by
  the configured trace redactor).
- A non-zero command exit code is data, not a backend failure. Timeouts are
  returned with `timed_out=True` and exit code `124` while the session is
  closed; output-limit kills return `output_limit_exceeded=True`, exit code
  `137` and close the session. Infrastructure failures raise `SandboxError`.
- An optional live Docker/Podman test (isolation, timeout, output limit and
  container cleanup) is gated by `TEST_SANDBOX_RUNTIME=docker|podman`
  (`tests/test_sandbox_live.py`); it is skipped in the default test run.
- The fake backend never executes OS commands and is for tests/dry runs only.

Runnable example:
[`examples/sandbox`](https://github.com/bzdvdn/reactifact/tree/master/examples/sandbox).
