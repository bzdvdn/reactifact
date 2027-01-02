# Рецепты

`reactifact.recipes` — переиспользуемые строительные блоки, кодифицирующие паттерны,
которые повторяются во всех демо. Импорт `reactifact.recipes` не тянет лишних
зависимостей — всё построено на ядре.

## `llm_step` — типизированный агент на один вызов

`llm_step` монтирует typed Flow-ноду: входной порт → `structured_llm` → выходной
порт. У неё нет собственного контекста и `.ask()`; контракты, трейсы, бюджеты,
replay и provenance приходят из обычного runtime:

```python
from pydantic import BaseModel
from reactifact import Flow, RunConfig, RuntimeResources
from reactifact.recipes import llm_step

class Question(BaseModel):
    text: str

class Answer(BaseModel):
    text: str

flow = Flow("qa")
question = flow.input(Question)
answer = llm_step(
    flow,
    source=question,
    output=Answer,
    system="Answer in one short sentence.",
    prompt=lambda q: q.text,      # по умолчанию data.text
    name="answer",
)
flow.output(answer)
app = flow.compile(
    config=RunConfig(resources=RuntimeResources.from_env()),
)
result = app.run(Question(text="What are the three states of water?"))
print(result.latest(Answer).data.text)
```

Выход получает стабильный id (`answer:<source-id>` из имени модели), ссылку
`derived_from` на вход (отключается `provenance=None`) и возвращает `None`, если
провайдера нет или ответ не распарсен. Для инструментов используйте
`create_tool_agent(flow, source=..., output=..., tools=..., finish=...)`;
`llm_step` — небольшой рецепт одного structured-вызова. При `hitl=True`
передайте `approval_schema=Model`, чтобы прикрепить типизированную форму к
вопросам одобрения деструктивных инструментов (в типизированном ответе нужно
булево поле `approved`). Передайте `tool_policy=DefaultToolPolicy()` (или свою
`ToolPolicy`) вместе с `hitl=True`, чтобы связать решения политики с HITL-гейтом:
`"approve"` становится вопросом одобрения с metadata политики в `notes`,
`"deny"` — заблокированным observation, а `"allow"` выполняет вызов.

## `find` / `find_all` — поиск типизированных артефактов в `inputs`

Если агент объявляет больше одного типа в `consumes`, шаг получает плоский
`list[Artifact[Any]]`; выбрать «тот самый Question» или «все Evidence» —
почти в каждом шаге одна и та же строка
`next((a for a in inputs if isinstance(a.data, X)), None)`. `find`/`find_all` —
типизированная замена в одну строку:

```python
from reactifact.recipes import find, find_all

question = find(inputs, Question)          # Artifact[Question] | None
evidence = find_all(inputs, Evidence)       # list[Artifact[Evidence]]
```

## `add_search_sources` / `search_sources` — typed-поиск

`search_sources` — чистая часть: рассылает запрос и возвращает
ранжированные refs, не трогая эффект-слот. `add_search_sources` монтирует
typed Flow-ноду: она просыпается на source-артефакт, запускает чистый поиск и
создаёт каждый ref как **идемпотентный** `SourceRef`-артефакт
(`id=f"ref:{stable_id}:{owner}"`):

```python
from reactifact import Flow
from reactifact.recipes import add_search_sources

flow = Flow("rag")
question = flow.input(Question)
refs = add_search_sources(
    flow,
    source=question,             # query по умолчанию data.text, owner — artifact.id
    query=lambda artifact: artifact.data.text,
    owner_id=lambda artifact: artifact.id,
    limit=5,
    name="search",
)  # Port[SourceRef]: по одному ref-артефакту на попадание
```

`query`, `owner_id`, `query_id` и `extra_metadata` могут быть значениями или
callable, получающими исходный `Artifact`. Нода опрашивает все источники из
`context.resources.sources`, сортирует по скору, оставляет `limit` лучших и
проставляет `owner_id`/`query_id`. Хуки `on_start`/`on_count` получают прогресс.

Чистый helper остаётся доступным, если вы сами создаёте артефакты в
кастомной Flow-ноде:

```python
from reactifact.recipes import search_sources, source_ref_id

refs = await search_sources(context, query, owner_id=query_id, limit=5)
return [Artifact(ref, id=source_ref_id(ref, query_id)) for ref in refs]
```

Идемпотентность важна: поиск выполняется один раз за ход (свой маркер), но может
*повториться* при ретраях — те же id пересоздаются без дублей.

## `add_materialize_doc` — ленивое разрешение ссылок

```python
from reactifact import Flow
from reactifact.recipes import add_materialize_doc

flow = Flow("rag")
ref = flow.input(SourceRef)
docs = add_materialize_doc(
    flow,
    source=ref,
    doc_type=TypedDoc,
    text_field="content",
    field_map={"path": "locator"},
)  # Port[TypedDoc]
```

Короткая форма собирает документ из `doc_type=`: `text_field` получает
содержимое, остальные поля заполняются из ref (`locator`, `source_id`, `title`,
`query_id`, `score`, `metadata`). Для полного контроля остаётся фабрика:

```python
docs = add_materialize_doc(
    flow,
    source=ref,
    doc_type=TypedDoc,
    doc_factory=lambda _ctx, ref, content: TypedDoc(
        query_id=ref.data.query_id,
        path=ref.data.locator,
        content=content,
    ),
    relation="resolved_from",
)
```

`add_materialize_doc` просыпается на ``Artifact[SourceRef]``-порте, создаёт
документ под стабильным id `resolved:{ref_id}` и связывает его настроенным
отношением. Уже разрешённый документ переиспользуется с `refresh=False` (по
умолчанию перечитывается); отсутствие источника или сбой не роняют поток — они
вызывают `on_error(ref, exc)` и возвращают `None`.

Источники возвращают *ссылки*, а не содержимое, поэтому документы достаются
**лениво, только когда нужны** — правило в демо research: «разрешить страницу
только после того, как модель оценила её релевантной».

Созданный документ связывается назад:
`TypedDoc ──resolved_from──► SourceRef`, так что обход провенанса
`Answer → Claim → Evidence → Doc → SourceRef` остаётся полным.

Передайте `capture=True` (и при необходимости `extractor=ExtractorIdentity(...)`), чтобы зафиксировать и слой извлечения: нода также создаёт артефакт
`SourceCapture` (`capture:resolved:{ref_id}`) с digest сырых данных, identity
extractor'а и статусом, связывая
`doc --extracted_from--> capture --materialized_from--> SourceRef`. Сбой
создаёт `failed`-capture, а не только вызывает `on_error`. См. [Sources](sources.md).

## `add_status_transition` — детерминированные жизненные циклы

Машина статусов моделирует «артефакт, который движется по состояниям» (ход
research: `researching → answerable → answered`). Переход — **чистая функция
текущего состояния**:

```python
from reactifact import Flow
from reactifact.recipes import StatusState, add_status_transition

flow = Flow("research")
turn = flow.input(ResearchTurn)


def next_status(state: StatusState[ResearchTurn]) -> str | None:
    if state.any(Answer):
        return "answered"
    return None


add_status_transition(
    flow,
    source=turn.changed,
    next_status=next_status,
    terminal={"answered", "insufficient"},
    on_transition=lambda context, key, old, new: context.announce(
        f"Research status: {old} → {new}", kind="status", query_id=key
    ),
    name="status",
)
```

`add_status_transition` монтирует одну typed Flow-ноду и возвращает порт цели.
Механика:

- `next_status(state)` получает типизированный `StatusState[StatusT]`: цель плюс
  входы, отфильтрованные по owner-ключу. `state.status`, `state.all(T)`,
  `state.any(T)` и `state.latest(T)` заменяют ручную фильтрацию
  `list_artifacts(T)` + `query_id == key`.
- Owner-ключ по умолчанию берётся из `query_id_field` (`"query_id"`) или id
  артефакта; цель выбирается последняя по `updated_at`; terminal-статусы
  останавливают машину.
- `None` или тот же статус — no-op; иначе нода возвращает оптимистичный
  `Updated` цели.
- `on_transition(context, key, old_status, new_status)` вызывается до обновления.

Логику verify вынесите в другую ноду, реагирующую на смену статуса.

## `add_turn_context` — один контекст разговора на ход

`Transcript` рендерит окно, но требует `Context`; `add_turn_context` превращает
типичную форму чата в typed Flow-ноду: текущий запрос, предыдущий запрос,
ограниченная история, rolling digest и флаг follow-up. Нижестоящие ноды читают
`TurnContext` и не пересобирают разговор сами.

```python
from reactifact import Flow
from reactifact.recipes.conversation import TurnContext, TurnFacts, add_turn_context

flow = Flow("chat")
user = flow.input(UserQuery)


def build_dialogue(facts: TurnFacts) -> DialogueContext:
    return DialogueContext(
        query_id=facts.trigger.id,
        history="\n".join(m.text for m in facts.history),
        prior_question=facts.previous_query or "",
        prior_answer=(
            facts.previous_answer.data.text
            if facts.previous_answer is not None
            else ""
        ),
    )


turn_context = add_turn_context(
    flow,
    source=user,
    user_type=UserQuery,
    assistant_type=Answer,
    digest_type=Digest,             # опционально; читает digest_id="digest"
    artifact_type=DialogueContext,  # кастомная цель build
    window=12,
    ensure=True,                    # идемпотентность за ход
    follow_up=my_follow_up,         # опционально; детерминированный дефолт
    build=build_dialogue,           # TurnFacts -> ваш артефакт
    name="turn_context",
)
```

Нода создаёт `TurnContext` (или `artifact_type=`) с id `turn:{trigger.id}`;
`history` ограничена текущим trigger'ом и сохраняет `turn`/`session_id`.
`TurnFacts` содержит trigger, текущий/предыдущий запрос, предыдущие
artifact/answer, историю, digest и follow-up. `ensure=True` делает повтор no-op.

## `add_window_summarizer` — периодические чекпоинты диалога (§27, §37)

Долгоживущая память чата — это просто состояние: артефакты-сообщения
накапливаются, а саммарайзер сжимает недавнее окно каждые N сообщений в
артефакт-чекпоинт. Builder монтирует typed Flow-ноду, которая владеет
размером окна, периодичностью и идемпотентностью; домен владеет тем, *как*
суммировать и *как выглядит* артефакт саммари:

```python
from reactifact import Flow
from reactifact.recipes import add_window_summarizer, llm_summarizer


class Summary(BaseModel):
    round: int
    text: str


def build_summary(round_no: int, text: str) -> Summary:
    return Summary(round=round_no, text=text)


flow = Flow("chat")
message = flow.input(Msg)
summary = add_window_summarizer(
    flow,
    source=message,
    artifact_type=Summary,
    summarize=llm_summarizer("Condense the recent conversation into a short memory note."),
    build=build_summary,
    window=8,   # сообщений в одном саммари
    every=4,    # новый чекпоинт каждые N сообщений
    name="chat",
)
```

- `summarize(resources, history) -> str | None` — ваш callback (или
  `llm_summarizer(system=...)`, тонкая обёртка над `llm_reply`); `None`
  включает `fallback` рецепта (по умолчанию — усечённая история, без падения).
- `build(round_no, text) -> Summary` — форму артефакта саммари задаёте вы;
  рецепт не угадывает имена полей.
- Id саммари выводится из количества сообщений (`summary:{round}` по
  умолчанию), поэтому повторный запуск не создаёт дубль. Пакетное создание
  поддерживается: последний завершённый round создаётся даже при нескольких
  сообщениях в одной генерации.
- `render`/`order_key`/`id_of` переопределяются, если дефолты (рендер
  role/text, порядок по `created_at`) не подходят.
- Передайте несколько source-портов (`source=[question, answer]`), чтобы один
  чекпоинт покрывал разнородный тред.

**Не сочетайте с `add_window_pruner`.** Периодичность чекпоинтов зависит от
количества сообщений, а прунинг останавливает его рост, и следующий чекпоинт
не наступит. Используйте `add_rolling_digest_summarizer`, если сырое окно
должно быть ограничено и суммаризировано, или `add_window_pruner` отдельно,
если нужен только ограниченный сырой транскрипт:

```python
from reactifact.recipes import add_window_pruner

flow = Flow("prune")
message = flow.input(Msg)
add_window_pruner(flow, source=message, keep=8)
```

`add_window_pruner` полезен и сам по себе и принимает один source-порт или
последовательность портов.

`provenance=` передаётся в Flow-ноду; с `provenance=DERIVED_FROM` созданное
саммари связывается с сообщением, которое разбудило ноду.

Запускаемые примеры смотрите в `tests/test_recipes_memory.py`.

## `add_rolling_digest_summarizer` — одно растущее саммари вместо чекпоинтов (§27, §37)

`add_window_summarizer` хранит снапшот каждого раунда; некоторым приложениям
нужна одна заметка памяти, которая постоянно накапливается, а сырой хвост
остаётся небольшим. `add_rolling_digest_summarizer` — это другая форма: после
превышения `trigger` сообщений всё старше `window` сворачивается в один
digest-артефакт (каждое сворачивание переписывает digest из *предыдущего*
текста плюс свежие устаревшие сообщения) и удаляет свёрнутые сообщения сам:

```python
from reactifact import Flow
from reactifact.recipes import add_rolling_digest_summarizer, llm_digest_summarizer


class Digest(BaseModel):
    text: str


def build_digest(text: str) -> Digest:
    return Digest(text=text)


flow = Flow("chat")
message = flow.input(Msg)
digest = add_rolling_digest_summarizer(
    flow,
    source=message,
    artifact_type=Digest,
    summarize=llm_digest_summarizer("Fold the new messages into the running memory note."),
    build=build_digest,
    window=8,    # сырых сообщений остаётся
    trigger=12,  # сворачивать после превышения длины
    name="chat",
)
```

- Передайте один source-порт или последовательность (`source=[question, answer]`),
  например `[Question, FinalResponse]`, когда диалог состоит из двух типов
  артефактов. Они объединяются и сортируются по `order_key` до расчёта
  window/trigger.
- `summarize(resources, previous_digest_text, stale_artifacts) -> str | None`
  получает устаревшие артефакты сырым списком, *не* готовым текстом. Это
  важно, когда у вас свой prompt builder или типы сообщений не сводятся к
  одному `role`/`text`: сделайте рендер внутри `summarize`.
  `llm_digest_summarizer(system=...)` — опциональный дефолт для простого
  text-in/text-out промпта: он рендерит строки `role: text` (свой `render=`)
  и разделяет предыдущий digest и новую историю на две секции user-хода.
  `None` из любого пути включает `fallback`, который по умолчанию дописывает
  усечённую историю к предыдущему digest, а не теряет её.
- `build(text) -> Digest` — форму digest-артефакта задаёте вы; `digest_text`
  — парный reader (по умолчанию `artifact.data.text`), если у формы нет
  поля `text`.
- Digest живёт под одним стабильным id (`digest` по умолчанию, `digest_id`) —
  каждое сворачивание обновляет его на месте, а не создаёт новый артефакт.
- Не сочетайте с `add_window_pruner`: прунинг удаляет без сворачивания и
  теряет содержимое, которое рецепт должен сжать. Он сам управляет сырым
  окном.
- `provenance=` передаётся в Flow-ноду; с `provenance=DERIVED_FROM`
  обновлённый digest связывается (`derived_from`) с сообщением, запустившим
  сворачивание.

### `llm_digest_summarizer` и `ChatMemory.from_transcript`

`llm_digest_summarizer` закрывает весь цикл «свернуть старые реплики в
дайджест», включая fallback:

```python
from reactifact.recipes.conversation import MessageSpec, Transcript
from reactifact.recipes.memory import llm_digest_summarizer

transcript = Transcript([
    MessageSpec(UserQuery, "user"),
    MessageSpec(Answer, "assistant"),
])

summarize = llm_digest_summarizer(
    SUMMARY_SYSTEM,
    user=SUMMARY_USER,             # PromptTemplate с {previous}/{history}
    render=transcript.render,      # типизированные role-строки
    schema=AnswerBody,             # структурный вызов; без него — plain text
    max_fallback_chars=4000,
    attempts=1,
    temperature=0.2,
    max_tokens=800,
)
memory = ChatMemory.from_transcript(
    transcript,
    keep=settings.chat_memory_keep,
    summarize=summarize,
    summary_type=ConversationDigest,
    compact_commits=settings.chat_memory_commits,
)
```

Колбэк возвращает предыдущий дайджест, если новой истории нет, не вызывает
LLM при `resources.llm is None`, и откатывается на
`previous + "\n" + history` (обрезанный), если провайдер бросил исключение,
вернул `None` или пустой текст. `fallback=` переопределяет это поведение.

### Token-aware компакция

Токенные бюджеты дополняют счётные memory-рецепты, когда разговор должен
влезть в контекстное окно провайдера. `add_token_budget_compactor` измеряет
предыдущий digest плюс все собранные сообщения через `TokenCounter` (по
умолчанию `HeuristicTokenCounter`, ~3.5 символа/токен) и сворачивает старые
сообщения в digest только когда суммарная оценка превышает `max_tokens`;
последние `keep_recent` сообщений остаются сырыми (минимум одно сохраняется
всегда — `max_tokens` мягкий предел):

```python
from reactifact.flow import Flow
from reactifact.recipes import add_token_budget_compactor

flow = Flow("chat")
message = flow.input(Msg)
add_token_budget_compactor(
    flow,
    source=message,
    artifact_type=Digest,
    max_tokens=2_000,
    keep_recent=2,
    summarize=summarize,     # (resources, previous, stale) -> str | None
    build=Digest,            # или build=lambda text: Digest(text=text)
    name="memory",
)
```

- `ChatMemory(max_tokens=2_000, summarize=..., summary_type=Digest)` включает
  этот компактор вместо счётного rolling digest; `keep` задаёт минимум
  последних сырых сообщений (по умолчанию 1); `token_counter=` подключает
  реальный токенизатор.
- `TokenBudgetHistoryCompactor(max_tokens=..., token_counter=..., summarize=,
  keep_recent=1)` — аналог для транскрипта `ToolLoop`: он сохраняет последние
  группы сообщений (assistant с `tool_calls` остаётся вместе со своими tool-
  ответами), а старые заменяет одним ограниченным summary-сообщением.
  Передайте `ToolLoop(history_max_tokens=2_500, history_token_counter=...,
  history_keep_recent=1, history_summarize=...)`, чтобы подключить его к
  базовому hook'у `compact_history` без подкласса; оценки помогают проверить
  `history_tokens`, `message_tokens` и `truncate_to_tokens`.
- `ObservationStoreCompactor(store, keep_recent=..., max_tokens=...)` добавляет
  токенный лимит на inline-окно последних tool-наблюдений (самое новое всё
  равно остаётся inline, более старые сворачиваются в `obs://<id>`).
- `reactifact.token_counters` даёт provider-aware реализации `TokenCounter`
  для `token_counter=`: `TiktokenTokenCounter` (опциональный
  `pip install tiktoken`; ленивый encoder + кэш), `AnthropicTokenCounter`
  (`/v1/messages/count_tokens`), `GeminiTokenCounter`
  (`models/{model}:countTokens`), общий `HttpTokenCounter` и
  `CachingTokenCounter` для мемоизации любого счётчика по sha256. Endpoint-
  адаптеры синхронные, по умолчанию кэшируют (`cache_entries=`) и бросают
  `TokenCountError`, если явно не передан `fallback=` счётчик.

## Ветвление через union-возвраты

В typed Flow ветвление задаётся нодой, возвращающей union; каждый вариант
становится case-портом через `node.case(Model)`:

```python
from reactifact import Flow

flow = Flow("research")
turn = flow.input(ResearchTurn)


def route(turn: ResearchTurn) -> MetaAnswer | RagAnswer:
    return RagAnswer(query_id=turn.query_id) if turn.domain == "rag" else MetaAnswer()


routed = flow.node(route, inputs={"turn": turn}, name="route")
meta = flow.node(meta_handler, inputs={"answer": routed.case(MetaAnswer)}, name="meta")
rag = flow.node(rag_handler, inputs={"answer": routed.case(RagAnswer)}, name="rag")
flow.output(meta).output(rag)
```

Просыпается только порт фактически созданного варианта. Для маршрутизации по
строке/полю с детерминированным fallback используйте
`add_router(flow, Router(), source=...)`, для коррелированного fan-in —
`flow.join(...)` или `flow.any_of(...)`.

Несколько producer'ов одного типа артефакта в реактивном графе нормальны.

## `add_seed_request` — превратить текущий request в артефакт

Web-слой передаёт per-request данные через `Runtime.arun(request=...)`; этот
рецепт записывает типизированное значение как обычный артефакт со стабильным id:

```python
from reactifact import Flow
from reactifact.recipes import add_seed_request

flow = Flow("seed")
query = flow.input(UserQuery)
seed = add_seed_request(
    flow,
    source=query,
    identity_type=UserContext,
    request_key="user",       # request["user"], если это уже UserContext
    id="user_context",        # или ArtifactKey / callable
    name="seed",
)
```

Для полного контроля передайте `build=build_user_context` (`(query, request) ->
UserContext | None`) вместо `request_key`; `build` и `request_key` взаимоисключимы.
`id` принимает строку, `ArtifactKey` (вызывается с `query.id`) или callable
`(query) -> str`.

## `add_scoped_cleanup` — удалить scratch хода по scope

`add_scoped_cleanup` реагирует на порт терминального артефакта и удаляет scratch
артефакты с тем же значением корреляции (`query_id` по умолчанию), не трогая
другие ходы.

```python
from reactifact import Flow
from reactifact.recipes import add_scoped_cleanup

flow = Flow("cleanup")
terminal = flow.input(Answer)
add_scoped_cleanup(
    flow,
    source=terminal.created,
    scratch_types=(DialogueContext, TurnIntent, ResearchTurn, Evidence),
    scope="query_id",          # поле, Scope(...) или callable
    name="cleanup",
)
```

Возвращает `Deleted(...)`, поэтому контракты честно заявляют `deletes=(...)` и не
приписывают cleanup создание `Answer`. `scope` обязателен; явный `None` — только
для намеренного глобального cleanup. Для id-производных scratch есть
`add_ephemeral_cleanup` и `add_prefixed_cleanup`.

## `add_keyed_cleanup` — удалить scratch хода по `ArtifactKey` id

Когда артефакты используют стабильные `ArtifactKey` id, cleanup может адресовать
их напрямую вместо сканирования по типу:

```python
from reactifact import ArtifactKey, Flow
from reactifact.recipes.cleanup import add_keyed_cleanup

AnswerKey = ArtifactKey(Answer, prefix="answer", field="query_id")
IntentKey = ArtifactKey(TurnIntent, prefix="intent", field="query_id")
ContextKey = ArtifactKey(DialogueContext, prefix="context", field="query_id")

flow = Flow("cleanup")
terminal = flow.input(Answer)
add_keyed_cleanup(
    flow,
    source=terminal.created,
    scratch_keys=[IntentKey, ContextKey],
    name="cleanup",
)
```

Ключи должны разделять корреляционное поле терминала (`query_id`) или быть
singleton-ключами. Cleanup возвращает `Deleted(...)` — контракты остаются честными.

## `add_cleanup_plan` — scoped и keyed cleanup одной нодой

Когда у хода есть и scratch-артефакты с произвольными id, и артефакты со
стабильными ключами, `add_cleanup_plan` объединяет оба вида без конкурирующих
cleanup-нод:

```python
from reactifact import ArtifactKey, Flow
from reactifact.recipes import add_cleanup_plan
from reactifact.tools.use import ToolAnswer

AnswerKey = ArtifactKey(Answer, prefix="answer", field="query_id")
ToolAnswerKey = ArtifactKey(ToolAnswer, prefix="tool_answer", field="query_id")

flow = Flow("cleanup")
terminal = flow.input(Answer)
add_cleanup_plan(
    flow,
    source=terminal.created,
    scoped=(Evidence, ResearchTurn),
    keyed=(ToolAnswerKey,),
    scope="query_id",
    name="cleanup",
)
```

Возвращает `Deleted(...)` для обоих списков за один проход на терминальный
артефакт. Отдельные scoped/keyed builders нужны, только если требуется один вид.

## `ToolLoop` — ограниченный цикл native tool-calling (§46, §47)

`reactifact.tools.native` намеренно даёт хелперы на один ход, а не цикл.
Когда цикл нужен — ограниченные раунды, параллельные вызовы, форсированный
финальный ответ, streaming-дельты, хуки и политики — канонический core-loop
это `ToolLoop` (`reactifact.tools.ToolLoop`, его использует и native `ToolUse`),
а не реактивный agent. Его можно наследовать и переопределять хуки или
использовать напрямую с no-op хуками по умолчанию. Старая функция
`run_tool_loop(...)` осталась в `reactifact.recipes` deprecated-обёрткой.

```python
from reactifact.tools import ToolLoop


class ResearchLoop(ToolLoop):
    async def on_tool_result(self, observation):
        await store.save(observation)

    async def guard_tool(self, tool, call):
        return "approval required" if tool.destructive else None

    def summarize_observation(self, observation):
        return f"{observation.name}: {observation.model_output[:500]}"


# внутри шага с `context: Context` и `effects: Effects`
loop = ResearchLoop(
    system="Ты исследовательский ассистент.",
    tools=[search_knowledge, read_source],
    mandatory="read_source",
    max_rounds=6,
    max_observation_chars=4_000,   # ограничить то, что уходит обратно в промпт
    redact_tool_outputs=True,      # применить resources.redactor к выводу тула
)
result = await loop.run(context, user=question)
effects.create(Answer(text=result.text))
```

`source` — `Context | RuntimeResources | LLMProvider | None` (те же источники,
что у `native_complete`); передайте его в конструктор или в `run(source, ...)`,
а `resources=` — если источник это провайдер или `None`. Per-run `user=`,
`messages=` и `resources=` перекрывают значения конструктора; состояние
раунда локально, поэтому одним loop можно пользоваться повторно и конкурентно.

- Переопределяемые хуки (у всех безопасные дефолты): `on_event`,
  `on_tool_result`, `guard_tool`, `compact_history`, `summarize_observation`,
  `fallback`, `redact_output`. Native `tool_calls` и DSML/XML textual fallback
  парсятся по умолчанию; битый JSON сразу даёт `BAD_ARGS`
  (`ToolCall.parse_error`).
- `stream=True` использует `native_stream` + `NativeStreamAccumulator`; дельты
  текста и tool calls эмитятся как типизированные `TextDelta` /
  `ToolCallDeltaEvent` через `on_event`, при этом раунд всё равно получает
  полный ответ.
- `guard_tool(tool, call)` возвращает причину блокировки вызова до выполнения
  (`TOOL_BLOCKED`).
- `tool_policy=` вычисляет декларативную `ToolPolicy` до `guard_tool`.
  `DefaultToolPolicy(...)` опирается на metadata `Tool` (`destructive`,
  `requires_approval`, `mutating`) и authorizer из `Context`; возвращает
  `ToolPolicyDecision(action="allow"|"deny"|"approve", reason=, code=,
  policy=)`. Заблокированные вызовы становятся `TOOL_BLOCKED`-наблюдениями
  (причина включает код, например `APPROVAL_REQUIRED: ...` или
  `FORBIDDEN: ...`), а каждое решение пишется как trace-decision `tool_policy`
  с action, code, tool, call id и round. `policy_guard(policy)` адаптирует тот
  же объект под `guard_tool`; свои политики реализуют
  `evaluate(tool, call, context)` sync или async. В HITL-потоках передайте
  политику в `ToolUseHITL(tool_policy=...)` или
  `create_tool_agent(..., hitl=True, tool_policy=...)`, чтобы `approve` создавал
  `PendingQuestion(kind=approve)`, а `deny` — заблокированное observation.
- `compact_history(history, observations, round_no)` вызывается после раунда
  и folding и может переписывать/сжимать историю (token-aware pruning или
  ссылки на внешний observation store). `history_max_tokens=` (с опциональными
  `history_token_counter=`, `history_keep_recent=`, `history_summarize=`)
  включает встроенный `TokenBudgetHistoryCompactor` в базовый hook.
- `tool_pacing=ToolPacing(max_concurrent=..., rate_limit=ToolRateLimit(...),
  per_tool_rate_limits={...}, circuit_breaker=CircuitBreakerPolicy(...))`
  ограничивает параллельные tool-вызовы, рейт-лимитит попытки и открывает
  per-tool circuit breaker; пока он открыт, вызов возвращает типизированное
  `CIRCUIT_OPEN`-observation (`ToolError(code="CIRCUIT_OPEN")`) без исполнения,
  а после `cooldown_seconds` разрешает одну half-open пробу.
- `on_tool_result(observation)` получает полный санитизированный
  `ToolObservation` (включая `result`/`data`) до усечения для промпта.
- `on_event(event: ToolLoopEvent)` получает типизированные события:
  `RoundStarted`, `RoundEnded`, `ToolCallsReady`, `TextDelta`,
  `ToolCallDeltaEvent`, `ReasoningDelta`, `ToolCallStarted`,
  `ToolResultReady`, `ObservationsFolded` и `FinalAnswer`; у каждого есть
  `kind`, типизированные поля, `to_payload()` (legacy dict) и `to_dict()`.
  События тулов содержат `round`, `call_id` и `target_tool` (реальный target
  для `invoke_tool`); `RoundEnded` — `finish_reason`, сырой текст и имена
  распарсенных тулов; `ReasoningDelta` несёт thinking провайдера отдельно от
  `TextDelta`; `FinalAnswer` — `stop_reason`/`budget_source`. Lifecycle-события
  также шлют `Context.announce`, когда источник это `Context`. Передайте
  `on_event=` в `run()` для per-run слушателя (sync/async) или потребляйте
  `async for event in loop.iter_events(...)`; hook подкласса всё равно идёт
  первым. `ToolUse(..., on_typed_event=...)` и
  `create_tool_agent(..., on_typed_event=...)` добавляют типизированный
  callback рядом с legacy `(name, payload)` `on_event`.
- `fallback(context, history, text)` обрабатывает textual tool markup, если
  вызовы не распарсились, а также в принудительном финальном ответе после
  `max_rounds`. Непустая строка без markup становится финальным текстом
  (`stop_reason="fallback"`); иначе markup отфильтровывается и `result.text=""`,
  сырой DSML/XML наружу не попадает.
- `Budget` хода соблюдается между раундами: `max_tool_calls` ограничивает
  выполнения, `max_seconds` и token/cost лимиты останавливают новые раунды.
  Явный `ToolLoop(max_tool_calls=...)` перекрывает `budget.max_tool_calls`;
  `0` не выполняет ни одного вызова. `final_answer_on_budget=False` возвращает
  `stop_reason="budget"` без лишнего вызова провайдера, `"last_text"` —
  возвращает `last_assistant_text` как `text` (по умолчанию `True` форсирует
  plain-text ответ). `ToolLoopResult.budget_source` показывает сработавший
  лимит (`tool_calls`, `seconds`, `tokens`, `cost`).
- `ToolLoopResult.stop_reason` — `completed`, `max_rounds`, `budget`,
  `provider_error` или `fallback`; `error` содержит детали отказа. Ошибки
  тулов типизированы: `ToolOutput.failed(ToolError(code=, message=,
  retryable=))` виден как `ToolObservation.error_info`, а
  `retry_tool_errors=True` повторяет только `retryable=True`
  (`tool_retry_attempts`/`tool_retry_delay` задают backoff; повторы считаются
  выполнениями для эффективного лимита `max_tool_calls`).
- Модельное представление наблюдений можно сжимать, не трогая полный
  результат: задайте `ToolOutput(llm_text=...)` или `llm_data=...`, либо
  переопределите `Tool.compact_for_model(data)` (или
  `@tool(compact_for_model=...)`). `ToolObservation.output`/`.data`/`.result`
  хранят полный результат, `ToolObservation.model_output` уходит в транскрипт
  (затем redaction и лимит). `max_observation_chars` на самом tool перекрывает
  значение цикла.
- `keep_recent_observations=N` оставляет последние N полных tool-сообщений, а
  более старые сворачивает в краткие сводки (`summarize_observation` меняет
  сводку), эмитит событие и trace-decision `observations_folded`, при этом
  `result.observations` сохраняет все полные наблюдения.
- `deferred_tool_groups=[DeferredToolGroup(...)]` добавляет встроенный
  `load_tools`: имена групп видны в описании, схемы подгружаются по запросу.
  `load_tools(group_id, tool_names=[...])` активирует только запрошенные
  инструменты (загруженные, но не запрошенные остаются в кэше); без
  `tool_names` загружается вся группа, `[]` не активирует ничего. Те же
  группы работают в native `ToolUse`.
- `ToolCatalog(tools=..., groups=..., ranker=..., resolver=...)` добавляет
  полноценный ленивый каталог со встроенными `search_tools` и `invoke_tool`.
  `invoke_tool(name, arguments)` находит активные/загруженные/ленивые/из
  `resolver` инструменты, валидирует аргументы по схеме target'а и запускает
  его штатным путём trace/budget/retry/compaction; наблюдения и события
  показывают реальное имя target-инструмента. `tool_selector=ctx ->
  ToolFilter(...)` выбирает видимые группы/теги/имена на каждом раунде,
  оставляя доменные правила маршрутизации в приложении.
- Metadata `Tool` управляет видимостью и планированием: `llm_visible=False` /
  `internal=True` скрывает executor; `parallel_safe=False` делает вызов
  эксклюзивным последовательным барьером; `concurrency_key` сериализует вызовы
  с одним ключом; `parallel=False` делает последовательным весь цикл.
- `run_tool_loop(...)` (в `reactifact.recipes`) deprecated и эмитит
  `DeprecationWarning`; он всё ещё принимает старые callback-kwargs и маппит
  их на хуки `ToolLoop`. Предпочтительно `ToolLoop(...).run(...)` из
  `reactifact.tools`.

Запускаемый доменный subclass — `guard_tool`, `summarize_observation`,
`on_tool_result`, streaming-события и явный `max_tool_calls` — лежит в
[`examples/tool_loop_policy.py`](https://github.com/bzdvdn/reactifact/blob/master/examples/tool_loop_policy.py).
MCP-инструменты из `reactifact.mcp` подключаются в тот же `tools=` как обычные
`Tool`.

```python
from reactifact.tools import DeferredToolGroup, ToolCatalog, ToolFilter, ToolLoop

catalog = ToolCatalog(
    tools=[doc_describe],
    groups=[
        DeferredToolGroup(
            group_id="edit",
            display_name="Edit",
            description="Инструменты редактирования модели",
            tool_names=["paint_elements"],
            loader=load_edit_tools,
            tags=("revit",),
        )
    ],
    ranker=my_ranker,
)

loop = ToolLoop(
    system="Используй search_tools/invoke_tool или load_tools по необходимости.",
    tools=[],
    catalog=catalog,
    tool_selector=lambda ctx: ToolFilter(groups={"edit"}) if ctx.round == 1 else None,
)
result = await loop.run(context, user=question)
```

### Продолжение цикла

`ToolLoopResult.messages` — полный транскрипт в формате OpenAI: assistant
`tool_calls` и соответствующие `tool`-сообщения. Продолжайте с него, не
переигрывая уже выполненные вызовы:

```python
loop = ToolLoop(tools=tools)
first = await loop.run(context, messages=messages)

if first.stop_reason == "max_rounds":
    second = await loop.run(
        context,
        messages=[
            *first.messages,
            {"role": "user", "content": "Сначала проверь Confluence."},
        ],
    )
```

Модель видит предыдущие результаты инструментов и не повторяет выполненные
вызовы. Id нормализуются на каждом цикле (и подхватываются из готового
транскрипта), поэтому провайдер без `tool_call.id` или с повторяющейся
текстовой разметкой не ломает историю.

### ObservationStore: полные результаты инструментов вне промпта

Большие выводы инструментов/MCP полезны для аудита и последующих чтений, но
дороги при подаче обратно в каждый раунд модели. `reactifact.recipes` даёт
небольшой опциональный рецепт поверх хуков `ToolLoop`:

```python
from reactifact.recipes import (
    InMemoryObservationStore,
    ObservationStoreCompactor,
    make_observation_read_tool,
)

store = InMemoryObservationStore()
compactor = ObservationStoreCompactor(store, keep_recent=1)

class StoredLoop(ToolLoop):
    async def compact_history(self, history, observations, round_no):
        await compactor(history, observations, round_no)

loop = StoredLoop(
    system="Исследуй внимательно и ответь.",
    tools=[*tools, make_observation_read_tool(store)],
)
```

- `ObservationStore` — минимальный структурный протокол с
  `put(observation) -> id` и `get(id) -> ToolObservation | None`; оба метода
  могут быть sync или async, поэтому подходит dict в памяти, JSON-файл, Redis
  или SQL-таблица.
- `InMemoryObservationStore` — эталонная реализация без настройки (не
  переживает перезапуск).
- `ObservationStoreCompactor(store, keep_recent=N, max_tokens=None)` сохраняет
  наблюдения и сворачивает старые tool-сообщения в `obs://<id> — <summary>`,
  оставляя последние `N` полными; с `max_tokens=` inline-окно дополнительно
  ограничивается оценкой токенов (`token_counter=`). Самое новое inline-
  сообщение остаётся всегда. `save_all=True` (по умолчанию) сохраняет все
  наблюдения заранее; `save_all=False` — только свёрнутые. Сводку меняют
  через `summarize_observation` или `summary=`.
- `make_observation_read_tool(store)` возвращает постраничный инструмент
  `read_observation` (`observation_id`, `offset`, `limit`) с метаданными
  `next_offset` и типизированной ошибкой `NOT_FOUND` для неизвестных id.

В ядро `ToolLoop` ничего из этого не зашито; собирайте через хуки (или
используйте собственные store/каталог).

## `keyword_score` / `stem_words` — детерминированный скоринг текста (§67)

Там, где эмбеддинги опциональны, покрытие по ключевым словам — нейтральный
фолбэк (английский чат `knowledge` и каталог `repair` используют именно его):

```python
from reactifact.recipes import EN_STOPWORDS, keyword_score, stem_words

keyword_score("How to set up authentication", "authentication")          # 1.0
keyword_score("Установка аутентификации", "аутентификацию", use_stems=True)  # 1.0
stem_words("Ремонт комнаты и kitchen")  # {"ремонт", "комнат", "kitchen"}
```

- Английские стоп-слова убираются с обеих сторон по умолчанию (`EN_STOPWORDS`).
- `use_stems=True` включает небольшой русский стеммер окончаний, поэтому
  «аутентификацию» совпадает с «аутентификация» без модели.

## Skills — инструкции, подгружаемые по ситуации (§67)

**Skill** — тот же формат, что у Claude Skills: markdown-файл с
фронтматтером `name`/`description` и телом процедурных инструкций. Это не
`Source` — `Source` извлекается, чтобы ответить фактами; skill загружается,
чтобы изменить *как именно* делается LLM-вызов текущего хода (правило,
формат), когда его описание совпадает с ситуацией:

```python
from reactifact.recipes import load_skills, match_skills

# --- один раз, при старте ---
skills = load_skills("skills/")   # каждый *.md-файл, разобранный по фронтматтеру

# --- на каждом ходу, только там, где применимо ---
situation = "reporting an answer backed by a number computed from structured storage"
for skill in match_skills(skills, situation):
    prompt += f"\n\nInstruction ({skill.name}): {skill.body}"
```

Файл skill:

```markdown
---
name: cost-reporting
description: How to report a number computed from structured storage. Use when the answer is backed by a deterministic calculation.
---
State the exact computed value explicitly, and say plainly it was computed,
not estimated — name the source and column it came from.
```

- `situation` — короткое описание происходящего, **написанное кодом**, не
  обязательно сырой вопрос пользователя: вызывающий код характеризует момент,
  так же как `description` самого skill характеризует, когда его применять.
  Это сохраняет триггер реактивным (§8): skill срабатывает из-за того, какое
  состояние существует (например, артефакт `Calculation`), а не потому что
  код разбирает формулировку пользователя.
- Сопоставление — `keyword_score` (детерминированно, без эмбеддингов) по
  `name + description`; возвращаются только совпадения не ниже `threshold`
  (по умолчанию `0.34`), не больше `limit` (по умолчанию `1`) — skill должен
  быть точным триггером, а не фолбэком, срабатывающим на каждом ходу.
- Это намеренно **не** новый core-примитив (§61): `body` подобранного skill —
  обычная строка, которую вы добавляете в промпт `structured_llm`/
  `llm_reply`. Skill `cost-reporting` из демо `knowledge`
  (`examples/knowledge/skills/`) — канонический пример — см. его
  [README](https://github.com/bzdvdn/reactifact/blob/master/examples/knowledge/README.md#skills--instructions-loaded-by-the-situation-not-the-graph)
  (на английском).
- **Границы**: здесь реализована инструкционная половина формата Claude
  Skills — frontmatter + процедурный markdown. Вторая половина — бандл
  исполняемых скриптов, которые skill может нести с собой и которые модель
  запускает — не реализована. Это осознанная граница, а не пробел для
  закрытия: выполнение кода skill'а самой моделью — это вопрос sandboxing и
  прав доступа, а детерминизм reactifact (§67) как раз про то, чтобы *не*
  отдавать раннтайму на исполнение непроверенный код. Если это нужно —
  оформите скрипт как `Tool` сами (§46): его можно достать из `body`
  совпавшего skill (назвать в инструкции) или использовать независимо.

## `add_plan_execute` — последовательный plan → execute → finish (§24, §42, §69)

Plan-and-Execute: план составляется один раз, шаги выполняются **по одному** —
каждый после результата предыдущего — затем финальный ответ собирается, когда
есть результат каждого шага. Рецепт владеет порядком, гейтингом, идемпотентным
повтором и детекцией завершения; хуки домена отвечают за три решения.

```python
from reactifact import Flow
from reactifact.recipes import PlanExecute, add_plan_execute


class MyPlan(PlanExecute[Goal, PlanStep, StepResult, FinalAnswer]):
    goal_type = Goal
    step_type = PlanStep
    result_type = StepResult
    final_type = FinalAnswer

    async def plan(self, context, goal) -> list[PlanStep]:
        ...  # упорядоченные шаги — index/goal проставляет рецепт

    async def execute_step(self, context, step, history) -> StepResult:
        ...  # history: результаты всех предыдущих шагов по порядку

    async def finish(self, context, goal, results) -> FinalAnswer:
        ...  # собрать результаты шагов по порядку


flow = Flow("plan-execute")
goal = flow.input(Goal)
final = add_plan_execute(flow, MyPlan(), source=goal, name="plan-execute")
flow.output(final)
```

Function-first работает так же:

```python
runner = PlanExecute.from_funcs(
    goal_type=Goal,
    step_type=PlanStep,
    result_type=StepResult,
    final_type=FinalAnswer,
    plan=plan,                    # sync или async
    execute_step=execute_step,
    finish=finish,
)
final = add_plan_execute(flow, runner, source=goal, name="plan-execute")
```

- `step_type`/`result_type` требуют `goal_field`/`index_field` (по умолчанию
  `"goal"`/`"index"`) со значениями по умолчанию; рецепт проставляет реальные
  значения при каждом создании.
- Поддерживает несколько целей одновременно в одном `Context` — шаги/результаты
  скоупятся по `goal_field`.
- Provenance: финальный артефакт связан `supported_by` → каждый результат шага.

Запускаемые случаи — в `tests/test_recipe_plan_execute.py`.

## `add_router` / `add_approval_gate` — классификация, затем подтверждение (§60, §67)

Два независимых builder'а с типизированными domain-конфигами:

- `add_router(flow, Router(), source=...)` — классифицирует запрос в один из
  фиксированных маршрутов идемпотентно, с детерминированным fallback, если
  классификатор недоступен или вернул значение вне `routes` (§67).
- `add_approval_gate(flow, ApprovalGate(), source=...)` — спрашивает у человека
  подтверждение отчёта перед финализацией (§60). Хранит историю approval-вопросов
  треда, чтобы отказ не плодил дубли. Использует `kind=QuestionKind.APPROVE` —
  общий словарь с approval destructive-инструментов и `Verify`.

```python
from reactifact import Flow
from reactifact.recipes import ApprovalGate, Router, add_approval_gate, add_router


class MyRouter(Router[Request, Task]):
    request_type = Request
    task_type = Task
    routes = ("budget", "timeline", "quality")

    async def classify(self, context, request) -> str | None:
        ...  # structured LLM decision или None для fallback

    def fallback_route(self, context, request) -> str:
        ...  # детерминированный keyword match и т.п.


class MyGate(ApprovalGate[SpecialistReport, FinalReply]):
    report_type = SpecialistReport
    final_type = FinalReply

    def approval_question(self, context, report) -> str: ...
    async def on_approve(self, context, report) -> FinalReply: ...
    async def on_reject(self, context, report, answer) -> FinalReply: ...


flow = Flow("supervisor")
request = flow.input(Request)
task = add_router(flow, MyRouter(), source=request, name="router")
report = flow.node(specialist, inputs={"task": task}, name="specialist")
final = add_approval_gate(flow, MyGate(), source=report, name="gate")
flow.output(final)
```

`Specialist` — реальная работа по маршруту — остаётся вашей typed Flow-нодой;
в «что делает маршрут» нет ничего универсального.

Запускаемые случаи — в `tests/test_recipe_supervisor.py`.

## `add_reflection_loop` — генерация → критика → перегенерация (§24, §42, §69)

Паттерн Reflection: draft, critique, rewrite до принятия или исчерпания раундов,
затем finalize. В отличие от `PlanExecute` (неизменяемые индексированные шаги),
рабочее состояние — *один изменяемый draft-артефакт на тему*, обновляемый на
месте каждый раунд.

```python
from reactifact import Flow
from reactifact.recipes import ReflectionLoop, add_reflection_loop


class MyLoop(ReflectionLoop[Topic, Draft, Review, Final]):
    topic_type = Topic
    draft_type = Draft
    review_type = Review
    final_type = Final
    accept_at = 0.8
    max_rounds = 2

    async def draft(self, context, topic) -> Draft: ...
    async def critique(self, context, draft) -> tuple[float, str]: ...  # (score, feedback)
    async def rewrite(self, context, draft, feedback) -> Draft: ...
    async def finish(self, context, draft) -> Final: ...


flow = Flow("reflection")
topic = flow.input(Topic)
final = add_reflection_loop(flow, MyLoop(), source=topic, name="flow")
flow.output(final)
```

Function-first работает так же:

```python
loop = ReflectionLoop.from_funcs(
    topic_type=Topic,
    draft_type=Draft,
    review_type=Review,
    final_type=Final,
    draft=draft,
    critique=critique,            # (score, feedback), sync или async
    rewrite=rewrite,
    finish=finish,
    accept_at=0.85,
)
final = add_reflection_loop(flow, loop, source=topic, name="flow")
```

- `draft_type` требует `topic_field`/`round_field`/`status_field` (по умолчанию
  `"topic"`/`"round"`/`"status"`); `review_type` тоже требует `topic_field`.
  Задайте этим полям значения по умолчанию; рецепт проставит реальные значения
  при создании/обновлении.
- Ограничение раундов (`max_rounds`) и порог принятия (`accept_at`) принадлежат
  рецепту — не разбрасывайте `if round + 1 > MAX_ROUNDS` по нодам.
- Поддерживает несколько тем одновременно в одном `Context`.

Запускаемые случаи — в `tests/test_recipe_reflection.py`.

## `changed_fields` / `earliest_stage` / `downstream_fields` — «изменить → пересобрать»

Длинные многоэтапные потоки иногда должны *откатываться*: пользователь правит
факт, пайплайн пересобирается с самой ранней затронутой стадии и очищает всё
ниже по потоку. Хелперы общие; ваш — это карта `field_stages` и порядок стадий
(одобрение в `repair` — канонический пример):

```python
from reactifact.recipes import changed_fields, downstream_fields, earliest_stage

field_stages = {"room": "collect", "style": "design_choice",
                "area": "plan", "budget": "estimate"}
order = ("collect", "design_choice", "plan", "estimate")

changed = changed_fields(old_info, new_info)          # {"style", "budget"}
target = earliest_stage(changed, field_stages=field_stages, order=order)
reset = downstream_fields(target, field_stages=field_stages, order=order)
```

`changed_fields` игнорирует поля, которые в новом состоянии остались `None`
(модель не знала); `earliest_stage` возвращает `None`, если ничего не изменилось;
`downstream_fields` включает саму цель (всё на этой стадии и позже сбрасывается,
выше по потоку — сохраняется).

## `EffectLedger` — хелперы бизнес-ключевого ledger'а эффектов

Внешним побочным эффектам вроде возвратов нужна idempotency-идентичность,
принадлежащая бизнес-объекту (`order_id`), а не question id или версии политики.
`EffectLedger` — небольшая SQLite-референс-реализация с `POSTGRES_LEDGER_DDL`,
документирующим форму для PostgreSQL:

```python
from reactifact.recipes import EffectLedger

with EffectLedger("effects.db") as ledger:
    intent, created = ledger.reserve_intent(
        "ORD-1042", kind="refund", payload={"currency": "USD"}
    )
    # intent.idempotency_key == "refund:ORD-1042"; записывается до вызова
    attempt = ledger.start_attempt("ORD-1042")
    ledger.finish_attempt(attempt.attempt_id, status="succeeded")
    ledger.settle_intent("ORD-1042", status="succeeded")
```

- Один неизменяемый intent на `(order_id, kind)`; попытки (attempts) живут в
  отдельном логе и никогда не определяют идентичность. Повторные резервации
  возвращают существующую строку.
- Блокируйте бизнес-ключ до чтения/завершения (`BEGIN IMMEDIATE` здесь;
  `pg_advisory_xact_lock` в DDL) с коротким retryable timeout блокировки.
- `finish_attempt(attempt_id, status="succeeded" | "failed" | "unknown",
  error=..., receipt=...)` записывает исход попытки и сохраняет опциональный
  receipt провайдера. `unknown` attempt оставляет intent `pending` для явного
  retry или `reconcile_pending`; исходный `idempotency_key` не переписывается.
- `reconcile_pending(resolver)` детерминированно завершает pending-строки по
  бизнес-id; неразрешённые строки (`"keep"`) остаются pending.
- `prune(max_age_days=..., dry_run=True, protected_keys=...)` использует время БД
  и независим от retention трейсов: pending/open-строки и защищённые ключи
  отклоняются, каждый запуск ограничен `min(absolute_limit, fraction * total)`,
  а отчёт содержит cutoff, DB now и digest множества к удалению.
- Компенсация — это явное новое состояние/запись, а не retroactive undo.

Для парка воркеров установите optional-extra `pg` и используйте
`PostgresEffectLedger(dsn, schema="reactifact")` (тот же синхронный API;
`schema=None` оставляет legacy-таблицы search_path). Он создаёт таблицы в
схеме `reactifact` по умолчанию, ставит transaction-local `lock_timeout` и
`pg_advisory_xact_lock(hashtext('kind:order_id'))` вокруг изменений intent'ов
и лениво импортирует psycopg (`pip install "reactifact[pg]"`):

```python
# not-run: illustrative
from reactifact.recipes import PostgresEffectLedger

with PostgresEffectLedger("postgresql://app@db/reactifact") as ledger:
    intent, created = ledger.reserve_intent("ORD-1042")
    attempt = ledger.start_attempt("ORD-1042")
    ledger.finish_attempt(attempt.attempt_id, status="succeeded")
    ledger.settle_intent("ORD-1042", status="succeeded")
```

Хелперы миграций: `POSTGRES_LEDGER_MIGRATIONS` — упорядоченный tuple
`LedgerMigration(version, statements)`;
`apply_postgres_ledger_migrations(cursor, schema="reactifact")` проверяет/создаёт
схему, идемпотентно подхватывает pre-release таблицы из `POSTGRES_LEDGER_DDL`,
применяет недостающие миграции (включая `0002_attempt_outcomes` для
`receipt_json`) и записывает их версии в `effect_ledger_migrations` (commit
делает вызывающий).
`PostgresEffectLedger.apply_migrations()` запускает это на соединении ledger'а.
`postgres_ledger_ddl(schema="reactifact")` возвращает DDL, отквалифицированный
для схемы (или исходный `POSTGRES_LEDGER_DDL` при `schema=None`) для внешних
migration-инструментов.

Запускаемые случаи — в `tests/test_effect_ledger.py` и
`tests/test_effect_ledger_postgres.py`.

## `LedgerOutboxDispatcher` — outbox + бизнес-ключевой ledger

Core-outbox уже replay/retry-safe внутри одного `Context`; ledger — его
**важный, но опциональный** продакшн-компаньон для бизнес-критичных эффектов
(возвраты, платежи). `LedgerOutboxDispatcher` оборачивает обычный outbox
dispatcher и записывает каждое действие в `EffectLedger` или
`PostgresEffectLedger`: резервирует intent по бизнес-ключу, начинает attempt,
выполняет внешний вызов и завершает attempt/intent со статусом `succeeded`.
Вызовы ledger идут через `asyncio.to_thread`, чтобы синхронный psycopg-ledger
не блокировал event loop.

```python
# not-run: illustrative
from reactifact import Artifact, Context, PendingAction
from reactifact.recipes import EffectLedger, LedgerOutboxDispatcher


async def execute(context: Context, action: Artifact[PendingAction]) -> None:
    await provider.refund(
        order_id=str(action.data.payload["order_id"]),
        amount=str(action.data.payload["amount"]),
        idempotency_key=action.data.idempotency_key,
    )


with EffectLedger("effects.db") as ledger:
    dispatcher = LedgerOutboxDispatcher(ledger, execute)
    runtime = app.runtime(context, dispatcher=dispatcher)
```

- Бизнес-ключ по умолчанию берётся из `payload["order_id"]`, kind ledger'а —
  из `action.data.kind`; передайте `order_id_of=` / `kind_of=` для своего
  payload. Outbox-овый `idempotency_key` сохраняется в ledger-intent и
  передаётся во внешний вызов без изменений. `execute` может быть sync или
  async.
- Обычный возврат или `DispatchOutcome.delivered(receipt=...)` завершает intent
  как `succeeded` и сохраняет receipt в attempt. `DispatchOutcome.failed(...)`
  записывает `failed` attempt, возвращает failed-исход в runtime (он помечает
  `PendingAction` как `failed`) и **оставляет intent pending** для явного
  `retry_action` или `reconcile_pending`.
- `DispatchOutcome.unknown(...)` записывает `unknown` attempt с receipt и
  оставляет intent `pending`; неклассифицированное исключение тоже пишется как
  `unknown` attempt и пробрасывается дальше (runtime помечает `PendingAction`
  как `unknown`). Core не ретраит `unknown` автоматически; приложение
  reconcile'ит его и вызывает `context.resolve_action(...)`. Retry/backoff
  остаётся у приложения.
- Повторно доставленное действие, чей ledger-intent уже `succeeded` или
  `compensated`, пропускает внешний вызов — runtime помечает outbox-действие
  `dispatched` (закрывает окно краха после эффекта). Терминальный `failed`
  intent возвращает failed `DispatchOutcome` (runtime поднимает
  `DispatchFailedError`) вместо повторной отправки.
- Сам outbox остаётся опциональной core-фичей; используйте этот рецепт, только
  когда нужны разделяемая бизнес-идентичность, отдельный журнал attempts,
  блокировки и reconciliation из ledger'а. `PostgresEffectLedger` подключается
  так же.