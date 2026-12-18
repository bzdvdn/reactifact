# Источники (Sources)

Полный референс `Source`/`SourceRef` — [из docstring'ов](../reference/sources.md).

**Source** — это способность получать информацию. Векторный поиск — одна из
стратегий, не единственная: файловая система, CSV и веб (`WebSource`) уже
такие же первоклассные, а **эмбеддинги не обязательны**. Протокол `Source`
(`reactifact/sources.py`) специально маленький, чтобы этот список рос
добавлением реализаций, а не изменением абстракции — прямой API, поиск по
ключевым словам и SQL-источники в роадмапе, но ещё не реализованы (см.
[roadmap](../roadmap.md#next)); не рассчитывайте на них, пока не появятся.
Источники живут в `Context.resources.sources`.

`Source` отвечает на вопрос *как искать во время запроса*. Чтобы построить и
инкрементально обновлять индекс по документам, используйте
[`reactifact.knowledge`](knowledge.md) и его ingestion-`Connector`;
`IndexSource` превращает knowledge-индекс обратно в обычный `Source`. Это же
встроенный путь для векторного поиска: `EmbeddingSource` в core больше нет —
есть опциональный `KnowledgePipeline` + `IndexSource` (или свой `Source`).

```python
from reactifact import Context, RuntimeResources
from reactifact.sources import CSVSource, FileSystemSource, WebSource

ctx = Context(
    resources=RuntimeResources(
        sources={
            "docs": FileSystemSource("./docs"),                 # по ключевым словам по умолчанию
            "catalog": CSVSource("data/"),                      # каталог с .csv-файлами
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

## Три встроенных источника

| Источник | Назначение | Примечания |
| --- | --- | --- |
| `FileSystemSource` | поиск по ключевым словам по локальным файлам | `scorer` опционален; по умолчанию — пересечение слов |
| `CSVSource` | запрос к каталогу/таблице, возвращает структурированные строки | детерминированно, без эмбеддингов |
| `WebSource` | живой веб: поиск + **ленивое** разрешение страниц | тянет *обещанные* документы по требованию |

## Ленивая материализация

`WebSource` (и удалённые источники вообще) возвращают *ссылки*, а не содержимое.
Разрешение документа — явное и ленивое: демо research тянет только те страницы,
которые решило использовать, и связывает полученный документ с референсом:

```text
SourceRef --materialized_from--> TypedDoc
```

Рецепт [`add_materialize_doc`](recipes.md) кодирует ровно этот поток.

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