# Песочница (optional sandbox)

Обычные tools и Flow-узлы выполняются **в процессе** и считаются доверенным
кодом приложения; MCP-инструменты тоже не изолированы. Для кода, написанного
моделью, или недоверенного кода используйте опциональную границу
`reactifact.sandbox`.

Слой backend-agnostic и работает **fail-closed**: reactifact отвечает за
контракт, политику, жизненный цикл, trace и интеграцию с tool loop, а изоляцию
делегирует backend-у (Docker/Podman, microVM-сервис или fake в тестах).
Fallback в локальный Python/subprocess не предусмотрен.

```bash
pip install "reactifact[sandbox]"
python -m examples.sandbox.main
```

Политика разделена на backend-neutral базу и подклассы под backend:

- `SandboxPolicy` — общие ограничения: `timeout`, `network`, `workdir`,
  `max_output_chars`, `max_output_bytes` (по умолчанию 60с, без сети,
  `/workspace`, 20 000 символов, 1 000 000 байт на потоки команд и чтение
  файлов);
- `DockerSandboxPolicy(SandboxPolicy)` — контейнерные ограничения: `image`,
  `user` (`1000:1000`), `memory` (`512m`), `cpus` (`1.0`), `pids_limit` (128),
  `read_only_root` (`True`), размеры tmpfs `workspace_size` (`256m`) /
  `tmp_size` (`64m`) и `nofile_limit` (1024);
- `E2BSandboxPolicy(SandboxPolicy)` — имя remote-template (`template`) для
  будущего E2B-адаптера; сам E2B SDK/адаптер в пакет не входит.

Каждый backend объявляет `policy_type` и принимает политику этого типа (или
подкласс); политика другого семейства даёт `TypeError`, чтобы ограничения не
игнорировались молча. `default_policy` имеет тип собственной policy backend-а.
`FakeSandboxBackend` принимает базовую `SandboxPolicy` (и подклассы). В trace
пишется фактический `policy_type`.

`DockerSandboxBackend` использует CLI `docker`/`podman` (Python SDK не нужен) и
с `DockerSandboxPolicy` по умолчанию включает `--network none`, read-only
rootfs, non-root пользователя, `--init`, сброс capabilities и
`no-new-privileges`, `--memory-swap` на уровне лимита памяти, лимиты CPU/PIDs,
`--ulimit nofile`, tmpfs `/workspace` и `/tmp` размеров `workspace_size` /
`tmp_size`, timeout и ограничение вывода. Поток, превысивший
`max_output_bytes`, убивается с закрытием сессии и результатом
`output_limit_exceeded=True`, `exit_code=137`, `truncated=True`; чтение/запись
файла сверх лимита даёт `SandboxError`, а оставшийся вывод обрезается до
`max_output_chars`. Для более сильной изоляции реализуйте протоколы
`SandboxBackend` / `Sandbox` из `reactifact.sandbox` поверх microVM или
удалённого сервиса со своим подклассом `SandboxPolicy`.

```python
from reactifact.sandbox import (
    DockerSandboxBackend,
    DockerSandboxPolicy,
    SandboxBackend,
)
from reactifact import RuntimeResources

backend = DockerSandboxBackend(
    default_policy=DockerSandboxPolicy(image="python:3.12-slim", network=False)
)
resources = RuntimeResources()
resources.register(SandboxBackend, backend)
```

В Flow-узле `SandboxBackend` — обычный injected resource:

```python
async def run_code(task: CodeTask, sandbox: SandboxBackend) -> CodeResult:
    async with await sandbox.open() as box:
        await box.write_file("/workspace/task.py", task.code)
        result = await box.run(["python", "/workspace/task.py"], timeout=30.0)
    return CodeResult(
        exit_code=result.exit_code, stdout=result.stdout, stderr=result.stderr
    )
```

Для LLM tool loop есть `SandboxTool(backend=..., name="run_in_sandbox")`.
Ненулевой exit code возвращается как данные; инфраструктурные ошибки —
`SandboxUnavailable` / `SandboxError`. Каждый вызов трассируется как
`OperationRun(kind="sandbox")` с командой, exit code, backend/sandbox id и
очищенными/обрезанными stdout/stderr.

`FakeSandboxBackend` даёт детерминированные ответы и файлы для `ScenarioLab` и
тестов, не выполняя команды ОС. Опциональный live-тест изоляции, timeout,
output limit и очистки контейнера запускается с
`TEST_SANDBOX_RUNTIME=docker|podman` (`tests/test_sandbox_live.py`).

Запускаемый пример:
[`examples/sandbox`](https://github.com/bzdvdn/reactifact/tree/master/examples/sandbox).
