"""Prompt masking: placeholders leave, originals come back."""

import asyncio
import json
import re
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from pydantic import BaseModel
from reactifact.masking import (
    DictionaryDetector,
    MaskBlocked,
    MaskingError,
    MaskingLLM,
    MaskingPolicy,
    MaskLimitExceeded,
    PlaceholderCodec,
    RegexDetector,
    Span,
)
from reactifact.providers import (
    LLMProvider,
    LLMRequest,
    LLMResponse,
    LLMResponseChunk,
    Message,
    ToolCallDelta,
)


class EchoLLM(LLMProvider):
    """Echoes the (masked) user message back; records what it received."""

    def __init__(self) -> None:
        self.requests: list[LLMRequest] = []

    async def complete(self, request: LLMRequest) -> LLMResponse:
        self.requests.append(request)
        return LLMResponse(text=request.messages[-1].content)

    async def stream(self, request: LLMRequest) -> AsyncIterator[LLMResponseChunk]:
        self.requests.append(request)
        text = request.messages[-1].content
        yield LLMResponseChunk(text=text, finish_reason="stop")


class FixedLLM(LLMProvider):
    def __init__(self, text: str) -> None:
        self.text = text
        self.requests: list[LLMRequest] = []

    async def complete(self, request: LLMRequest) -> LLMResponse:
        self.requests.append(request)
        return LLMResponse(text=self.text)

    async def stream(self, request: LLMRequest) -> AsyncIterator[LLMResponseChunk]:
        self.requests.append(request)
        yield LLMResponseChunk(text=self.text, finish_reason="stop")


class ChunksLLM(LLMProvider):
    def __init__(self, chunks: list[LLMResponseChunk]) -> None:
        self.chunks = chunks

    async def complete(self, request: LLMRequest) -> LLMResponse:
        return LLMResponse(text="".join(chunk.text for chunk in self.chunks))

    async def stream(self, request: LLMRequest) -> AsyncIterator[LLMResponseChunk]:
        for chunk in self.chunks:
            yield chunk


class Contact(BaseModel):
    email: str


class JsonEchoLLM(LLMProvider):
    """Quotes the email placeholder it received inside a JSON object."""

    def __init__(self) -> None:
        self.requests: list[LLMRequest] = []

    async def complete(self, request: LLMRequest) -> LLMResponse:
        self.requests.append(request)
        match = re.search(r"\[\[EMAIL:[^\]]+\]\]", request.messages[-1].content)
        token = match.group(0) if match else ""
        return LLMResponse(text=json.dumps({"email": token}))

    async def stream(self, request: LLMRequest) -> AsyncIterator[LLMResponseChunk]:
        response = await self.complete(request)
        yield LLMResponseChunk(text=response.text, finish_reason="stop")


def _complete(masking: MaskingLLM, text: str) -> LLMResponse:
    request = LLMRequest(messages=[Message.user(text)])
    return asyncio.run(masking.complete(request))


async def _collect(stream) -> str:
    return "".join([chunk.text async for chunk in stream])


async def _collect_chunks(stream):
    return [chunk async for chunk in stream]


def _codec(scope: str = "test") -> PlaceholderCodec:
    return PlaceholderCodec(key=b"k" * 32, scope=scope)


def test_placeholder_leaves_and_the_original_comes_back() -> None:
    inner = EchoLLM()
    masking = MaskingLLM(inner, detectors=[RegexDetector()], codec=_codec())

    response = _complete(masking, "Напишите на user@example.com сегодня")

    sent = inner.requests[0].messages[-1].content
    assert "user@example.com" not in sent
    assert "[[EMAIL:" in sent
    assert response.text == "Напишите на user@example.com сегодня"


def test_system_prompt_is_not_masked_by_default() -> None:
    inner = EchoLLM()
    masking = MaskingLLM(inner, detectors=[RegexDetector()], codec=_codec())
    request = LLMRequest(
        messages=[
            Message.system("Пример адреса: user@example.com"),
            Message.user("Пишите на user@example.com"),
        ]
    )

    asyncio.run(masking.complete(request))

    sent = inner.requests[0].messages
    assert sent[0].content == "Пример адреса: user@example.com"
    assert "user@example.com" not in sent[-1].content
    assert sent[1].role == "system"
    assert "[[TYPE:label]]" in sent[1].content


def test_no_hint_when_nothing_was_masked() -> None:
    inner = EchoLLM()
    masking = MaskingLLM(inner, detectors=[RegexDetector()], codec=_codec())

    _complete(masking, "без персональных данных")

    assert all(
        "[[TYPE:label]]" not in message.content
        for message in inner.requests[0].messages
    )


def test_placeholder_hint_can_be_disabled() -> None:
    inner = EchoLLM()
    masking = MaskingLLM(
        inner,
        detectors=[RegexDetector()],
        codec=_codec(),
        placeholder_hint=False,
    )

    _complete(masking, "mail user@example.com")

    assert [message.role for message in inner.requests[0].messages] == ["user"]


def test_placeholder_hint_accepts_custom_text() -> None:
    inner = EchoLLM()
    masking = MaskingLLM(
        inner,
        detectors=[RegexDetector()],
        codec=_codec(),
        placeholder_hint="Keep the tokens.",
    )

    _complete(masking, "mail user@example.com")

    assert inner.requests[0].messages[0].content == "Keep the tokens."


def test_structured_call_masks_the_prompt_and_restores_json() -> None:
    inner = JsonEchoLLM()
    masking = MaskingLLM(inner, detectors=[RegexDetector()], codec=_codec())

    parsed = asyncio.run(masking.structured(Contact, user="mail user@example.com"))

    assert parsed is not None
    assert parsed.email == "user@example.com"
    sent = inner.requests[0].messages
    assert "user@example.com" not in sent[-1].content
    assert any(
        message.role == "system" and "Opaque identifiers" in message.content
        for message in sent
    )


def test_tokens_are_stable_within_a_scope_and_distinct_across_scopes() -> None:
    first, second, other = EchoLLM(), EchoLLM(), EchoLLM()
    _complete(
        MaskingLLM(first, detectors=[RegexDetector()], codec=_codec("a")),
        "mail user@example.com",
    )
    _complete(
        MaskingLLM(second, detectors=[RegexDetector()], codec=_codec("a")),
        "mail user@example.com",
    )
    _complete(
        MaskingLLM(other, detectors=[RegexDetector()], codec=_codec("b")),
        "mail user@example.com",
    )
    token = first.requests[0].messages[-1].content
    assert token == second.requests[0].messages[-1].content
    assert token != other.requests[0].messages[-1].content


def test_stream_restores_a_token_split_at_every_offset() -> None:
    inner = EchoLLM()
    masking = MaskingLLM(inner, detectors=[RegexDetector()], codec=_codec())
    _complete(masking, "mail user@example.com now")
    masked = inner.requests[0].messages[-1].content
    assert "[[EMAIL:" in masked
    request = LLMRequest(messages=[Message.user("mail user@example.com now")])

    for offset in range(1, len(masked)):
        chunks = [
            LLMResponseChunk(text=masked[:offset]),
            LLMResponseChunk(text=masked[offset:], finish_reason="stop"),
        ]
        streaming = MaskingLLM(
            ChunksLLM(chunks), detectors=[RegexDetector()], codec=_codec()
        )
        assert asyncio.run(_collect(streaming.stream(request))) == (
            "mail user@example.com now"
        ), offset


def test_block_policy_stops_before_the_provider_and_hides_the_value() -> None:
    inner = EchoLLM()
    masking = MaskingLLM(
        inner,
        detectors=[RegexDetector()],
        policy=MaskingPolicy(actions={"api_key": "block", "bearer": "block"}),
        codec=_codec(),
    )

    with pytest.raises(MaskBlocked) as info:
        _complete(masking, "key sk-abcdefghijklmnop1234")

    assert inner.requests == []
    assert info.value.kind == "api_key"
    assert "sk-" not in str(info.value)


def test_allow_policy_leaves_the_value_alone() -> None:
    inner = EchoLLM()
    masking = MaskingLLM(
        inner,
        detectors=[RegexDetector()],
        policy=MaskingPolicy(actions={"email": "allow"}),
        codec=_codec(),
    )

    _complete(masking, "mail user@example.com")

    assert "user@example.com" in inner.requests[0].messages[-1].content


def test_unknown_placeholder_is_left_alone_and_reported() -> None:
    events = []
    masking = MaskingLLM(
        FixedLLM("ответ [[EMAIL:deadbeef]]"),
        detectors=[RegexDetector()],
        codec=_codec(),
        on_event=events.append,
    )

    response = _complete(masking, "без персональных данных")

    assert response.text == "ответ [[EMAIL:deadbeef]]"
    assert events[-1].unknown_placeholders == 1


def test_json_values_are_restored_without_breaking_the_document() -> None:
    detector = DictionaryDetector({'ACME "Corp" Inc': "acme"})
    captured = EchoLLM()
    _complete(
        MaskingLLM(captured, detectors=[detector], codec=_codec()),
        'клиент ACME "Corp" Inc',
    )
    token = captured.requests[0].messages[-1].content
    assert token == "клиент [[TERM:acme]]"

    inner = FixedLLM(json.dumps({"org": "[[TERM:acme]]"}))
    masking = MaskingLLM(inner, detectors=[detector], codec=_codec())
    request = LLMRequest(
        messages=[Message.user('клиент ACME "Corp" Inc')],
        response_format={"type": "json_object"},
    )

    response = asyncio.run(masking.complete(request))

    assert json.loads(response.text) == {"org": 'ACME "Corp" Inc'}


def test_dictionary_prefers_the_longest_match() -> None:
    inner = EchoLLM()
    detector = DictionaryDetector({"ООО Ромашка": "org-a", "Ромашка": "flower"})
    masking = MaskingLLM(inner, detectors=[detector], codec=_codec())

    _complete(masking, "ООО Ромашка и Ромашка")

    assert inner.requests[0].messages[-1].content == (
        "[[TERM:org-a]] и [[TERM:flower]]"
    )


def test_dictionary_matches_across_punctuation_and_restores_it() -> None:
    inner = EchoLLM()
    detector = DictionaryDetector({"ООО Ромашка": "org-a"})
    masking = MaskingLLM(inner, detectors=[detector], codec=_codec())

    response = _complete(masking, "Клиент — ООО «Ромашка».")

    assert "Ромашка" not in inner.requests[0].messages[-1].content
    assert response.text == "Клиент — ООО «Ромашка»."


def test_dictionary_rejects_more_terms_than_the_limit() -> None:
    detector = DictionaryDetector(["a", "b", "c"], max_terms=2)

    with pytest.raises(MaskLimitExceeded):
        list(detector.find("a"))


def test_dictionary_is_built_lazily() -> None:
    consumed: list[str] = []

    def terms():
        consumed.append("consumed")
        yield "Acme"

    detector = DictionaryDetector(terms())
    assert consumed == []

    spans = list(detector.find("Acme"))

    assert consumed == ["consumed"]
    assert [span.value for span in spans] == ["Acme"]


def test_vault_tracks_matches_not_the_dictionary_size() -> None:
    terms = {f"Term {index}": f"t{index}" for index in range(10_000)}
    detector = DictionaryDetector(terms)
    masking = MaskingLLM(EchoLLM(), detectors=[detector], codec=_codec())

    _, vault, counts = masking._mask_request(
        LLMRequest(messages=[Message.user("Term 1 и Term 2")])
    )

    assert counts == {"term": 2}
    assert len(vault) == 2


def test_sqlite_storage_matches_memory_storage() -> None:
    terms = {"ООО Ромашка": "org-a", "Ромашка": "flower", "Acme": "acme"}
    text = "ООО Ромашка, Ромашка и Acme"
    memory = DictionaryDetector(terms)
    sqlite = DictionaryDetector(terms, storage="sqlite")
    try:
        assert list(memory.find(text)) == list(sqlite.find(text))
    finally:
        sqlite.close()


def test_sqlite_store_keeps_its_term_count_on_reopen(tmp_path: Path) -> None:
    path = str(tmp_path / "terms.db")
    first = DictionaryDetector(["Acme", "Globex"], storage="sqlite", path=path)
    try:
        assert len(first) == 2
    finally:
        first.close()

    reopened = DictionaryDetector(storage="sqlite", path=path, max_terms=2)
    try:
        assert len(reopened) == 2
        with pytest.raises(MaskLimitExceeded):
            reopened.extend(["Initech"])
    finally:
        reopened.close()


def test_a_failed_build_poisons_the_detector() -> None:
    detector = DictionaryDetector(["a", "b", "c"], max_terms=2)

    with pytest.raises(MaskLimitExceeded):
        list(detector.find("a"))
    with pytest.raises(MaskingError):
        list(detector.find("a"))
    with pytest.raises(MaskingError):
        detector.extend(["d"])


def test_sqlite_failed_build_rolls_back(tmp_path: Path) -> None:
    path = str(tmp_path / "terms.db")
    detector = DictionaryDetector(
        ["alpha", "beta", "gamma"],
        storage="sqlite",
        path=path,
        max_terms=2,
    )
    with pytest.raises(MaskLimitExceeded):
        list(detector.find("alpha"))
    detector.close()

    reopened = DictionaryDetector(storage="sqlite", path=path)
    try:
        assert len(reopened) == 0
    finally:
        reopened.close()


class ClosingDetector:
    name = "closing"

    def __init__(self) -> None:
        self.closed = False

    def find(self, text: str) -> list[Span]:
        return []

    def close(self) -> None:
        self.closed = True


def test_aclose_closes_owned_detectors() -> None:
    detector = ClosingDetector()
    masking = MaskingLLM(EchoLLM(), detectors=[detector], codec=_codec())

    asyncio.run(masking.aclose())

    assert detector.closed


def test_aclose_can_leave_shared_detectors_open() -> None:
    detector = ClosingDetector()
    masking = MaskingLLM(
        EchoLLM(),
        detectors=[detector],
        codec=_codec(),
        close_detectors=False,
    )

    asyncio.run(masking.aclose())

    assert not detector.closed


def test_verify_does_not_flag_a_term_inside_its_own_placeholder() -> None:
    inner = EchoLLM()
    masking = MaskingLLM(
        inner,
        detectors=[DictionaryDetector({"term": "term"}, kind="term")],
        codec=_codec(),
    )

    response = _complete(masking, "term")

    assert inner.requests[0].messages[-1].content == "[[TERM:term]]"
    assert response.text == "term"


def test_inherited_helpers_go_through_masking() -> None:
    inner = EchoLLM()
    masking = MaskingLLM(inner, detectors=[RegexDetector()], codec=_codec())

    response = asyncio.run(masking.chat([Message.user("mail user@example.com")]))

    assert response is not None
    assert response.text == "mail user@example.com"
    assert "user@example.com" not in inner.requests[0].messages[-1].content


def test_concurrent_calls_do_not_share_a_vault() -> None:
    inner = EchoLLM()
    masking = MaskingLLM(inner, detectors=[RegexDetector()], codec=_codec())

    async def run() -> list[str]:
        responses = await asyncio.gather(
            masking.complete(LLMRequest(messages=[Message.user("one@example.com")])),
            masking.complete(LLMRequest(messages=[Message.user("two@example.com")])),
        )
        return [response.text for response in responses]

    assert asyncio.run(run()) == ["one@example.com", "two@example.com"]


def test_empty_text_and_no_detectors_pass_through() -> None:
    inner = EchoLLM()
    masking = MaskingLLM(inner, detectors=[], codec=_codec())

    response = _complete(masking, "user@example.com")

    assert inner.requests[0].messages[-1].content == "user@example.com"
    assert response.text == "user@example.com"


def test_zero_length_spans_are_ignored() -> None:
    class ZeroDetector:
        name = "zero"

        def find(self, text: str):
            yield Span(start=0, end=0, value="", kind="zero")

    inner = EchoLLM()
    masking = MaskingLLM(inner, detectors=[ZeroDetector()], codec=_codec())

    response = _complete(masking, "hello")

    assert inner.requests[0].messages[-1].content == "hello"
    assert response.text == "hello"


def test_masking_does_not_cover_request_extra() -> None:
    inner = EchoLLM()
    masking = MaskingLLM(inner, detectors=[RegexDetector()], codec=_codec())
    request = LLMRequest(
        messages=[Message.user("write to user@example.com")],
        extra={"reply_to": "user@example.com"},
    )

    response = asyncio.run(masking.complete(request))

    sent = inner.requests[0]
    assert sent.extra == {"reply_to": "user@example.com"}
    assert "user@example.com" not in sent.messages[-1].content
    assert "[[EMAIL:" in sent.messages[-1].content
    assert response.text == "write to user@example.com"


def test_stream_preserves_tool_call_deltas_and_raw() -> None:
    class ToolChunkLLM(LLMProvider):
        async def complete(self, request: LLMRequest) -> LLMResponse:
            raise AssertionError("stream only")

        async def stream(self, request: LLMRequest):
            yield LLMResponseChunk(
                tool_calls=[
                    ToolCallDelta(
                        index=0,
                        id="call_1",
                        name="lookup",
                        arguments='{"q":"x"}',
                    )
                ],
                raw={"choices": [{"delta": {"tool_calls": []}}]},
            )

    masking = MaskingLLM(ToolChunkLLM(), detectors=[RegexDetector()], codec=_codec())
    request = LLMRequest(messages=[Message.user("без персональных данных")])
    chunks = asyncio.run(_collect_chunks(masking.stream(request)))
    assert len(chunks) == 1
    assert chunks[0].tool_calls[0].name == "lookup"
    assert chunks[0].raw is not None
