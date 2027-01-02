# Миграция на reactifact 0.48.0

0.48 делает исходы outbox явными. Это ломающее изменение для dispatcher'ов,
которые полагались на то, что любое исключение записывается как `failed`, и для
кода, вызывающего `retry_action()` у неопределённого действия.

## 1. Dispatcher классифицирует исход

Core outbox теперь различает:

- `PendingAction.status == "dispatched"` — эффект доставлен;
- `"failed"` — известно, что эффект **не** применён;
- `"unknown"` — внешний исход неопределён (например, таймаут или потерянный
  ответ после отправки запроса).

Dispatcher по-прежнему может вернуть `None` для успеха. Для явной классификации
верните `DispatchOutcome`:

```python
from reactifact import Artifact, Context, DispatchOutcome, PendingAction


async def dispatch(
    context: Context, action: Artifact[PendingAction]
) -> DispatchOutcome:
    try:
        result = await provider.send(
            action.data.payload,
            idempotency_key=action.data.idempotency_key,
        )
    except ProviderRejected as exc:  # доказано: запрос не применили
        return DispatchOutcome.failed(str(exc))
    except TimeoutError as exc:  # неизвестно: эффект могли применить
        return DispatchOutcome.unknown(str(exc))
    return DispatchOutcome.delivered(receipt={"provider_id": result.id})
```

`DispatchOutcome.failed(...)` записывает `failed` и поднимает
`DispatchFailedError`; `DispatchOutcome.unknown(...)` записывает `unknown` и
поднимает `DispatchUnknownError`. Любое неклассифицированное исключение теперь
считается `unknown` и пробрасывается с исходным типом. Используйте
`DispatchOutcome.failed(...)`, когда adapter может доказать, что удалённая
сторона не применила эффект.

Если dispatcher бросает исключения только для локальных/доказанных ошибок,
замените такие `raise` на `return DispatchOutcome.failed(...)`. Если он бросает
сетевые таймауты или обрывы соединения, оставлять `raise` правильно: действие
станет `unknown`, а не будет повторено вслепую.

## 2. Неизвестный исход требует явного reconciliation

`unknown`-действия не попадают в `pending_actions()`, не дренируются через
`Runtime.arun()` или `flush_pending_actions()`, а `retry_action()` поднимает
`ValueError`. Проверьте удалённую систему и завершите действие явно:

```python
from reactifact import Context

# Провайдер подтвердил, что эффект применён.
context.resolve_action(action.id, status="dispatched", receipt={"provider_id": "evt-1"})

# Провайдер подтвердил, что эффект не применён; вернуть то же намерение в очередь.
context.resolve_action(action.id, status="pending")

# Или пометить терминальной ошибкой.
context.resolve_action(action.id, status="failed", error="provider confirmed no effect")
```

Исходный `idempotency_key` никогда не переписывается. `PendingAction.receipt`
сохраняет receipt провайдера, переданный dispatcher'ом или reconciliation.

## 3. Receipts и статусы attempts в ledger

`EffectAttempt.status` получает `"unknown"`, а attempts сохраняют `receipt`. Если
вы используете `PostgresEffectLedger`, выполните `apply_migrations()` (или
`apply_postgres_ledger_migrations`), чтобы применить миграцию
`0002_attempt_outcomes` и добавить `receipt_json`. SQLite `EffectLedger` сам
добавляет колонку при открытии существующей базы.

`LedgerOutboxDispatcher` отображает те же исходы в ledger-attempts: доставка
завершает intent как `succeeded`, доказанная ошибка пишет `failed` attempt, а
исключение или `DispatchOutcome.unknown(...)` пишет `unknown` attempt, оставляя
intent `pending`. Терминальный `failed` ledger-intent теперь возвращает failed
`DispatchOutcome` (runtime поднимает `DispatchFailedError`), а не голый
`RuntimeError`.

## 4. Replay summary и CLI

`replay_summary(context)` добавляет `unknown_actions`, а `reactifact replay`
печатает счётчик `unknown` рядом с `dispatched`, `pending` и `failed`. Replay
состояния по-прежнему никогда не переотправляет outbox-действия.
