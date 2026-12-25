# MCP

reactifact говорит на [MCP](https://modelcontextprotocol.io) в обе стороны:
вызывает инструменты внешнего MCP-сервера как обычные `Tool`, или отдаёт
собственные `Tool` (и работающий `Context`) как MCP-сервер — для Claude
Desktop, Claude Code или другого агента. Оба направления требуют extra `mcp`:

```bash
pip install "reactifact[mcp]"
```

Ядро reactifact нигде не импортирует `mcp` — обычный `pip install reactifact`
никогда не тянет SDK; `reactifact.mcp` кидает читаемый `ImportError` с
подсказкой по установке, если вызвать его без extra.

## Клиент: вызов удалённых MCP-инструментов

`mcp_stdio_tools`/`mcp_http_tools` подключаются к MCP-серверу и отдают его
инструменты как `list[Tool]` — тот же контракт `Tool`, что уже принимают
`create_tool_agent` / `ToolLoop`, поэтому удалённый MCP-инструмент и локальная функция с
`@tool` взаимозаменяемы:

```python
# not-run: illustrative
from reactifact import Flow
from reactifact.mcp import mcp_stdio_tools
from reactifact.recipes import create_tool_agent
from reactifact.tools.use import ToolAnswer

async with mcp_stdio_tools(
    "npx", ["-y", "@modelcontextprotocol/server-filesystem", "/tmp"]
) as tools:
    flow = Flow("fs")
    question = flow.input(Question)
    answer = create_tool_agent(
        flow,
        name="fs",
        source=question,
        output=ToolAnswer,
        system="Отвечай на вопросы о файлах в /tmp.",
        tools=tools,
    )
    flow.output(answer)
```

`mcp_http_tools(url, headers=...)` подключается так же, но по streamable
HTTP — передайте `headers` для сервера, требующего статический credential
(например, `{"Authorization": "Bearer ..."}`). Оба — тонкие обёртки над
`mcp.ClientSession`; используйте `mcp_tools(session)` напрямую, если сами
управляете сессией (свой транспорт, …).

### Долгоживущий клиент: refresh, ресурсы, промпты

Для долгоживущего сервера или когда кроме инструментов нужны ресурсы/промпты
используйте `mcp_stdio_client` / `mcp_http_client` (те же аргументы). Они
отдают `MCPClient` вокруг инициализированной сессии:

```python
# not-run: illustrative
from reactifact.mcp import mcp_stdio_client

async with mcp_stdio_client(
    "npx",
    ["-y", "@modelcontextprotocol/server-filesystem", "/tmp"],
    prefix="fs.",
) as client:
    tools = await client.tools()            # кэш; первый вызов делает list_tools
    assert tools[0].name.startswith("fs.")
    out = await tools[0].execute({...})     # вызывает удалённое имя без префикса

    tools = await client.refresh_tools()    # перечитать после изменения набора
    direct = await client.call_tool("read_file", {"path": "/tmp/a"})  # имя на сервере

    resources = await client.list_resources()
    templates = await client.list_resource_templates()
    body = await client.read_resource("context://artifact/<id>")
    prompts = await client.list_prompts()
    prompt = await client.get_prompt("summarize", {"topic": "release"})

    # после переподключения транспорта:
    tools = await client.attach(new_session)  # сбрасывает кэш и перечитывает
```

`prefix=` задаёт namespace для локальных имён `Tool` (`fs.read_file`), а вызов
всё равно уходит под удалённым именем — это избегает коллизий, когда несколько
MCP-серверов собраны в одном `tools=`. `attach(session, refresh=False)` меняет
сессию без list_tools; следующий `tools()` подгрузит лениво. Методы ресурсов и
промптов возвращают объекты результата MCP SDK напрямую. У `MCPTool` есть
`call_name`, если нужно серверное имя именованного инструмента.

### OAuth (client_credentials)

Для сервера, требующего OAuth вместо статического заголовка,
`oauth_client_credentials` строит значение `auth=` для `mcp_http_tools` по
grant'у `client_credentials` — machine-to-machine, без браузера и согласия
человека:

```python
from reactifact.mcp import mcp_http_tools, oauth_client_credentials

auth = oauth_client_credentials(
    "https://mcp.example.com",
    client_id="...",
    client_secret="...",
    issuer="https://auth.example.com",  # сервер авторизации, выдавший их
)
async with mcp_http_tools("https://mcp.example.com", auth=auth) as tools:
    ...
```

`issuer` привязывает обмен токена к метаданным именно этого сервера
авторизации — скомпрометированный или неправильно настроенный MCP-сервер не
сможет перенаправить обмен credential'ов куда-то ещё. Токены кэшируются в
памяти на время жизни объекта `auth` (`InMemoryTokenStorage`); передайте
свой `storage=`, чтобы они переживали перезапуск.

Это покрывает только `client_credentials` — сценарий, где credential
держит сам агент. Authorization-code flow (человек даёт согласие через
редирект в браузере) требует `redirect_handler`/`callback_handler`,
привязанных к конкретному хосту приложения — это host-специфичная
инфраструктура вне области этой библиотеки; используйте
`mcp.client.auth.OAuthClientProvider` напрямую для этого случая.

## Сервер: отдать reactifact как MCP

`create_mcp_server` строит `mcp.server.mcpserver.MCPServer` из списка `Tool` —
как рукописных подклассов `Tool`, так и функций с `@tool`, потому что у обоих
уже есть JSON-схема (`Tool.schema`), которая становится реальными именами и
типами аргументов MCP-инструмента, а не одним непрозрачным `**kwargs`:

```python
from reactifact.mcp import create_mcp_server
from reactifact.tools import tool

@tool
async def search_catalog(query: str, limit: int = 10) -> str:
    """Ищет по каталогу товаров."""
    ...

server = create_mcp_server([search_catalog], name="my-app")
await server.run_stdio_async()
```

Типизированный `Application` — тоже инструмент: схема аргументов MCP
берётся из `seed_type` Flow, результат — последний `answer_type`:

```python
# flow — Flow с типизированными входом/выходом
app = flow.compile()
server = create_mcp_server(
    [app.as_tool(name="ask_knowledge", description="Ask the KB flow")],
    name="my-app",
)
```

`destructive=True` у `Tool` становится аннотацией `destructiveHint` у
MCP-инструмента — тот же сигнал, что читает собственный UI подтверждения в
Claude Desktop.

### Публикация Context

Передайте `context=`, чтобы дополнительно опубликовать два read-only
ресурса по MCP — внешний клиент сможет заглянуть в состояние работающего
reactifact-приложения, включая provenance, так же, как ваш собственный код
через `context.list_artifacts()`/`context.get()`:

```python
server = create_mcp_server(tools, context=ctx, name="my-app")
```

- `context://artifacts/{artifact_type}` — все артефакты одного типа, сначала
  новые (например, `context://artifacts/Answer`).
- `context://artifact/{artifact_id}` — данные и версия одного артефакта.

### Монтирование по HTTP

`server.streamable_http_app()` возвращает Starlette-приложение — монтируйте
его на то же FastAPI-приложение, что и `create_trace_router`/
`create_chat_router`:

```python
app.mount("/mcp", server.streamable_http_app())
```

### Трассировка серверных вызовов

`create_mcp_server(..., tracing=MCPTraceConfig(...))` записывает каждый
`tools/call` как самостоятельный `RunTrace` — `Runtime` и `Context` не нужны.
Один вызов становится одним `AgentSpan` (`agent="mcp"`, `stage="mcp"`) с
`ToolRun` и типизированным артефактом `McpToolCall` в `writes` (`tool`,
`arguments`, `result_preview`, `is_error`, `error`, `duration_ms`). Поэтому
stateless HTTP MCP-сервер использует тот же trace store, фильтры, теги и
дашборд, что и ходы чата, со своим scope (например
`mcp:<environment>:<app_type>`).

```python
from reactifact.mcp import (
    MCPTraceConfig,
    MCPTraceContext,
    create_mcp_server,
    mcp_columns,
)

tracing = MCPTraceConfig(
    tracer=lambda: app.state.mcp_tracer,  # Tracer/CompositeTracer или провайдер; None = выкл.
    context=lambda: MCPTraceContext(
        scope=f"mcp:{environment}:{app_type}",
        session_id=f"mcp:{uid or 'local'}",
        metadata={"app_type": app_type, "environment": environment},
    ),
    record_arguments=True,
    record_output=True,
    redactor=...,
    classify_error=classify_json_error,
)
server = create_mcp_server(tools, name="my-app", tracing=tracing)
```

- `context` вычисляется на каждом вызове, поэтому principal/session из запроса
  (в том числе прочитанные из `ContextVar`) попадают в нужный trace. Колбэк
  может принимать аргумент `MCPRequestInfo` (`tool`, `request_id`, `transport`,
  `protocol_version`, `client_name`, `client_version`, `session_id`) или не
  принимать аргументов. Фреймворк добавляет `channel="mcp"` и непустые поля
  запроса в `RunTrace.metadata`: `mcp_tool`, `mcp_request_id`, `mcp_transport`,
  `mcp_protocol_version`, `mcp_client_name`, `mcp_client_version`,
  `mcp_session_id`.
- `record_arguments` по умолчанию выключен, `record_output` — включён.
  Записанные аргументы маскируют чувствительные ключи по умолчанию (`token`,
  `secret`, `password`, `authorization`, `cookie`, `api_key`, `apikey`;
  `sensitive_keys=()` отключает маскирование), а аргументы и вывод проходят
  через `redactor` и ограничение
  `max_data_chars`/`Tracer.limits.max_data_chars`.
- `classify_error` получает `ToolOutput` и может вернуть строку ошибки для
  прикладного error-payload'а (например JSON `{"error": ...}`). Он помечает
  trace как `is_error`/`error`, не меняя MCP-ответ; `ToolOutput.error` и
  выброшенные исключения записываются всегда.
- `mcp_columns()` возвращает стандартный `TraceColumn` для типизированного
  артефакта `McpToolCall` (`tool`, `arguments`, `result_preview`, `is_error`,
  `error`, `duration_ms`). Приложение может использовать общую модель или
  добавить свои `TraceColumn`-фильтры по тому же write-payload'у
  `McpToolCall`. Для отдельного MCP-дашборда используйте его вместе с
  `dashboard_id=`, как описано в [Observability](observability.md).
- Мост инструментирует сам вызов инструмента, поэтому трассировка одинаково
  работает для stdio, streamable HTTP и in-memory MCP-транспортов. Экспорт идёт
  через существующий `Tracer`: `TraceLimits`, sampling/очередь
  `background=True`, `flush()`/`aclose()` ведут себя так же, как для ходов
  runtime.

Трассировка наблюдательная: сбой tracer-провайдера/приёмника логируется и
никогда не ломает вызов инструмента, а `Context` не мутируется. Полный пример
FastAPI-приложения с чатом и MCP в одном процессе и раздельными trace-дашбордами
— [`examples/chat_mcp`](https://github.com/bzdvdn/reactifact/tree/master/examples/chat_mcp).

## Модель безопасности: встроенной авторизации нет

Авторизация в reactifact включается опционально на `RuntimeResources`
(`Principal`, `PermissionPolicy`, `Access`; см. [Trust & safety](safety.md)).
Сам MCP-мост не добавляет авторизацию по ресурсам или инструментам.
Конкретно для `create_mcp_server`:

- Оба ресурса `context=` (`context://artifacts/...`, `context://artifact/...`)
  — **read-only**, но без разграничения: MCP-клиент может заглянуть в любой
  артефакт переданного `Context`, без редакции по типу или полю.
- **Инструменты никак не изолируются публикацией через MCP.** Любой `Tool`,
  переданный в `create_mcp_server`, так же вызываем — и так же способен
  мутировать состояние — как внутри вашего собственного цикла
  `create_tool_agent` / `ToolLoop`. Если инструмент может писать в базу или дёргать
  платный API, MCP-клиент, способный его вызвать, может сделать то же самое
  — ровно как локальный tool-calling агент; MCP это транспорт, не граница
  прав.

Контроль доступа — на стороне хост-приложения: публикуйте только тот
`Context`, который готовы отдать целиком в read-only, и только те `Tool`,
которые готовы разрешить вызывать любому подключённому MCP-клиенту. Для
деструктивных инструментов используйте тот же гейт, что и для локального
`create_tool_agent(..., hitl=True)` (§60), если перед мутирующим вызовом нужно
подтверждение человека.

## Ошибки: `ToolOutput.error` → MCP `is_error`

`Tool`, вернувший `ToolOutput(error=...)` (или выбросивший исключение),
доходит до MCP-клиента как `is_error=True` с сохранённым сообщением —
reactifact внутри кидает собственный `ToolError` из SDK: единственный тип
исключения, который SDK не маскирует до общего "Error executing tool …" для
вызывающей стороны.
