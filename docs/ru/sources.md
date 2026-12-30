# Источники (Sources)

Полный референс `Source`/`SourceRef` — [из docstring'ов](../reference/sources.md).

**Source** — это способность получать информацию. Векторный поиск — одна из
стратегий, не единственная: файловая система, CSV, JSON-файлы, таблицы SQLite
и веб (`WebSource`) уже такие же первоклассные, а **эмбеддинги не обязательны**.
Протокол `Source` (`reactifact/sources.py`) специально маленький, чтобы этот
список рос добавлением реализаций, а не изменением абстракции. У протокола
захвата warehouse-снимков (`WarehouseSource`/`TableSnapshot`, см. ниже) есть
живые адаптеры `SQLiteWarehouseSource`/`PostgresWarehouseSource` для аудита
SQL/table-чтений; это протокол захвата, а не query-time `Source`.
Источники живут в `Context.resources.sources`.

`Source` отвечает на вопрос *как искать во время запроса*. Чтобы построить и
инкрементально обновлять индекс по документам, используйте
[`reactifact.knowledge`](knowledge.md) и его ingestion-`Connector`;
`IndexSource` превращает knowledge-индекс обратно в обычный `Source`. Это же
встроенный путь для векторного поиска: `EmbeddingSource` в core больше нет —
есть опциональный `KnowledgePipeline` + `IndexSource` (или свой `Source`).

```python
from reactifact import Context, RuntimeResources
from reactifact.sources import (
    CSVSource,
    FileSystemSource,
    JSONSource,
    SQLiteSource,
    WebSource,
)

ctx = Context(
    resources=RuntimeResources(
        sources={
            "docs": FileSystemSource("./docs"),                 # по ключевым словам по умолчанию
            "catalog": CSVSource("data/"),                      # каталог с .csv-файлами
            "json": JSONSource("data/json/"),                   # JSON + сырые байты
            "ledger": SQLiteSource(                             # поиск по текстовым колонкам
                "app.db",
                table="refunds",
                locator_column="id",
                text_columns=("title", "body"),
                title_column="title",
            ),
            "web": WebSource(["https://example.com/docs"]),     # страницы тянутся лениво
        }
    )
)
```

## SourceRef

Общий результат *любого* поиска — `SourceRef`: ранжированный, скоупированный
указатель:

```python
class SourceRef(BaseModel):
    source_id: str         # какой источник его произвёл
    locator: str           # стабильный локатор внутри источника (путь / URL / id)
    fragment: str = ""     # chunk/секция внутри локатора; входит в stable_id
    metadata: dict         # owner_id-скоуп, флаг structured, доп. контекст
    score: float | None    # ранг/оценка совпадения, если источник скорирует
    title: str             # опциональный заголовок
    excerpt: str           # маленький превью-фрагмент
    query_id: str          # запрос, который его нашёл
```

`SourceRef.stable_id()` хеширует `source_id:locator` плюс необязательный
`fragment`, поэтому разные чанки одного документа получают разные refs; это
позволяет строить детерминированные id артефактов
(`ref:{stable_id}:{owner_id}` в `add_search_sources`), так что повторные поиски
идемпотентны.

## Встроенные источники

| Источник | Назначение | Примечания |
| --- | --- | --- |
| `FileSystemSource` | поиск по ключевым словам по локальным файлам | `scorer` опционален; по умолчанию — пересечение слов |
| `CSVSource` | запрос к каталогу/таблице, возвращает структурированные строки | детерминированно, без эмбеддингов |
| `JSONSource` | локальные `.json`-файлы; возвращает разобранный JSON | фиксирует сырые байты + `application/json` |
| `SQLiteSource` | поиск по ключевым словам в текстовых колонках SQLite | соединение на операцию; `resolve` возвращает dict строки; идентификаторы валидируются, `where` — доверенный SQL |
| `WebSource` | живой веб: поиск + **ленивое** разрешение страниц | тянет *обещанные* документы по требованию |

## Ленивая материализация

`WebSource` (и удалённые источники вообще) возвращают *ссылки*, а не содержимое.
Разрешение документа — явное и ленивое: демо research тянет только те страницы,
которые решило использовать, и связывает полученный документ с референсом:

```text
SourceRef --materialized_from--> TypedDoc
```

## Captured resolution (квитанции извлечения)

`Source.resolve_captured(ref) -> ResolvedSource` возвращает контент вместе с
доказательствами для аудируемой квитанции: сырые `raw`-байты, `content_type`,
`source_revision` (ETag/commit/версия, если доступны) и `complete`.
`FileSystemSource`, `CSVSource` и `WebSource` фиксируют реальные байты
источника (а для web — ещё и ревизию ETag/Last-Modified). Свой `Source`,
реализующий только `resolve()`, продолжает работать: дефолтный
`resolve_captured()` хеширует каноническое представление контента и помечает
capture как `partial` (`complete=False`). Переопределите `resolve_captured()`
для настоящих сырых байтов и `capture_identity(ref)` для id/версии/конфига
extractor'а.

`add_materialize_doc(..., capture=True)` создаёт артефакт `SourceCapture`
(`capture:resolved:{ref_id}`) со связями
`doc --extracted_from--> capture --materialized_from--> SourceRef`; сбой
разрешения создаёт `failed`-capture с ошибкой, а не прячет его.
`AuditReport.captures` и `report_to_markdown` показывают сырой digest,
identity extractor'а и статус; `verify_capture_bytes` сверяет
архивные/скачанные байты с зафиксированным digest. Это подтверждает шаг
извлечения, но не заявляет, что сам источник правдив.

Рецепт [`add_materialize_doc`](recipes.md) кодирует ровно этот поток.

## Захват warehouse/table-снимков

SQL/warehouse-чтения фиксируют временной срез, а не только версию артефакта.
Отнаследуйтесь от `WarehouseSource` и реализуйте
`read_table(...) -> TableRead`; `capture(...)` создаёт `TableSnapshot` и может
заархивировать байты результата в `CaptureStore`:

```python
# not-run: illustrative
from reactifact.capture import (
    InMemoryCaptureStore,
    TableRead,
    WarehouseSource,
    verify_table_snapshot,
)

class SalesWarehouse(WarehouseSource):
    def read_table(self, *, table, query, params, partition=""):
        # выполните запрос к warehouse; верните rows/raw bytes + identity источника
        return TableRead(
            rows=rows,
            snapshot_id="warehouse-snapshot-id",
            as_of="2026-12-26T00:00:00Z",
            environment={"engine": "postgres", "engine_version": "16.2"},
        )

snapshot = await SalesWarehouse("warehouse:sales", warehouse="analytics").capture(
    table="refunds",
    query="SELECT amount, currency FROM refunds WHERE day = :day",
    params={"day": "2026-12-26"},
    capture_store=InMemoryCaptureStore(),
)
check = verify_table_snapshot(
    snapshot,
    rows=restated_rows,
    snapshot_id=live_snapshot_id,
    as_of=live_as_of,
    environment=live_environment,
)
```

`SQLiteWarehouseSource` и `PostgresWarehouseSource` реализуют этот протокол
из коробки: SQLite выполняет read-only запросы к файлу (и сообщает версию
движка); PostgreSQL переводит транзакцию в read-only, использует именованные
плейсхолдеры `%(name)s` и при возможности фиксирует
`txid_current_snapshot()`/`CURRENT_TIMESTAMP` как временную идентичность. У
SQLite нет авторитетного snapshot id, поэтому для полного receipt'а
архивируйте байты результата (`capture_store=`).

`query_sha256` покрывает канонический запрос, привязанные параметры и контракт
извлечения; `result_sha256` фиксирует точные байты результата;
`snapshot_id`/`as_of` — временная идентичность; метаданные окружения
(engine/schema/column version, collation/timezone/planner settings) хранятся
отдельно; `capture_sha256` связывает кортеж идентичности, поэтому
исправленные-и-возвращённые байты в другое время не схлопываются.
`verify_table_snapshot` проверяет сначала семантику, затем контент, затем
временную идентичность, затем окружение: вердикты — `match`, `drift`,
`unverifiable` (включая partial-capture без snapshot id/архива),
`same_extraction_newer_engine` и `environment_drift`. Совпадение байтов при
другом snapshot id/as-of — это `drift` с `content_matches=True` и
`temporal_matches=False`; чистым он никогда не считается. Прямые DB/tool-чтения
в обход capture остаются partial и не могут заявлять snapshot pinning.

## Типовые стадии поиска в демо

```text
question port ──► add_search_sources ──► SourceRefs (ранжированные, скоуп на владельца)
                                   │
                                   ▼  (выбор релевантных + ленивое разрешение для web)
                              TypedDoc / строки
                                   │
                                   ▼
                            Evidence (извлечённое, со скоупом)
```

## Пример: CSVSource для детерминированных чисел

Цены каталога никогда не идут через LLM. CSV-источник возвращает точные строки;
стадия оценки в примере `repair` умножает количества на цены из каталога
детерминированно:

```python
catalog = CSVSource("data/", source_id="catalog")
refs = await catalog.asearch("штукатурка", limit=20)
```

Можно указывать `CSVSource` на любую структурированную таблицу и искать по
ключевым словам, получая нужные строки для вычислений.