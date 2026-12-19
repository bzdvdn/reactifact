# sandbox — isolate untrusted Python execution

A small Flow that writes a Python snippet into a fresh sandbox, runs it, and
returns a typed `CodeResult` artifact. The default backend is Docker/Podman;
there is **no fallback to executing the snippet in-process**.

```bash
python -m examples.sandbox.main
python -m examples.sandbox.main --runtime podman --image python:3.12-slim
python -m examples.sandbox.main --json
```

The pipeline is deliberately backend-neutral:

```python
async def run_code(task: CodeTask, sandbox: SandboxBackend) -> CodeResult:
    async with await sandbox.open() as box:
        await box.write_file("/workspace/task.py", task.code)
        result = await box.run(["python", "/workspace/task.py"], timeout=30.0)
    return CodeResult(...)
```

- `examples/sandbox/models.py` — typed `CodeTask` / `CodeResult`.
- `examples/sandbox/pipeline.py` — `Flow` and `run_code`; `FLOW.node` injects
  `SandboxBackend` from `RuntimeResources`.
- `examples/sandbox/main.py` — CLI using `DockerSandboxBackend` + in-memory
  trace, showing the recorded `sandbox` operation.

For tests and offline scenarios, use `FakeSandboxBackend` from
`reactifact.sandbox`; `run_task(DEFAULT_TASK, backend=FakeSandboxBackend(...))`
exercises the same Flow without Docker.
