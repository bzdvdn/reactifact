# База знаний

Каждый класс и функция этой страницы отрисованы из docstring'ов в
[knowledge API reference](../reference/knowledge.md). (опциональный слой)

`reactifact.knowledge` превращает разнородные документы в индексируемый корпус,
не добавляя второй агентский фреймворк. Слой **code-first**: коннектор — это
объект, конфигурация — обычный Python, а YAML-загрузчика, реестра плагинов
и type strings нет. CLI — тонкий runner над теми же объектами.

Слой сознательно отделён от реактивного ядра. `reactifact` никогда его не
импортирует; knowledge импортирует core-протоколы и переиспользует эмбеддер,
уже подключённый к `RuntimeResources`:

```text
Connector -> RawDocument -> Document -> Chunk -> EmbeddingProvider -> Index
```

Встроенный пример `examples/knowledge` использует этот слой для текстового
корпуса; `examples/knowledge_formats` проходит путь смешанных форматов,
ledger заданий и `/knowledge` end to end. На уровне установки это просто
core-пакет (`pip install "reactifact[knowledge]"`); extra не добавляет
runtime-зависимостей.

## Source и Connector

Две возможности с разным жизненным циклом:

| | `Source` (`reactifact.sources`) | `Connector` (`reactifact.knowledge`) |
| --- | --- | --- |
| Когда | во время запроса, внутри агента | во время индексации, до запросов |
| Что делает | `search(query)` + `resolve(ref)` | `fetch()` / `list_documents()` |
| Возвращает | `SourceRef` | `RawDocument` |
| Пример | `CSVSource`, `WebSource` | `FilesystemConnector`, ваш API-коннектор |

`IndexSource` — мост: он превращает готовый knowledge-индекс в обычный
`Source` для `RuntimeResources.sources`.
## Собрать пайплайн

```python
from reactifact import RuntimeResources
from reactifact.knowledge import (
    KnowledgePipeline,
    ProviderEmbedder,
    SectionsChunker,
    SqliteIndex,
)
from reactifact.providers import embedder_from_env

resources = RuntimeResources(embedder=embedder_from_env())

pipeline = KnowledgePipeline(
    connector,
    chunker=SectionsChunker(max_tokens=400, overlap=60),
    embedder=ProviderEmbedder(resources.embedder),  # core-провайдер
    index=SqliteIndex(".reactifact/knowledge.db"),
)

report = await pipeline.run(
    incremental=True,
    state_path=".reactifact/knowledge/state.json",
)
```

`ProviderEmbedder` принимает опциональный `dimensions=`: каждый вектор обязан
иметь этот размер, а количество векторов — совпадать с числом чанков, поэтому
смена модели падает до записи в Qdrant/SQLite. Размер входит в `signature`,
поэтому persistent embedding-кэш не переиспользуется при смене размерности.

Передайте тот же размер индексу (`QdrantIndex(..., dimensions=1536)` /
`SqliteIndex(..., dimensions=1536)` / `PgVectorIndex(..., dimensions=1536)` /
`ChromaIndex(..., dimensions=1536)`), чтобы падать ещё и на границе
хранилища — до любого upsert и с явной ошибкой «expected 1536».

`connector` — любой объект с `source_id` и асинхронным `fetch()`, возвращающим
`RawDocument`. Добавьте `list_documents()` и `fetch(uris=...)`, чтобы
инкрементальные запуски не скачивали неизменившиеся тела:

```python
from reactifact.knowledge import DocumentMeta, RawDocument

class DocsConnector:
    source_id = "docs"

    async def list_documents(self) -> list[DocumentMeta]:
        ...

    async def fetch(self, *, uris: set[str] | None = None) -> list[RawDocument]:
        ...
```

`RawDocument.from_text(...)` — обычный code-first хелпер. Metadata
(`documentId`, `sourceUrl`, `title`) сливается в каждый чанк, поэтому цитаты
переживают retrieval. Встроенные чанкеры также добавляют координаты
`section_index`, `chunk_index` и `heading` — этого достаточно, чтобы отрисовать
и подсветить цитату.

## Запрос

```python
hits = await pipeline.query(
    "how do I install it?",
    top_k=5,
    hybrid=True,          # dense + BM25, слияние через Reciprocal Rank Fusion
    filters={"space": "ENG"},
    principals=["alice"], # опциональная проверка ACL
)
for hit in hits:
    print(hit.source_uri, hit.score, hit.text[:80])
```

Retrieval ограничен `source_id` пайплайна: в общем индексе чужие источники не
попадут в выдачу. Передайте `source_id=`, чтобы явно запросить другой источник,
или голый индекс + `embedder=` в `reactifact.knowledge.query(...)`.

`min_score` фильтрует только dense-результаты по косинусу. У hybrid-оценок
другая шкала (rank fusion, не similarity), поэтому `min_score` при
`hybrid=True` теперь даёт `ConfigError`, а не молча выкидывает всё.
`hybrid=True` также требует индекс с `keyword_search`; dense-only индексы
должны использовать `hybrid=False`.

`max_per_document=N` оставляет не больше `N` чанков одного документа в выдаче,
чтобы один длинный документ не вытеснял остальные. Документы определяются по
metadata `document_id`/`documentId`, иначе по `source_uri`. Ограничение
применяется до `rerank`, поэтому реранкер видит разнообразных кандидатов.

`mmr=MMR(lambda_=0.3)` переранжирует over-fetched кандидатов по релевантности
**и** новизне (Maximal Marginal Relevance). `lambda_=1` — чистая
релевантность, `0` — чистая новизна; пайплайн эмбеддит тексты кандидатов своим
эмбеддером, после `min_score`/`max_per_document` и до `rerank`. Для
`query_by_vector` при MMR нужен `embedder=`.

Каждый хит несёт provenance retrieval: `dense_rank`, `keyword_rank`,
`rerank_rank`, `score_kind` (`"dense"` или `"rrf"`) и стабильный `chunk_id`.
`IndexSource` кладёт их в `SourceRef.metadata["retrieval"]` и использует chunk
id как `fragment` рефа, поэтому два чанка одного документа получают разные id
артефактов.

Вектор уже есть? `query_by_vector(...)` делает тот же retrieval без эмбеддинга
текста. Передайте `query_text=`, если используете `hybrid=True` (BM25 нужны
слова) или `rerank=` (реранкеру нужен запрос).

## Метрики retrieval

`reactifact.eval.retrieval` оценивает качество ранжирования без ответа:
recall@k, precision@k, MRR, nDCG@k и hit rate. `reactifact.knowledge.eval`
связывает пайплайн с этими метриками:

```python
from reactifact.eval import RetrievalCase
from reactifact.knowledge import evaluate_pipeline

report = await evaluate_pipeline(
    pipeline,
    [
        RetrievalCase("how do I install?", relevant=["install.md"]),
        RetrievalCase("refund policy", relevant={"refund.md": 2.0}),
    ],
    k=5,
    hybrid=True,
)
print(report.render())
report.assert_passed({"recall": 0.9})   # CI-гейт
```

`relevant` — список (бинарная) или mapping (graded gains). Ключ по умолчанию
сравнивает документы (`documentId`, иначе `source_uri`); передайте
`key=chunk_key` для метрик на уровне чанков. `cases_from_dataset(dataset)`
строит кейсы из `inputs["query"]` и `reference_outputs["relevant"]`. Кейс без
релевантных id пропускается, а не получает ноль.

## Rerank

Базовый hook — это доменный код: политика релевантности ваша. `query` даёт
его, а ниже есть опциональный LLM-хелпер:

```python
from collections.abc import Sequence
from reactifact.knowledge import SearchHit

def prefer_runbooks(
    query: str, hits: Sequence[SearchHit], top_k: int
) -> list[SearchHit]:
    ranked = sorted(
        hits,
        key=lambda hit: hit.metadata.get("kind") != "runbook",
    )
    return [hit.model_copy(update={"score": 1.0 - i / len(ranked)})
            for i, hit in enumerate(ranked[:top_k])]

hits = await pipeline.query(
    "checkout is timing out",
    top_k=5,
    hybrid=True,
    rerank=prefer_runbooks,
)
```

- Вызывается после dense/hybrid retrieval и `min_score`, до финального
  отсечения по `top_k`.
- Получает over-fetch кандидатов (`top_k * 4`), поэтому может продвигать или
  фильтровать.
- Может быть синхронным или асинхронным; возвращает любое подмножество в любом
  порядке.
- Исключения пробрасываются. Это код приложения, и тихий откат к исходному
  порядку скрыл бы проблемы релевантности. Для best-effort retrieval оберните:

```python
async def safe_rerank(query, hits, top_k):
    try:
        return await my_reranker(query, hits, top_k)
    except Exception:
        logger.warning("domain rerank failed", exc_info=True)
        return list(hits[:top_k])
```

### Готовый LLM-реранкер

`llm_reranker` — опциональная фабрика, а не отдельный клиент: она использует
core chat-провайдер `LLMProvider`, независимый от embedding-провайдера, по
которому построен индекс.

```python
from reactifact.knowledge import llm_reranker

rerank = llm_reranker(
    resources.llm,  # chat-провайдер, не resources.embedder
    instructions="Prefer runbooks; ignore deprecated docs.",
)
hits = await pipeline.query("checkout is timing out", top_k=5, rerank=rerank)
```

Доменный промпт можно заменить на обоих уровнях:

```python
from reactifact.knowledge import RERANK_OUTPUT_CONTRACT, llm_reranker

def render(query, hits, top_k):
    lines = [f"Query: {query}"]
    for index, hit in enumerate(hits, start=1):
        kind = hit.metadata.get("kind", "doc")
        lines.append(f"[{index}] ({kind}) {hit.text[:800]}")
    return "\n".join(lines)

rerank = llm_reranker(
    resources.llm,
    system_prompt=(
        "You rank support excerpts. "
        + RERANK_OUTPUT_CONTRACT
        + " Prefer runbooks over marketing pages; prefer newer docs on ties."
    ),
    user_prompt=render,
)
```

- `system_prompt` заменяет системный промпт целиком — сохраните в нём
  `RERANK_OUTPUT_CONTRACT`.
- `instructions` добавляет доменные правила к базовому промпту.
- `user_prompt` заменяет рендер нумерованных excerpt'ов и получает полные
  `SearchHit`, поэтому может использовать metadata (`kind`, `documentId`, ...).
- Fail-soft: ошибка провайдера, невалидный JSON или не-перестановка вызывают
  `on_error` (или warning в лог) и сохраняют исходный порядок. Сырой
  `rerank=` hook остаётся fail-loud.
- Сначала hybrid: LLM-реранк добавляет latency, стоимость и
  недетерминированность.

## Индексы

| Индекс | Хранение | Особенности |
| --- | --- | --- |
| `MemoryIndex` | процесс | тесты, небольшие прототипы; поддерживает keyword-поиск |
| `SqliteIndex` | один файл | zero infrastructure, brute-force косинус; поддерживает keyword-поиск |
| `QdrantIndex` | удалённо | минимальный REST-клиент (без SDK); коллекция создаётся по требованию; hybrid сужает выдачу на сервере, затем BM25 ранжирует локально |
| `PgVectorIndex` | Postgres | extra `pg`; нужен `CREATE EXTENSION vector`; косинус; серверные metadata/ACL-фильтры и keyword-поиск через `tsvector` |
| `ChromaIndex` | локальная папка / удалённый клиент | опциональный extra `chromadb`; косинусное расстояние; только dense (`hybrid=True` даёт `ConfigError`); опциональный `dimensions=`; `client=` переиспользует существующий Chroma-клиент |

Все бэкенды реализуют детерминированные point id, per-source `reconcile`,
фильтры по metadata и опциональную видимость по ACL. Point id включает
`chunk_index` чанкера, поэтому одинаковые тела в двух секциях не схлопываются. Смена бэкенда не меняет
пайплайн.

Встроенные индексы проверяют размерность вектора: первый upsert фиксирует
размер, а вектор другого размера даёт `ConfigError` до записи. Смена модели
эмбеддингов падает на границе, а не внутри клиента БД. `ChromaIndex`
дополнительно полагается на собственную проверку коллекции для уже
существующих данных.

Опциональные возможности — это runtime-checkable протоколы, а не `getattr`:
`KeywordIndexer` (`keyword_search`), `BatchIndexer` (`upsert_batch`) и
`CountableIndex` (`count`). Адаптер реализует только то, что поддерживает;
пайплайн проверяет протокол и использует возможность либо даёт явный
`ConfigError`.

`PgVectorIndex` требует `pip install "reactifact[pg]"` и базу с расширением
pgvector. Передайте `dsn=` или `dsn_env=`; `text_search_config` по умолчанию
`simple` (языконейтрально), можно `english` для стемминга. Таблица по умолчанию
живёт в PostgreSQL-схеме `reactifact` (`schema=` переопределяет, `schema=None`
оставляет legacy-размещение по search_path). Если `dimensions=`
не передан, размерность `vector(n)` существующей таблицы читается из схемы БД,
поэтому после перезапуска приложения можно искать и делать reconcile без
повторного указания размерности; upsert вектора другой размерности всё равно
падает с `ConfigError` до записи. Операции с БД на одном экземпляре
`PgVectorIndex` сериализуются его connection-lock. `ChromaIndex` опционален:
`pip install "reactifact[knowledge-chroma]"`. Значения metadata строкифицируются
под scalar-only ограничение Chroma; полные исходные metadata сохраняются в
`__metadata` и возвращаются в `SearchHit.metadata`.

## Инкрементальная индексация

`run(incremental=True)` хранит состояние `DocStore`, ключом которого служат
**идентичность источника и подпись пайплайна** (настройки extraction, chunking,
embedding). Изменение размера чанка или модели эмбеддингов инвалидирует
отпечатки, а не оставляет устаревшие чанки. Хэш документа включает content type
и metadata, а не только байты: изменение ACL/title/tag переиндексирует
документ даже при неизменном тексте. Состояние коммитится только после
успешного запуска. Запуски сериализуются по `(state_path, source_id)` внутри
процесса; между процессами контракт — один ingestion-писатель на источник
(если запускаете несколько воркеров, используйте внешнюю блокировку).

Ошибка коннектора прерывает запуск **до** reconcile, поэтому временная
недоступность источника никогда не выглядит как удаление корпуса.

### Capture-квитанции ingestion

Передайте `capture=True` (или `capture_store=...`, который включает capture)
в `KnowledgePipeline`, чтобы фиксировать шаг извлечения для каждого
изменённого документа:

```python
from reactifact.capture import FileCaptureStore
from reactifact.knowledge import KnowledgePipeline

pipeline = KnowledgePipeline(
    connector,
    embedder=embedder,
    index=index,
    archive=archive,
    capture=True,
    capture_store=FileCaptureStore(".reactifact/knowledge/captures"),
)
```

Тогда `Document.metadata["capture"]` содержит `SourceCapture` с SHA-256 и
размером сырых `RawDocument`, content type, fingerprint/ревизией источника,
identity/config hash extractor'а и флагом `raw_archived`; архив, chunk'и и
`IndexSource`-refs его пробрасывают. При ошибке извлечения с
`on_error="collect"` failed-capture записывается в `IngestFailure.capture`, а не
скрывается. Прочитать обратно:
`capture_from_metadata(document.metadata)`. Это фиксирует воспроизводимость и
дрейф извлечения, но не сертифицирует правильность интерпретации источника.

### Бэкенды DocStore

`DocStore` — это протокол. `JsonDocStore` (по умолчанию при `state_path=`) —
один JSON-файл, перезаписываемый при сохранении; подходит для небольших
корпусов. `SqliteDocStore` хранит те же fingerprints и ledger запусков в
SQLite с транзакционной построчной записью:

```python
from reactifact.knowledge import SqliteDocStore

docstore = SqliteDocStore(".reactifact/knowledge/state.sqlite3")
await pipeline.run(docstore=docstore)
```

Оба дают `entry`/`commit`/`save`/`record_run`/`runs`/`snapshot`, поэтому
пайплайну и странице статуса не важно, какой бэкенд используется. Чтобы
выбрать SQLite, передайте `docstore=` явно; `state_path=` продолжает
использовать JSON.

### Изоляция ошибок, прогресс и конкурентность

По умолчанию плохой документ прерывает запуск (`on_error="fail_fast"`). Для
больших корпусов можно собирать ошибки и продолжать:

```python
from reactifact.knowledge import IngestProgress

events: list[IngestProgress] = []
report = await pipeline.run(
    incremental=True,
    on_error="collect",
    on_progress=events.append,
)
report.documents_failed       # количество
report.failures               # [IngestFailure(uri, stage, error), ...]
```

Документ с ошибкой **не коммитится** в `DocStore`; его старые точки в индексе
сохраняются, а следующий incremental-запуск повторит попытку. `on_progress`
получает этапы (`start`, `fetch`, `extract`, `embed`, `index`, `reconcile`,
`done`) и события по документам/ошибкам со счётчиками.

`document_concurrency` (по умолчанию `1`) параллелит extract/chunk по
документам; события прогресса приходят по мере завершения каждого документа.
Fetch остаётся за коннектором; `ProviderEmbedder` уже батчит и ограничивает
конкурентность эмбеддингов.

`run(..., batch_size=N)` ограничивает память ingestion: с `ListingConnector`
за раз скачивается, извлекается, эмбеддится и пишется только один батч тел, а
pending-чанки и векторы освобождаются после каждого батча. State всё равно
коммитится один раз в конце; ошибка fail-fast оставляет предыдущие батчи
записанными, но без reconcile — следующий запуск это исправит.

Без `DocStore` (неинкрементальный запуск) у упавшего документа нет прежнего
хэша для восстановления, поэтому `on_error="collect"` пропускает reconcile
удалений за этот запуск: успешные документы всё равно upsert-ятся, но ничего
не удаляется. Для полного поведения «сохранить и повторить» используйте
`incremental=True`.

### Статус пачки и `ingest_all`

`IngestReport.status` — `ok`, `partial` или `failed`; в `error` попадает
фатальная ошибка запуска, если отчёт построил batch-оркестратор.
`pipeline.run()` по-прежнему бросает исключение при фатальной ошибке — чтобы
не оборачивать каждый источник в `try/except`, используйте `ingest_all`:

```python
from reactifact.knowledge import IngestJob, ingest_all

reports = await ingest_all(
    [
        IngestJob(pipeline_a, {"state_path": ".reactifact/a.json"}),
        IngestJob(pipeline_b, {"docstore": store_b}),
    ],
    max_concurrency=1,
)
for report in reports:
    print(report.source_id, report.status, report.error)
```

Результаты сохраняют порядок входа. Упавший pipeline становится
`IngestReport(status="failed", error="Type: message", …)` с ошибкой стадии
`run`, остальные источники при этом выполняются. `ingest_all_sync` —
синхронная обёртка; `max_concurrency=1` безопасен по умолчанию, потому что
индексы и state-файлы обычно ждут одного писателя на источник. Передайте
`close=True`, если этот вызов владеет pipeline'ами: каждый закроется в том же
loop после своего запуска, в том числе при ошибке.

## Мост в агентский рантайм

Две интеграции явные и опциональные:

```python
from reactifact.knowledge import IndexSource, IngestStep

# retrieval как обычный reactifact Source
source = IndexSource(pipeline, hybrid=True)
ctx = Context(resources=RuntimeResources(embedder=..., sources={"kb": source}))

# индексация как typed Flow-нода (возвращает IngestReportArtifact)
ingest = flow.node(IngestStep(pipeline), name="ingest")
```

В большинстве сервисов индексация — фоновая задача, а не шаг агента: вызывайте
`pipeline.run(...)` из scheduler/worker и отдавайте агентам только `IndexSource`.

`IndexSource(expand="section")` (или `"document"`) заставляет `resolve`
возвращать родительскую секцию/документ вместо найденного чанка: он
перезапрашивает документ и прогоняет тот же экстрактор, поэтому parent-текст
никогда не хранится в индексе. Для `ListingConnector` используется
`fetch(uris=...)`, для обычного коннектора — полный fetch; отсутствующий
документ или секция даёт `KnowledgeError`, который `add_materialize_doc` передаёт
в `on_error`.

`IndexSource(principals=["alice"])` (или callable, возвращающий principals)
применяет ACL-фильтрацию к каждому поиску, чтобы RAG не мог молча запросить
без identity. `require_principals=True` превращает отсутствие identity в
`ConfigError`, а не в нефильтрованный поиск.

## Полнотекстовый архив и query-only источники

`DocStore` хранит fingerprints, а не текст. `IndexSource` с
`expand="section"|"document"` обычно заново запрашивает документ у коннектора
и повторно запускает экстрактор. Для API-источников (карточки Confluence,
plugin cards) или медленных/офлайн-источников полезно хранить извлечённое
Canonical Content Tree в опциональном архиве:

```python
from reactifact.knowledge import (
    IndexSource, KnowledgePipeline, SqliteDocumentArchive,
)

archive = SqliteDocumentArchive("var/knowledge/documents.sqlite3")
pipeline = KnowledgePipeline(connector, embedder=embedder, index=index, archive=archive)
source = IndexSource(pipeline, expand="document", archive=archive)
```

`KnowledgePipeline` записывает каждый успешно извлечённый документ и после успешного
запуска удаляет URI, которых больше нет, по тем же правилам «не удалять при
ошибке», что и индекс. `PostgresDocumentArchive(dsn)` использует extra
``pg`` для флота воркеров и по умолчанию схему `reactifact` (`schema=`
переопределяет, `schema=None` оставляет legacy-таблицы search_path); для
другого backend реализуйте протокол `DocumentArchive`. Существующие
SQLite/Postgres-архивы 0.38 мигрируются на месте колонкой `metadata` (старые
строки читаются как `{}`).

`Document.metadata` несёт исходные детали (`sourceUrl`, path, project, page
id, время обновления, …). Экстракторы копируют его из
`RawDocument.metadata`; архив сохраняет, а `IndexSource.resolve_document(ref)`
возвращает весь `Document` (текст и метаданные). При
`expand="section"|"document"` `asearch` заранее кладёт метаданные архива в
`SourceRef.metadata`, поэтому `sourceUrl`/`path` доступны без второго вызова.
Встроенные `archive.get_text(uri)` и
`reactifact.knowledge.document_text(document)` дают плоский текст для
citation store.

Query-only процесс может вообще не создавать коннектор:

```python
source = IndexSource.from_index(
    index, embedder,
    archive=archive,
    scope_source_id="docs",   # без него — поиск по всем источникам индекса
    expand="document",
)
```

`IndexSource.from_index` ищет по индексу и резолвит секции/документы из
архива; `scope_source_id` ограничивает одним источником, по умолчанию поиск
идёт по всем. Архив хранит текст и метаданные; ACL-фильтры по-прежнему
выполняются в `query()` до возврата ref, поэтому архив не должен становиться
обходным путём к документам, которые пользователю недоступны.

## Свои коннекторы и индексы

Встроенный `FilesystemConnector` закрывает обычный случай локальных документов:

```python
from reactifact.knowledge import FilesystemConnector, KnowledgePipeline

pipeline = KnowledgePipeline(
    FilesystemConnector("docs", source_id="docs"),
    embedder=embedder,
    index=index,
)
```

Он даёт content-отпечатки и `fetch(uris=...)`, поэтому инкрементальные запуски
пропускают неизменившиеся файлы. Отсутствующий root поднимает `SourceError`,
а не трактует корпус как пустой и не удаляет его при reconcile.

### Встроенные коннекторы и экстракторы

| Коннектор | Особенности |
| --- | --- |
| `FilesystemConnector` | текстовые файлы в каталоге; content-хэши; fetch по URI |
| `HttpConnector` | явные URL или sitemap; отпечатки `ETag`/`Last-Modified`; `httpx` — core-зависимость |
| `S3Connector` | один бакет с опциональным префиксом; листинг по `ETag`; `knowledge-s3` (`boto3`) |
| `GcsConnector` | один бакет; листинг по generation/ETag; `knowledge-gcs` (`google-cloud-storage`) |
| `AzureBlobConnector` | один контейнер; листинг по ETag; `knowledge-azure` (`azure-storage-blob`) |
| `GitLabConnector` | один проект или целая группа; globs/exclude globs; листинг по blob SHA; raw fetch; без локального mirror; опциональный `include_last_commit` (`httpx`) |
| `ConfluenceConnector` | spaces и/или page ids; версия как fingerprint; allowlist `allowed_spaces`; `include_children="auto"`; режим card/full (`httpx`) |
| `InMemoryConnector` | mapping `{uri: text}` для тестов, профилей и статических документов |

| Экстрактор | Вход | Extra |
| --- | --- | --- |
| `MarkdownExtractor` | Markdown / plain text | — |
| `HtmlExtractor` | статический HTML | — |
| `CsvExtractor` | CSV → секции Markdown-таблиц | — |
| `JsonExtractor` | JSON-объекты/массивы → секции | — |
| `PdfExtractor` | одна секция на страницу PDF | `knowledge-pdf` (`pypdf`) |
| `DocxExtractor` | заголовки, абзацы и таблицы DOCX | `knowledge-office` (`python-docx`) |
| `XlsxExtractor` | одна секция на лист, строки `a | b | c` | `knowledge-office` (`openpyxl`) |
| `PptxExtractor` | одна секция на слайд: заголовок, текст, таблицы | `knowledge-office` (`python-pptx`) |
| `XmlExtractor` | листья с путями (`root/item/name: …`) | `knowledge-xml` (`defusedxml`) |

`AutoExtractor` выбирает по content type, затем по суффиксу URI. Опциональные
экстракторы импортируются лениво, а ошибка называет нужный extra.

```python
from reactifact.knowledge import HttpConnector

pipeline = KnowledgePipeline(
    HttpConnector(sitemap="https://docs.example/sitemap.xml"),
    embedder=embedder,
    index=index,
)
```

Реестра расширений нет — реализуйте протокол и передайте экземпляр:

- **Коннекторы источников** реализуют `Connector` (`source_id` + `fetch()`) или
  `ListingConnector` (плюс `list_documents()` и `fetch(uris=...)` для дешёвых
  инкрементальных пропусков).
- **Векторные хранилища** реализуют `Indexer` (`upsert`, `reconcile`,
  `search`); добавьте `KeywordIndexer.keyword_search` для hybrid-поиска,
  `BatchIndexer.upsert_batch` для пакетной записи и `CountableIndex.count` для
  страницы статуса. Это runtime-checkable протоколы: достаточно реализовать
  метод.

`MemoryIndex`, `SqliteIndex`, `QdrantIndex`, `PgVectorIndex` и `ChromaIndex` —
референсные реализации одного контракта; адаптер под Milvus — это просто ещё
один класс, переданный как `index=`.

### Свой индекс

Хранилищу достаточно реализовать `upsert`, `reconcile`, `search` (и
`aclose`); минимальный адаптер выглядит так:

```python
from collections.abc import Mapping, Sequence

from reactifact.knowledge import Chunk, SearchHit
from reactifact.knowledge.indexes import check_dimensions, point_id


class MyIndex:
    def __init__(self) -> None:
        self._rows = {}
        self._dimensions = None

    async def upsert(self, chunk, vector, *, source_id, artifact_hash):
        self._dimensions = check_dimensions(
            self._dimensions, vector, backend="myindex"
        )
        pid = str(
            point_id(
                chunk.source_uri,
                chunk.text,
                chunk_index=chunk.metadata.get("chunk_index"),
            )
        )
        self._rows[pid] = (chunk, vector, source_id, artifact_hash)

    async def reconcile(self, source_id: str, current: Mapping[str, str]) -> None:
        for pid, (chunk, _vector, source, artifact_hash) in list(self._rows.items()):
            if source == source_id and current.get(chunk.source_uri) != artifact_hash:
                del self._rows[pid]

    async def search(
        self,
        vector: list[float],
        *,
        top_k: int = 5,
        filters: Mapping[str, str] | None = None,
        principals: Sequence[str] | None = None,
        source_id: str | None = None,
    ) -> list[SearchHit]:
        check_dimensions(self._dimensions, vector, backend="myindex")
        hits = []
        for chunk, stored, source, _artifact_hash in self._rows.values():
            if source_id is not None and source != source_id:
                continue
            if filters and not all(
                str(chunk.metadata.get(key)) == value
                for key, value in filters.items()
            ):
                continue
            acl = chunk.metadata.get("acl")
            if (
                principals is not None
                and isinstance(acl, (list, tuple))
                and acl
                and not (set(map(str, acl)) & set(map(str, principals)))
            ):
                continue
            hits.append(
                SearchHit(
                    text=chunk.text,
                    source_uri=chunk.source_uri,
                    metadata=dict(chunk.metadata),
                    score=sum(a * b for a, b in zip(vector, stored)),
                )
            )
        hits.sort(key=lambda hit: hit.score, reverse=True)
        return hits[:top_k]

    async def aclose(self) -> None:
        pass
```

Ключевые требования пайплайна: детерминированные id (`point_id` или
`chunk_point_id`, чтобы повторный ingest заменял точку), фильтры по
`source_id` и metadata, ACL-фильтрация при переданных `principals`,
per-source `reconcile`, `ConfigError` при несовпадении размерности и
идемпотентный `aclose()`. Добавьте `upsert_batch`, `keyword_search` и `count`,
чтобы включить `BatchIndexer`, `KeywordIndexer` (hybrid retrieval) и
`CountableIndex` (страница статуса).

Запустите тот же contract suite, что и для встроенных индексов:

```python
import asyncio

from reactifact.knowledge import assert_index_contract


def test_my_index_contract() -> None:
    asyncio.run(
        assert_index_contract(
            MyIndex(),
            keyword_search=False,  # True, когда реализован keyword_search()
            batch=False,           # True, когда реализован upsert_batch()
        )
    )
```

`assert_index_contract` проверяет детерминированные id, фильтры
metadata/ACL/`source_id`, reconcile, ошибки несовпадения размерности и пустого
вектора, опциональные capabilities и `aclose()`. Используйте свежий индекс
(или векторы той же размерности 2); проверка пишет и затем reconcile-ит
уникально помеченные чанки.

## CLI, расписание и ledger заданий

`reactifact knowledge sync` прогоняет зарегистрированные источники один раз и
выходит — это примитив для cron, Kubernetes CronJob и Celery/Dramatiq:

```bash
reactifact knowledge sync myapp.knowledge:REGISTRY --all --incremental \
  --state .reactifact/knowledge/state.sqlite3 \
  --jobs-db .reactifact/knowledge/jobs.sqlite3 --json
```

Реестр — это dict `{source_id: factory}` или любой объект с
`build(source_id)`. Пайплайны собираются внутри runner'а, поэтому клиенты
биндутся к его loop-у и закрываются там же.

Каждый запуск сначала клеймится в **ledger заданий**. По умолчанию — SQLite
(`.reactifact/knowledge/jobs.sqlite3`), с `--dsn`/
`REACTIFACT_KNOWLEDGE_JOBS_DSN` — Postgres (extra `pg`). Partial unique index по
`(source_id) WHERE status IN ('queued','running')` превращает повторный enqueue
в возврат активного задания; `run_specs_sync` отдаёт по нему
`IngestStatus.SKIPPED`.

```bash
reactifact knowledge jobs --source confluence --status failed --limit 20
```

Env (флаги побеждают): `REACTIFACT_KNOWLEDGE_REGISTRY`, `_SOURCES`, `_STATE`,
`_JOBS_DB`, `_JOBS_DSN`, `_CRON`, `_TZ`, `_INCREMENTAL`, `_JSON`.

`--cron "*/15 * * * *" --tz Europe/Moscow` включает single-process планировщик
(extra `knowledge-scheduler`, `croniter`). Он сознательно не HA: для флота —
Kubernetes CronJob с `concurrencyPolicy: Forbid` или Celery beat. Ledger всё
равно не даст двум воркерам делать один источник одновременно.

Для Celery/Dramatiq вызывайте runner напрямую:

```python
from reactifact.knowledge import IngestSpec, PostgresJobLedger, run_specs_sync

reports = run_specs_sync(
    [IngestSpec("confluence")],
    registry,
    ledger=PostgresJobLedger(dsn),
    worker="celery@ingest-1",
)
```

`failure_kind(exc)` относит `SourceError`, таймауты и ошибки соединения к
`TRANSIENT`, остальное — к `PERMANENT`, чтобы очередь ретраила только то, что
может завершиться успешно. `PostgresJobLedger` и `PostgresDocumentArchive` по
умолчанию используют PostgreSQL-схему `reactifact`; `schema=` задаёт другую,
`schema=None` оставляет legacy-таблицы search_path.

## Offload-политика

Парсинг нагружает CPU, а sync-клиенты блокируют; ни то, ни другое не должно
исполняться на loop-е вызывающего. `OffloadPolicy` задаёт, где что работает:

```python
from reactifact.knowledge import OffloadMode, OffloadPolicy

pipeline = KnowledgePipeline(
    connector,
    embedder=embedder,
    offload=OffloadPolicy(
        io=OffloadMode.THREAD,       # S3/GCS/Azure, запись docstore
        parsers=OffloadMode.THREAD,  # PDF/DOCX/XLSX/PPTX/XML (по умолчанию)
    ),
)
```

- `INLINE` — вызывающий уже изолировал работу (Celery prefork, CLI);
- `THREAD` — по умолчанию; loop остаётся отзывчивым (GIL общий);
- `PROCESS` — настоящий параллелизм для парсеров; экстракторы должны
  пиклиться.

Встроенные экстракторы — `OffloadedExtractor`: `extract_sync` идёт через
политику, а async `extract` не меняется. Свои async-экстракторы работают
inline; оберните их или отправьте в свой executor.

## Страница статуса (опциональный FastAPI router)

Индексация — фоновая задача, а не агентский запуск, поэтому она не попадает в
`RunTrace`. У knowledge-слоя есть отдельный read-only router, который читает
историю запусков из `DocStore` и, если передан, ledger заданий:

```python
from fastapi import FastAPI
from reactifact.knowledge.web import create_knowledge_router

app = FastAPI()
app.include_router(
    create_knowledge_router(docstore, index=pipeline.index, ledger=ledger),
    prefix="/knowledge",
)
```

- `GET /knowledge/` — задания (статус, attempt, длительность, docs/chunks,
  ошибка, cancel) и история запусков по источникам.
- `GET /knowledge/api/knowledge/status` — данные по источникам в JSON.
- `GET /knowledge/api/knowledge/jobs` — `?source=&status=&limit=`.
- `GET /knowledge/api/knowledge/jobs/{id}` — одно задание с отчётом.
- `POST /knowledge/api/knowledge/jobs/{id}/cancel` — запросить отмену; runner
  опрашивает ledger и останавливается между документами.
- `index` опционален; если передан, страница показывает тип бэкенда и
  `count()`. `ledger` опционален; без него страница показывает только историю.

В приложении с пайплайном это монтируется одной строкой:

```python
app = application.http(knowledge=(docstore, pipeline.index, ledger))
```

Нужен extra `web` (`pip install "reactifact[web]"`); монтируется независимо от
traces-router. Дашборд traces по-прежнему описывает агентские запуски, а
`/knowledge` — сборку корпуса.

## Как встроить в приложение {: #putting-it-in-an-app }

У knowledge-ассистента две роли, даже если он запущен в одном процессе:

- **ingest** — CLI/cron/worker, который пишет индекс и state;
- **serve** — FastAPI/агентский процесс, который только читает индекс и
  показывает `/knowledge`.

Соберите их один раз в composition root (или lifespan приложения), а не на
каждый запрос:

```python
from reactifact import RuntimeResources
from reactifact.knowledge import IndexSource, SqliteDocStore, SqliteJobLedger

docstore = SqliteDocStore("var/knowledge/state.sqlite3")
pipeline = build_pipeline()          # коннектор + эмбеддер + индекс
ledger = SqliteJobLedger("var/knowledge/jobs.sqlite3")
kb = IndexSource(pipeline, hybrid=True)
resources = RuntimeResources(sources={"kb": kb})

# Application: страница заданий одной строкой
http = application.http(knowledge=(docstore, pipeline.index, ledger))
```

```python
# Ingest worker: cron, Kubernetes CronJob, Celery или Dramatiq.
from reactifact.knowledge import (
    DictRegistry, IngestSpec, SqliteJobLedger, run_specs_sync,
)

ledger = SqliteJobLedger("var/knowledge/jobs.sqlite3")
reports = run_specs_sync(
    [IngestSpec("docs", incremental=True)],
    DictRegistry({"docs": build_pipeline}),
    ledger=ledger,
    worker="ingest-1",
)
```

`build_pipeline` должен быть **фабрикой**, которая создаёт новый пайплайн (и
его клиенты) внутри event loop воркера; `run_specs_sync` владеет им и
закрывает его. В serve-процессе держите один пайплайн только для `IndexSource`
— не передавайте этот объект между event loop'ами или процессами.

Для небольшого однопроцессного приложения `KnowledgeRefresher` добавляет
single-flight цикл «на старте + по интервалу» без брокера. Запускайте sync
runner в отдельном потоке, чтобы health-check оставался отзывчивым:

```python
import asyncio
from reactifact.knowledge import (
    DictRegistry, KnowledgeRefresher, run_specs_sync,
)

refresher = KnowledgeRefresher(
    lambda: asyncio.to_thread(
        run_specs_sync, specs, DictRegistry({"docs": build_pipeline}),
        ledger=ledger, worker="app-refresher",
    ),
    interval_seconds=600,
)
refresher.start()       # вызывать внутри lifespan приложения
# await refresher.aclose() при остановке
```

Он сознательно не HA: ledger по-прежнему не даёт двум процессам запустить
один источник. Для флота используйте CLI/cron или очередь.

Ставьте только то, что индексируете: `knowledge` — базовый слой;
`knowledge-pdf`, `knowledge-office` (DOCX/XLSX/PPTX), `knowledge-xml`,
`knowledge-gcs` и `knowledge-azure` добавляют форматы/хранилища; `web` —
router. Держите state, индекс и ledger в одном месте: страница читает тот
`DocStore`, который вы ей передали, поэтому используйте тот же backend/путь,
что и воркер (`--state` по умолчанию JSON; для SQLite передайте
`SqliteDocStore` явно). Для флота перенесите ledger в
`PostgresJobLedger`, а индекс — в Qdrant/PgVector.

Полная офлайн-версия —
[`examples/knowledge_formats`](https://github.com/bzdvdn/reactifact/tree/master/examples/knowledge_formats):
сгенерированные Markdown/CSV/XLSX/PPTX/XML, SQLite ledger,
`knowledge sync|jobs` и страница `/knowledge`.

## Чего здесь сознательно нет

- YAML-пайплайнов и собственного брокера/планировщика (CLI — one-shot или
  single-process `--cron`; флот — Celery/Dramatiq).
- Реестра плагинов и type strings.
- Синтез ответов, реранк и чат — используйте `recipes.add_search_sources` +
  `recipes.add_materialize_doc` + `structured_llm`/`llm_reply`,
  `reactifact.providers` и `reactifact.recipes`.
- Evaluation и tracing — используйте `reactifact.eval` и `reactifact.tracing`.

Именно благодаря этому `knowledge` остаётся слоем возможностей, а не вторым
фреймворком внутри reactifact.
