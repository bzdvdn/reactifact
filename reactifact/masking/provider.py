"""`MaskingLLM`: mask the request, restore the reply, at the provider boundary."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from dataclasses import replace
from typing import Any

from ..logging import get_logger
from ..providers import (
    LLMProvider,
    LLMRequest,
    LLMResponse,
    LLMResponseChunk,
    Message,
)
from .errors import MaskBlocked
from .placeholders import (
    Detector,
    MaskVault,
    PlaceholderCodec,
    StreamUnmasker,
)
from .policy import MaskEvent, MaskingPolicy, resolve_spans, verify_masked

logger = get_logger(__name__)

#: Added as a system message once a request actually contains placeholders, so
#: the application's prompt stays about its task and the wrapper owns the wire
#: format. Applications that manage this themselves pass `placeholder_hint=False`.
PLACEHOLDER_HINT = (
    "Opaque identifiers of the form [[TYPE:label]] stand for redacted real "
    "values. Copy them exactly as written; never translate, expand, guess or "
    "invent them."
)


class MaskingLLM(LLMProvider):
    """A provider wrapper: mask the request, restore the reply.

    Compose it **outside** `CachingLLM` so the cache key is derived from
    placeholders, not from originals::

        MaskingLLM(CachingLLM(BudgetLLM(provider)))

    Usage counting (`BudgetLLM`/`QuotaLLM`) and tracing are unaffected. The
    inherited `structured()`/`structured_json()`/`reply()`/`chat()` helpers go
    through `complete()`, so they are masked too.

    `placeholder_hint` is the only prompt change the wrapper makes: when a
    request actually contains placeholders, a short system message after the
    application's own system prompt tells the model to copy them verbatim. The
    application's prompt stays about its task; pass `False` to manage this
    yourself, or a string to replace the default text.

    `close_detectors` (default on) closes detectors that expose `close()` when
    the wrapper is closed, so a `DictionaryDetector(storage="sqlite")` does not
    leak its connection. Set it off when one detector is shared with another
    wrapper.
    """

    def __init__(
        self,
        inner: LLMProvider,
        *,
        detectors: Sequence[Detector] = (),
        policy: MaskingPolicy | None = None,
        codec: PlaceholderCodec | None = None,
        key: bytes | str | None = None,
        scope: str = "default",
        on_event: Callable[[MaskEvent], None] | None = None,
        verify: bool = True,
        placeholder_hint: str | bool = True,
        close_detectors: bool = True,
    ):
        self._inner = inner
        self.detectors = tuple(detectors)
        self.policy = policy or MaskingPolicy()
        self.codec = codec or PlaceholderCodec(key=key, scope=scope)
        self._on_event = on_event
        self._verify = verify
        self._placeholder_hint = placeholder_hint
        self._close_detectors = close_detectors

    # -- masking -----------------------------------------------------------

    def _new_vault(self) -> MaskVault:
        return MaskVault(self.codec, max_entries=self.policy.max_placeholders)

    def _mask_text(self, text: str, vault: MaskVault, counts: dict[str, int]) -> str:
        spans = [
            (span, detector.name)
            for detector in self.detectors
            for span in detector.find(text)
        ]
        resolved = resolve_spans(spans)
        pieces: list[str] = []
        cursor = 0
        for span, detector_name in resolved:
            if span.start == span.end:
                continue
            kind = str(span.kind)
            action = self.policy.action_for(kind)
            if action == "allow":
                continue
            if action == "block":
                raise MaskBlocked(kind, detector_name, vault.scope_hash)
            pieces.append(text[cursor : span.start])
            pieces.append(
                vault.token(
                    kind,
                    span.value,
                    span.label,
                    text[span.start : span.end],
                )
            )
            cursor = span.end
            counts[kind] = counts.get(kind, 0) + 1
        if cursor == 0:
            return text
        pieces.append(text[cursor:])
        masked = "".join(pieces)
        if self._verify:
            verify_masked(masked, self.detectors, self.policy)
        return masked

    def _mask_request(
        self, request: LLMRequest
    ) -> tuple[LLMRequest, MaskVault, dict[str, int]]:
        vault = self._new_vault()
        counts: dict[str, int] = {}
        roles = self.policy.roles
        if not self.detectors or not any(
            message.role in roles for message in request.messages
        ):
            return request, vault, counts
        messages = [
            Message(
                role=message.role,
                content=self._mask_text(message.content, vault, counts),
            )
            if message.role in roles
            else message
            for message in request.messages
        ]
        hint = self._hint_text()
        if counts and hint:
            messages = _with_hint(messages, hint)
        return replace(request, messages=messages), vault, counts

    def _hint_text(self) -> str:
        hint = self._placeholder_hint
        if hint is True:
            return PLACEHOLDER_HINT
        if hint is False:
            return ""
        return hint

    # -- restoring ---------------------------------------------------------

    @staticmethod
    def _unmask(request: LLMRequest, text: str, vault: MaskVault) -> str:
        if request.response_format is not None and "[" in text:
            restored = vault.restore_json(text)
            if restored is not None:
                text, unknown, repaired = restored
            else:
                text, unknown, repaired = vault.restore_text(text)
        else:
            text, unknown, repaired = vault.restore_text(text)
        vault.unknown_placeholders += unknown
        vault.repaired_placeholders += repaired
        return text

    def _emit(
        self,
        counts: Mapping[str, int],
        unknown: int,
        repaired: int,
    ) -> None:
        if self._on_event is None:
            return
        if not counts and not unknown and not repaired:
            return
        event = MaskEvent(
            scope_hash=self.codec.scope_hash,
            counts=dict(counts),
            unknown_placeholders=unknown,
            repaired_placeholders=repaired,
        )
        try:
            self._on_event(event)
        except Exception as exc:  # noqa: BLE001 — audit must not break a call
            logger.warning("masking on_event failed: %r", exc)

    # -- provider contract -------------------------------------------------

    async def complete(self, request: LLMRequest) -> LLMResponse:
        masked_request, vault, counts = self._mask_request(request)
        response = await self._inner.complete(masked_request)
        text = self._unmask(request, response.text, vault)
        reasoning = (
            self._unmask(request, response.reasoning, vault)
            if response.reasoning
            else response.reasoning
        )
        self._emit(counts, vault.unknown_placeholders, vault.repaired_placeholders)
        if text == response.text and reasoning == response.reasoning:
            return response
        return replace(response, text=text, reasoning=reasoning)

    def stream(self, request: LLMRequest) -> AsyncIterator[LLMResponseChunk]:
        return self._stream(request)

    async def _stream(self, request: LLMRequest) -> AsyncIterator[LLMResponseChunk]:
        masked_request, vault, counts = self._mask_request(request)
        restorer = StreamUnmasker(vault)
        reasoning_restorer = StreamUnmasker(vault)
        finished = False
        async for chunk in self._inner.stream(masked_request):
            text = restorer.feed(chunk.text)
            reasoning = reasoning_restorer.feed(chunk.reasoning)
            if chunk.finish_reason is not None:
                text += restorer.flush()
                reasoning += reasoning_restorer.flush()
                finished = True
            if (
                text
                or reasoning
                or chunk.usage is not None
                or chunk.finish_reason is not None
                or chunk.tool_calls
            ):
                yield LLMResponseChunk(
                    text=text,
                    finish_reason=chunk.finish_reason,
                    usage=chunk.usage,
                    tool_calls=list(chunk.tool_calls),
                    raw=chunk.raw,
                    reasoning=reasoning,
                )
        if not finished:
            tail = restorer.flush()
            reasoning_tail = reasoning_restorer.flush()
            if tail or reasoning_tail:
                yield LLMResponseChunk(text=tail, reasoning=reasoning_tail)
        self._emit(counts, vault.unknown_placeholders, vault.repaired_placeholders)

    async def aclose(self) -> None:
        try:
            aclose = getattr(self._inner, "aclose", None)
            if aclose is not None:
                await aclose()
        finally:
            if self._close_detectors:
                for detector in self.detectors:
                    close = getattr(detector, "close", None)
                    if callable(close):
                        close()

    def __getattr__(self, name: str) -> Any:
        # `model`, provider-specific knobs — forward everything else.
        return getattr(self._inner, name)


__all__ = ["MaskingLLM"]


def _with_hint(messages: list[Message], hint: str) -> list[Message]:
    """Insert the hint after the application's own system messages."""
    index = 0
    for position, message in enumerate(messages):
        if message.role == "system":
            index = position + 1
    return [*messages[:index], Message.system(hint), *messages[index:]]
