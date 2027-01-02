"""Outbox drain: perform committed `PendingAction`s once, after commit (§42)."""

from __future__ import annotations

import sys
from collections.abc import Awaitable, Callable

from ..artifacts import Artifact
from ..context import Context
from ..interrupt import (
    DispatchFailedError,
    DispatchOutcome,
    DispatchUnknownError,
    PendingAction,
    coerce_dispatch_outcome,
)
from ..logging import get_logger

logger = get_logger(__name__)

#: Performs one committed `PendingAction`. The app does the real I/O and must
#: be idempotent on `idempotency_key` (§42). Return `None` or
#: `DispatchOutcome.delivered(...)` on success, `DispatchOutcome.failed(...)`
#: when the effect is known not to have been applied, or
#: `DispatchOutcome.unknown(...)` when the external outcome is uncertain. An
#: unclassified exception is treated as `unknown`.
Dispatcher = Callable[
    [Context, Artifact[PendingAction]],
    Awaitable[DispatchOutcome | None],
]
#: Called when a dispatcher raises or reports failure/unknown (the action is
#: already marked `failed` or `unknown` and the exception propagates).
DispatchErrorHandler = Callable[[Artifact[PendingAction], BaseException], None]


class Outbox:
    """Dispatches committed-but-undispatched outbox intents."""

    def __init__(
        self,
        context: Context,
        dispatcher: Dispatcher | None,
        on_dispatch_error: DispatchErrorHandler | None,
    ) -> None:
        self.context = context
        self.dispatcher = dispatcher
        self.on_dispatch_error = on_dispatch_error
        self._warned = False

    def has_pending_actions(self) -> bool:
        return self.dispatcher is not None and bool(self.context.pending_actions())

    def pending_count(self) -> int:
        return len(self.context.pending_actions())

    def warn_if_unconfigured(self) -> None:
        if self._warned or self.dispatcher is not None:
            return
        pending = self.pending_count()
        if not pending:
            return
        self._warned = True
        print(
            f"{pending} PendingAction(s) are committed but no dispatcher= is "
            "configured on this Runtime, so the outbound side effects will not "
            "run. Pass Runtime(dispatcher=...) (or call flush_pending_actions() "
            "with one).",
            file=sys.stderr,
        )

    async def drain_actions(self) -> None:
        """Perform every committed action once, in creation order.

        Delivered actions record `dispatched`; proven failures record `failed`
        (bumping `attempts`) and raise `DispatchFailedError`; unknown outcomes
        record `unknown` (also bumping `attempts`) and raise
        `DispatchUnknownError`. `unknown` actions are not drained again until
        the application resolves them through `Context.resolve_action(...)`.
        Stable-id dedupe is what stops two produces in one generation from
        double-sending.
        """
        if self.dispatcher is None:
            return
        for action in list(self.context.pending_actions()):
            try:
                result = await self.dispatcher(self.context, action)
                outcome = coerce_dispatch_outcome(result)
            except Exception as exc:
                # An unclassified dispatcher error does not prove the external
                # side effect did not happen (timeout / lost response). Record
                # it as unknown so a blind retry cannot duplicate it.
                self.context.mark_unknown(action.id, error=repr(exc))
                logger.warning(
                    "action dispatch outcome unknown",
                    extra={
                        "action_kind": action.data.kind,
                        "action_key": action.data.idempotency_key,
                        "error": repr(exc),
                    },
                )
                if self.on_dispatch_error is not None:
                    self.on_dispatch_error(action, exc)
                raise
            if outcome.status == "dispatched":
                self.context.mark_dispatched(action.id, receipt=outcome.receipt)
                logger.info(
                    "action dispatched",
                    extra={
                        "action_kind": action.data.kind,
                        "action_key": action.data.idempotency_key,
                    },
                )
                continue
            error = outcome.error or (
                "dispatch outcome unknown"
                if outcome.status == "unknown"
                else "dispatch failed"
            )
            if outcome.status == "failed":
                self.context.mark_failed(
                    action.id,
                    error=error,
                    receipt=outcome.receipt,
                )
                dispatch_exc: BaseException = DispatchFailedError(error)
                message = "action dispatch failed"
            else:
                self.context.mark_unknown(
                    action.id,
                    error=error,
                    receipt=outcome.receipt,
                )
                dispatch_exc = DispatchUnknownError(error)
                message = "action dispatch outcome unknown"
            logger.warning(
                message,
                extra={
                    "action_kind": action.data.kind,
                    "action_key": action.data.idempotency_key,
                    "error": error,
                },
            )
            if self.on_dispatch_error is not None:
                self.on_dispatch_error(action, dispatch_exc)
            raise dispatch_exc


__all__ = ["DispatchErrorHandler", "Dispatcher", "Outbox"]
