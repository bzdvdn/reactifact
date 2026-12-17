"""Minimal implementations of the public extension protocols (no test-kit API)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

from pydantic import BaseModel
from reactifact import Artifact, Consume, Context
from reactifact._group import Group
from reactifact._step import Ensure, step
from reactifact.checkpoints import AppendBackend, KVBackend
from reactifact.guardrails import Guardrail, GuardrailDecision, GuardrailPolicy
from reactifact.knowledge import (
    Connector,
    DocumentMeta,
    ListingConnector,
    RawDocument,
)
from reactifact.knowledge.connectors import has_listing
from reactifact.providers import (
    EmbeddingProvider,
    LLMProvider,
    LLMRequest,
    LLMResponse,
    LLMResponseChunk,
    Message,
)
from reactifact.quota import Quota, QuotaTracker
from reactifact.redaction import Redactor
from reactifact.runtime import Runtime
from reactifact.session import SessionStore
from reactifact.sources import Source, SourceRef
from reactifact.tools import Tool, ToolOutput, execute_tool
from reactifact.tracing import AgentSpan, RunTrace, Tracer


class MinimalSource(Source):
    def __init__(self) -> None:
        super().__init__("minimal")

    async def resolve(self, ref: SourceRef) -> Any:
        return f"resolved:{ref.locator}"


def test_source_minimal_subclass_uses_default_search_and_resolves() -> None:
    source = MinimalSource()

    assert source.source_id == "minimal"
    assert source.search("anything") == []
    assert asyncio.run(source.asearch("anything")) == []
    ref = SourceRef(source_id="minimal", locator="doc.md")
    assert asyncio.run(source.resolve(ref)) == "resolved:doc.md"


class MinimalConnector:
    source_id = "minimal"

    async def fetch(self) -> list[RawDocument]:
        return [RawDocument.from_text(step_id="s", uri="a.md", text="hello", title="A")]


class MinimalListingConnector(MinimalConnector):
    async def list_documents(self) -> list[DocumentMeta]:
        return [DocumentMeta(uri="a.md", step_id="s", fingerprint="v1")]

    async def fetch(self, *, uris: set[str] | None = None) -> list[RawDocument]:
        docs = await super().fetch()
        if uris is None:
            return docs
        return [doc for doc in docs if doc.uri in uris]


def test_connector_and_listing_connector_protocols() -> None:
    plain = MinimalConnector()
    listing = MinimalListingConnector()

    assert isinstance(plain, Connector)
    assert not isinstance(plain, ListingConnector)
    assert isinstance(listing, Connector)
    assert isinstance(listing, ListingConnector)
    assert has_listing(plain) is False
    assert has_listing(listing) is True

    docs = asyncio.run(listing.fetch(uris={"a.md"}))
    assert [doc.uri for doc in docs] == ["a.md"]


class MinimalLLM(LLMProvider):
    async def complete(self, request: LLMRequest) -> LLMResponse:
        return LLMResponse(text="reply:" + request.messages[-1].content)

    async def stream(self, request: LLMRequest) -> AsyncIterator[LLMResponseChunk]:
        yield LLMResponseChunk(text="reply", finish_reason="stop")


class JsonLLM(MinimalLLM):
    async def complete(self, request: LLMRequest) -> LLMResponse:
        return LLMResponse(text='{"answer":"yes"}')


class Reply(BaseModel):
    answer: str


def test_llm_provider_minimal_implementation_and_default_structured() -> None:
    llm = MinimalLLM()
    request = LLMRequest(messages=[Message.user("hi")])

    assert asyncio.run(llm.complete(request)).text == "reply:hi"

    async def collect() -> str:
        return "".join([chunk.text async for chunk in llm.stream(request)])

    assert asyncio.run(collect()) == "reply"
    parsed = asyncio.run(JsonLLM().structured(Reply, user="question"))
    assert parsed == Reply(answer="yes")


class MinimalEmbeddings(EmbeddingProvider):
    async def embed(self, texts: list[str]) -> list[list[float]]:
        return [[float(len(text)), 1.0] for text in texts]


def test_embedding_provider_minimal_embed_one() -> None:
    provider = MinimalEmbeddings()

    assert asyncio.run(provider.embed_one("abc")) == [3.0, 1.0]
    assert asyncio.run(provider.embed(["a", "bb"])) == [
        [1.0, 1.0],
        [2.0, 1.0],
    ]


class MinimalTool(Tool):
    name = "minimal_echo"
    description = "Echo a value"
    schema = {
        "type": "object",
        "properties": {"text": {"type": "string"}},
        "required": ["text"],
    }

    async def execute(self, args: dict[str, Any]) -> ToolOutput:
        return ToolOutput(text=f"echo:{args['text']}")


def test_tool_minimal_subclass_executes_through_execute_tool() -> None:
    result = asyncio.run(execute_tool(MinimalTool(), {"text": "hello"}))

    assert result.ok
    assert result.text == "echo:hello"


class RecordingTracer(Tracer):
    def __init__(self) -> None:
        super().__init__()
        self.events: list[str] = []

    def on_turn_begin(self, run_id: str, *, session_id: str, started_at) -> None:
        self.events.append("turn_begin")

    def on_generation_start(self, run_id: str, generation: int) -> None:
        self.events.append("generation_start")

    def on_agent_start(self, agent, event, reads) -> None:
        self.events.append("agent_start")

    def on_commit(self, commit) -> None:
        self.events.append("commit")

    def on_span(self, span: AgentSpan) -> None:
        self.events.append("span")

    async def on_turn_end(self, trace: RunTrace) -> None:
        self.events.append("turn_end")


class Question(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


@step(produces=Answer)
async def answer_question(question: Artifact[Question]) -> Ensure[Answer]:
    return Ensure(Answer(text=question.data.text.upper()), id="answer:1")


def test_tracer_minimal_subclass_receives_run_lifecycle() -> None:
    tracer = RecordingTracer()
    context = Context()
    runtime = Runtime(
        context,
        groups=[
            Group(Group("answerer", steps=[answer_question]), on=[Consume(Question)])
        ],
        tracer=tracer,
    )
    context.create(Question(text="hello"), id="question:1")

    asyncio.run(runtime.arun())

    expected = {
        "turn_begin",
        "generation_start",
        "agent_start",
        "commit",
        "span",
        "turn_end",
    }
    assert expected <= set(tracer.events)


class MinimalKV(KVBackend):
    def __init__(self) -> None:
        self._data: dict[str, dict[str, Any]] = {}

    async def set(self, key: str, data: dict[str, Any]) -> None:
        self._data[key] = data

    async def get(self, key: str) -> dict[str, Any] | None:
        return self._data.get(key)

    async def delete(self, key: str) -> None:
        self._data.pop(key, None)

    async def keys(self) -> list[str]:
        return list(self._data)


class MinimalAppendKV(AppendBackend):
    def __init__(self) -> None:
        self._data: dict[str, dict[str, Any]] = {}
        self._entries: dict[str, list[dict[str, Any]]] = {}

    async def set(self, key: str, data: dict[str, Any]) -> None:
        self._data[key] = data

    async def get(self, key: str) -> dict[str, Any] | None:
        return self._data.get(key)

    async def delete(self, key: str) -> None:
        self._data.pop(key, None)
        self._entries.pop(key, None)

    async def keys(self) -> list[str]:
        return list(self._data)

    async def append(self, key: str, entry: dict[str, Any]) -> None:
        self._entries.setdefault(key, []).append(entry)

    async def entries(self, key: str) -> list[dict[str, Any]]:
        return list(self._entries.get(key, []))

    async def clear_entries(self, key: str) -> None:
        self._entries.pop(key, None)


class Note(BaseModel):
    text: str


def test_session_store_accepts_minimal_kv_and_append_backends() -> None:
    async def scenario() -> None:
        for backend, appends in ((MinimalKV(), False), (MinimalAppendKV(), True)):
            store = SessionStore(backend)
            context = Context()
            await store.save_session("s1", context)
            context.create(Note(text="hello"), id="note:1")
            await store.save_session("s1", context)

            loaded = await store.load_session("s1")
            assert loaded is not None
            assert loaded.get("note:1") is not None
            assert isinstance(backend, MinimalAppendKV) is appends

    asyncio.run(scenario())


class MinimalGuardrail:
    name = "minimal"

    def check(self, data: Any, context: Context) -> GuardrailDecision:
        return GuardrailDecision(
            action="block", reason="blocked by minimal", guardrail=self.name
        )


class MinimalRedactor:
    def redact(self, text: str) -> str:
        return text.replace("secret", "[redacted]")


class MinimalQuotaStore:
    def __init__(self) -> None:
        self.data: dict[str, Any] = {}

    def get(self, key: str) -> Any:
        return self.data.get(key)

    def set(self, key: str, window: Any) -> None:
        self.data[key] = window


def test_small_structural_protocols_are_satisfied() -> None:
    guardrail = MinimalGuardrail()
    assert isinstance(guardrail, Guardrail)
    decision = GuardrailPolicy([guardrail]).evaluate(Note(text="x"), Context())
    assert decision.action == "block"

    redactor = MinimalRedactor()
    assert isinstance(redactor, Redactor)
    assert redactor.redact("a secret") == "a [redacted]"

    store = MinimalQuotaStore()
    tracker = QuotaTracker(Quota(max_tokens=10), store=store)
    tracker.record("tenant", tokens=4)
    assert tracker.usage("tenant").tokens == 4
    assert tracker.exceeded("tenant") is None


def test_scheduler_protocol_accepts_a_minimal_async_callable() -> None:
    seen: list[str] = []
    order: list[str] = []

    class MinimalScheduler:
        async def __call__(self, context: Context, work: list[Any]) -> list[Any]:
            seen.append("called")
            return list(reversed(work))

    class First(Group):
        async def run(self, event, context):
            order.append("first")
            return None

    class Second(Group):
        async def run(self, event, context):
            order.append("second")
            return None

    context = Context()
    runtime = Runtime(
        context,
        groups=[
            Group(First(), on=[Consume(Note)]),
            Group(Second(), on=[Consume(Note)]),
        ],
        scheduler=MinimalScheduler(),  # type: ignore[arg-type]
    )
    context.create(Note(text="x"))

    asyncio.run(runtime.arun())
    assert seen == ["called"]
    assert order == ["second", "first"]


def test_scheduler_factory_output_is_a_real_scheduler() -> None:
    from reactifact.scheduler import Scheduler, uncertainty_policy

    assert isinstance(uncertainty_policy(), Scheduler)
