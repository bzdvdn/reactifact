> **Historical guide.** This page documents an older reactifact version and is kept for upgrade reference. For current code use the typed `Flow` API — see [Quickstart](quickstart.md) and [Concepts](concepts.md).

# Переход на reactifact 0.32.0

0.32 — релиз корректности и эргономики авторского слоя. Публичные символы не
удаляются, но **меняется контракт memory-callback'ов**, а обязательные
сервисные параметры теперь падают явно, а не проваливаются в артефакт.

## Memory-callback'и получают `RuntimeResources`

`WindowSummarizer`, `RollingDigestSummarizer`, `llm_summarizer`,
`llm_digest_summarizer` и `ChatMemory.summarize` больше не передают `Context`
в callback. Используйте `resources.llm` или другое зарегистрированное значение:

```python
# было
async def summarize(context: Context, previous: str, stale: list[Artifact[Any]]):
    return await llm_reply(context.resources.llm, ...)

# стало
async def summarize(resources: RuntimeResources, previous: str, stale: list[Artifact[Any]]):
    return await llm_reply(resources.llm, ...)
```

`WindowSummarizer` вызывает `(resources, history)`; digest-рецепт —
`(resources, previous_text, stale_artifacts)`. `RuntimeResources` сам
инжектится в шаг, поэтому кастомному суммаризатору `Context` больше не нужен.

## Типизированный keyed DI: `ResourceKey` + `FromKey`

Уникальные зависимости по-прежнему инжектятся по типу. Для значений, которые
не уникальны по типу — два store, `list`, `Callable`, скаляр — используйте
`ResourceKey` и явный маркер:

```python
from typing import Annotated
from reactifact import FromKey, ResourceKey

PRIMARY = ResourceKey[Store]("primary")
PROVIDERS = ResourceKey[list[DocumentProvider]]("providers")

Primary = Annotated[Store, FromKey(PRIMARY)]
Providers = Annotated[list[DocumentProvider], FromKey(PROVIDERS)]

async def run(self, primary: Primary, providers: Providers) -> ...:
    ...
```

`FromKey`-параметры — ресурсы, не артефакты: они не попадают в `reads`,
контракты и JSON schema тулов. Обязательный ключ даёт `LookupError`;
`T | None` возвращает `None`. `RuntimeResources` инжектится напрямую, если
шагу нужно несколько ключей в одном теле:

```python
async def run(self, resources: RuntimeResources) -> ...:
    primary = resources.require(PRIMARY)
```

## Обязательные сервисы падают явно

Обычная аннотация сервиса обязательна. Если `llm: LLMProvider` (или клиент,
протокол, dataclass-коллаборатор) не зарегистрирован, шаг выбрасывает
`MissingResourceError` до artifact-резолвинга. Trigger-артефакт в него больше
не попадёт.

`LLMProvider | None` используйте только при наличии реальной offline/fallback
ветки; тогда отсутствие провайдера даёт `None`.

## Staged-ходы: drain и post-turn

После завершённого staged-хода pending-события, которые никто не может
consume-ить, удаляются, а затем сохраняется at-rest очередь.
`RunConfig(drain_unmatched_events=False)` сохраняет их для отладки.
`RunConfig(post_turn=...)` вызывается один раз после schedule и до финального
save; используйте его вместо очистки в `reply`:

```python
RunConfig(
    drain_unmatched_events=True,
    post_turn=lambda ctx: ...,
)
```

## Id и cleanup у `TurnContextStep`

```python
turn = TurnContextStep(
    Question,
    id_prefix="ctx",                  # или id_of=lambda facts: ...
    scratch=True,                     # подсказка валидатору
)
cleanup = turn.cleanup(AnswerKey, scope="query_id")
pipeline.mount([turn, cleanup])
```

`id_of(facts)` выигрывает у `id_prefix`; `cleanup(...)` возвращает
`CleanupPlan`. `scratch=True` включает warning `uncleaned_scratch`, если
per-turn артефакт никто не удаляет.

## Resource-aware валидация и staged-диагностика

`Pipeline.validate(resource_types=[Settings])` и
`Application(pipeline, resource_types=[Settings])` считают зарегистрированные
pydantic-сервисы доступными входами. `Application` с инстансом
`RuntimeResources` сам подхватывает `registered_types`.

`Pipeline.validate()` также сообщает:

- `staged_dead_edge` — тип consume-ится только более ранней стадией без
  `reopen=True`;
- `uncleaned_scratch` — `scratch=True`-артефакт не удаляется.

## Provider-only `native_complete`

`native_complete` принимает `Context`, `RuntimeResources`, `LLMProvider` или
`None`; используется только провайдер:

```python
await native_complete(resources, messages=..., tools=...)
```

`run_tool_loop` остаётся многораундовой обёрткой.

## Чек-лист обновления

- [ ] Переведите кастомные `WindowSummarizer`/`RollingDigestSummarizer`/
      `ChatMemory` callbacks с `Context` на `RuntimeResources`.
- [ ] Оставляйте `llm: LLMProvider`, если провайдер гарантирован;
      `LLMProvider | None` — только для fallback-ветки.
- [ ] Для дублирующихся типов и `list`/`Callable`/скаляров добавьте
      `Annotated[T, FromKey(KEY)]`, а не wrapper-классы.
- [ ] Если staged-ходы полагались на оставшиеся pending events, включите
      `drain_unmatched_events=False` или consume-ьте их явно.
- [ ] Добавьте `resource_types=`, если валидация читает pydantic-сервисы через
      фабрику ресурсов.
- [ ] Прогоните `pytest`, `mypy`, `ruff check` и тесты контрактов/UI.
