"""Provider-aware TokenCounter adapters (caching, tiktoken, HTTP endpoints)."""

from __future__ import annotations

import sys
from typing import Any

import httpx
import pytest
from reactifact.context_builder import HeuristicTokenCounter
from reactifact.token_counters import (
    AnthropicTokenCounter,
    CachingTokenCounter,
    GeminiTokenCounter,
    HttpTokenCounter,
    TiktokenTokenCounter,
    TokenCountError,
)


class _Counting:
    def __init__(self, values: dict[str, int]) -> None:
        self.values = values
        self.calls: list[str] = []

    def count(self, text: str) -> int:
        self.calls.append(text)
        return self.values.get(text, len(text))


def test_caching_token_counter_memoizes_and_evicts_lru() -> None:
    inner = _Counting({"a": 2, "b": 3, "c": 4})
    counter = CachingTokenCounter(inner, max_entries=2)
    assert counter.count("a") == 2
    assert counter.count("a") == 2
    assert inner.calls == ["a"]
    assert counter.count("b") == 3
    assert counter.count("c") == 4  # evicts least-recently used ("a")
    assert inner.calls == ["a", "b", "c"]
    assert counter.count("a") == 2
    assert inner.calls == ["a", "b", "c", "a"]
    assert counter.count("") == 0
    assert len(counter) == 2
    counter.clear()
    assert len(counter) == 0
    with pytest.raises(ValueError, match="max_entries"):
        CachingTokenCounter(inner, max_entries=0)


def test_tiktoken_counter_lazy_loading_cache_and_missing_dependency(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    class FakeEncoder:
        def encode(self, text: str, disallowed_special: Any = None) -> list[int]:
            del disallowed_special
            calls.append(text)
            return [1] * (len(text) // 2 + 1)

    class FakeTiktoken:
        @staticmethod
        def encoding_for_model(model: str) -> FakeEncoder:
            assert model == "gpt-4o-mini"
            return FakeEncoder()

        @staticmethod
        def get_encoding(name: str) -> FakeEncoder:
            assert name == "cl100k_base"
            return FakeEncoder()

    monkeypatch.setitem(sys.modules, "tiktoken", FakeTiktoken)
    counter = TiktokenTokenCounter("gpt-4o-mini")
    assert calls == []  # lazy encoder creation
    assert counter.count("hello") == 3
    assert counter.count("hello") == 3
    assert calls == ["hello"]
    assert (
        TiktokenTokenCounter(encoding_name="cl100k_base", cache_entries=0).count("abcd")
        == 3
    )

    monkeypatch.delitem(sys.modules, "tiktoken")
    monkeypatch.setitem(sys.modules, "tiktoken", None)
    missing = TiktokenTokenCounter()
    with pytest.raises(ImportError, match="pip install tiktoken"):
        missing.count("hi")


def test_anthropic_token_counter_request_cache_and_fallback() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.headers.get("x-api-key") == "bad":
            return httpx.Response(401, json={"error": "nope"})
        return httpx.Response(200, json={"input_tokens": 42})

    transport = httpx.MockTransport(handler)
    counter = AnthropicTokenCounter(
        model="claude-test",
        api_key="key-1",
        base_url="https://anthropic.test",
        transport=transport,
        headers={"x-custom": "yes"},
    )
    assert counter.count("hello") == 42
    assert counter.count("hello") == 42
    assert len(requests) == 1
    request = requests[0]
    assert str(request.url) == "https://anthropic.test/v1/messages/count_tokens"
    assert request.headers["x-api-key"] == "key-1"
    assert request.headers["anthropic-version"] == "2023-06-01"
    assert request.headers["x-custom"] == "yes"
    body = request.read()
    assert b'"model":"claude-test"' in body and b'"content":"hello"' in body
    assert counter.count("") == 0

    errors: list[Exception] = []
    fallback = AnthropicTokenCounter(
        model="claude-test",
        api_key="bad",
        transport=transport,
        fallback=HeuristicTokenCounter(),
        on_error=errors.append,
    )
    assert fallback.count("1234567") == HeuristicTokenCounter().count("1234567")
    assert errors and isinstance(errors[0], TokenCountError)
    strict = AnthropicTokenCounter(
        model="claude-test", api_key="bad", transport=transport
    )
    with pytest.raises(TokenCountError, match="HTTP 401"):
        strict.count("hello")
    with pytest.raises(ValueError, match="api_key"):
        AnthropicTokenCounter(model="claude-test", api_key_env="REACTIFACT_MISSING_KEY")


def test_gemini_token_counter_and_generic_http_counter() -> None:
    seen: list[tuple[str, str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = request.read()
        seen.append((str(request.url), request.headers.get("x-goog-api-key", ""), body))
        return httpx.Response(200, json={"totalTokens": 17})

    counter = GeminiTokenCounter(
        model="gemini-test",
        api_key="gkey",
        base_url="https://gemini.test/v1beta",
        transport=httpx.MockTransport(handler),
    )
    assert counter.count("hello") == 17
    assert seen and seen[0][0] == (
        "https://gemini.test/v1beta/models/gemini-test:countTokens"
    )
    assert seen[0][1] == "gkey"
    assert b'"text":"hello"' in seen[0][2]

    http_counter = HttpTokenCounter(
        "https://count.test/tokens",
        request_builder=lambda text: {"prompt": text},
        response_extractor=lambda body: int(body["result"]["count"]),
        transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json={"result": {"count": 9}})
        ),
    )
    assert http_counter.count("abc") == 9
    simple = HttpTokenCounter(
        "https://count.test/simple",
        transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json={"tokens": 4})
        ),
    )
    assert simple.count("x") == 4
    bad = HttpTokenCounter(
        "https://count.test/bad",
        transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json={"nope": True})
        ),
    )
    with pytest.raises(TokenCountError, match="no token count"):
        bad.count("x")
    invalid = HttpTokenCounter(
        "https://count.test/invalid",
        transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json={"tokens": "many"})
        ),
    )
    with pytest.raises(TokenCountError, match="invalid token"):
        invalid.count("x")
