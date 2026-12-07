import asyncio

import pytest
from reactifact.context import Context
from reactifact.providers import FakeEmbedder, FakeLLM
from reactifact.resources import ResourceKey, RuntimeResources


def test_runtime_resources_init():
    resources = RuntimeResources()
    assert resources.llm is None
    assert resources.embedder is None


def test_runtime_resources_custom():
    llm = FakeLLM()
    embedder = FakeEmbedder()
    resources = RuntimeResources(llm=llm, embedder=embedder)
    assert resources.llm is llm
    assert resources.embedder is embedder


def test_runtime_resources_additional():
    resources = RuntimeResources()
    resources.set("custom", 42)
    assert resources.get("custom") == 42


def test_context_resources():
    llm = FakeLLM()
    resources = RuntimeResources(llm=llm)
    ws = Context(resources=resources)
    assert ws.resources.llm is llm


class _SpyLLM(FakeLLM):
    def __init__(self) -> None:
        super().__init__()
        self.closed = False

    async def aclose(self) -> None:
        self.closed = True


class _SpyEmbedder(FakeEmbedder):
    def __init__(self) -> None:
        super().__init__()
        self.closed = False

    async def aclose(self) -> None:
        self.closed = True


def test_aclose_closes_llm_and_embedder_when_present():
    llm = _SpyLLM()
    embedder = _SpyEmbedder()
    resources = RuntimeResources(llm=llm, embedder=embedder)
    asyncio.run(resources.aclose())
    assert llm.closed is True
    assert embedder.closed is True


class _Owned:
    def __init__(self, log: list[str], name: str) -> None:
        self.log = log
        self.name = name

    async def aclose(self) -> None:
        self.log.append(self.name)


class _SyncOwned:
    def __init__(self, log: list[str], name: str) -> None:
        self.log = log
        self.name = name

    def close(self) -> None:
        self.log.append(self.name)


def test_register_owned_closes_on_aclose() -> None:
    log: list[str] = []
    resources = RuntimeResources()
    resources.register(_Owned, _Owned(log, "owned"), owned=True)
    resources.register(_SyncOwned, _SyncOwned(log, "sync"), owned=True)
    resources.register(_Store, _Store())  # unowned: app-owned

    asyncio.run(resources.aclose())

    assert log == ["sync", "owned"]  # LIFO


def test_owned_resources_close_before_providers() -> None:
    log: list[str] = []

    class SpyLLM(_SpyLLM):
        async def aclose(self) -> None:
            log.append("llm")

    class SpyEmbedder(_SpyEmbedder):
        async def aclose(self) -> None:
            log.append("embedder")

    resources = RuntimeResources(llm=SpyLLM(), embedder=SpyEmbedder())
    resources.register(_Owned, _Owned(log, "first"), owned=True)
    resources.register(_Owned, _Owned(log, "second"), owned=True)

    asyncio.run(resources.aclose())

    assert log == ["second", "first", "embedder", "llm"]


def test_owned_resources_close_once_and_dedup_identity() -> None:
    log: list[str] = []
    item = _Owned(log, "once")
    resources = RuntimeResources()
    resources.register(_Owned, item, owned=True)
    resources.register(_Owned, item, owned=True)

    asyncio.run(resources.aclose())
    asyncio.run(resources.aclose())

    assert log == ["once"]


def test_owned_close_errors_are_aggregated() -> None:
    log: list[str] = []

    class Boom:
        async def aclose(self) -> None:
            raise RuntimeError("boom")

    resources = RuntimeResources()
    resources.register(Boom, Boom(), owned=True)
    resources.register(_Owned, _Owned(log, "ok"), owned=True)

    with pytest.raises(ExceptionGroup, match="failed to close resources"):
        asyncio.run(resources.aclose())

    assert log == ["ok"]  # the failure did not skip the other closer


class _Store:
    pass


class _Other:
    pass


def test_typed_register_get_require_has():
    import pytest

    resources = RuntimeResources()
    store = resources.register(_Store, _Store())

    assert resources.get(_Store) is store
    assert resources.require(_Store) is store
    assert resources.has(_Store) is True
    assert resources.has(_Other) is False
    assert _Store in resources.registered

    with pytest.raises(LookupError, match="_Other"):
        resources.require(_Other)


def test_resource_key_for_two_instances_of_one_type():
    primary = ResourceKey[_Store]("primary")
    replica = ResourceKey[_Store]("replica")
    resources = RuntimeResources()
    a, b = _Store(), _Store()
    resources.register(primary, a)
    resources.register(replica, b)

    assert resources.require(primary) is a
    assert resources.require(replica) is b
    assert resources.get("nope") is None  # string keys still hit additional


def test_resource_scope_builds_and_closes_per_loop():
    closed = {"n": 0}

    class Spy(_SpyLLM):
        async def aclose(self) -> None:
            closed["n"] += 1

    async def scenario() -> None:
        async with RuntimeResources.scope(
            lambda: RuntimeResources(llm=Spy())
        ) as resources:
            assert resources.llm is not None
        assert closed["n"] == 1

    asyncio.run(scenario())


def test_resource_scope_accepts_async_factory():
    async def build() -> RuntimeResources:
        return RuntimeResources(llm=FakeLLM())

    async def scenario() -> None:
        async with RuntimeResources.scope(build) as resources:
            assert resources.llm is not None

    asyncio.run(scenario())


def test_aclose_is_a_noop_without_aclose_support():
    """FakeLLM/FakeEmbedder (and None) don't define aclose — duck-typed skip,
    not an AttributeError."""
    resources = RuntimeResources(llm=FakeLLM(), embedder=FakeEmbedder())
    asyncio.run(resources.aclose())  # must not raise

    empty = RuntimeResources()
    asyncio.run(empty.aclose())  # must not raise


def test_runtime_resources_aclose_is_idempotent():
    class Closer:
        def __init__(self) -> None:
            self.closed = 0

        async def aclose(self) -> None:
            self.closed += 1

    closer = Closer()
    resources = RuntimeResources(llm=closer)

    async def close_twice() -> None:
        await resources.aclose()
        await resources.aclose()

    asyncio.run(close_twice())
    assert closer.closed == 1


def test_from_env_builds_missing_providers_as_none(monkeypatch):
    for name in (
        "OPENROUTER_API_KEY",
        "OPENAI_API_KEY",
        "OPENAI_BASE_URL",
        "ANTHROPIC_API_KEY",
        "EMBEDDER_BASE_URL",
        "EMBEDDER_API_KEY",
        "EMBEDDER_MODEL",
        "IMAGE_API_KEY",
        "IMAGE_BASE_URL",
        "IMAGE_MODEL",
    ):
        monkeypatch.delenv(name, raising=False)

    resources = RuntimeResources.from_env()

    assert resources.llm is None
    assert resources.embedder is None
    assert resources.get("images") is None


def test_from_env_allows_capability_overrides():
    from reactifact.providers import FakeEmbedder, FakeLLM

    llm = FakeLLM('{"ok": true}')
    embedder = FakeEmbedder(dim=8)
    resources = RuntimeResources.from_env(llm=llm, embedder=embedder)

    assert resources.llm is llm
    assert resources.embedder is embedder
