"""The execution contract: event-loop inline sync nodes and per-turn contextvars.

See `docs/en/scheduler-semantics.md` section 5 and the "Event loop" note.
"""

from __future__ import annotations

import asyncio
import threading

from pydantic import BaseModel
from reactifact import (
    Application,
    CurrentRequest,
    Flow,
    Invocation,
    current_invocation,
)
from reactifact.effects import current_effects
from reactifact.request import current_request


class Question(BaseModel):
    text: str


class Reply(BaseModel):
    text: str


class SyncProbe(BaseModel):
    text: str


def _concurrent_flow(seen: list[tuple[str, str, str, int, bool]]) -> Application:
    async def work(q: Question, request: CurrentRequest) -> Reply:
        tenant_before = str(request.get("tenant"))
        task = asyncio.current_task()
        await asyncio.sleep(0)
        invocation = current_invocation()
        effects = current_effects()
        await asyncio.sleep(0)
        seen.append(
            (
                tenant_before,
                str(request.get("tenant")),
                invocation.id if invocation is not None else "",
                id(effects),
                task is asyncio.current_task(),
            )
        )
        return Reply(text=f"{tenant_before}:{q.text}")

    flow = Flow("concurrent-turns")
    question = flow.input(Question)
    out = flow.node(work, inputs={"q": question}, name="work")
    flow.output(out)
    return flow.compile()


def test_parallel_turns_isolate_request_invocation_and_effects() -> None:
    seen: list[tuple[str, str, str, int, bool]] = []
    app = _concurrent_flow(seen)

    async def scenario():
        assert dict(current_request()) == {}
        results = await asyncio.gather(
            app.arun(
                Question(text="one"),
                request={"tenant": "acme"},
                invocation=Invocation.new(id="inv-1"),
            ),
            app.arun(
                Question(text="two"),
                request={"tenant": "globex"},
                invocation=Invocation.new(id="inv-2"),
            ),
        )
        assert dict(current_request()) == {}
        return results

    first, second = asyncio.run(scenario())

    first_reply = first.latest(Reply)
    second_reply = second.latest(Reply)
    assert first_reply is not None and second_reply is not None
    assert {first_reply.data.text, second_reply.data.text} == {
        "acme:one",
        "globex:two",
    }
    assert len(seen) == 2
    assert all(before == after for before, after, *_ in seen)
    assert {invocation for _, _, invocation, *_ in seen} == {"inv-1", "inv-2"}
    assert len({effects_id for _, _, _, effects_id, _ in seen}) == 2
    assert all(on_same_task for *_, on_same_task in seen)


def test_sync_node_runs_inline_on_the_event_loop_thread() -> None:
    def probe(q: Question, request: CurrentRequest) -> SyncProbe:
        return SyncProbe(
            text=f"{threading.get_ident()}:{request.get('tenant')}:{q.text}"
        )

    flow = Flow("sync-node")
    question = flow.input(Question)
    out = flow.node(probe, inputs={"q": question}, name="probe")
    flow.output(out)
    app = flow.compile()

    async def scenario():
        loop_thread = threading.get_ident()
        result = await app.arun(
            Question(text="hello"),
            request={"tenant": "acme"},
        )
        return loop_thread, result

    loop_thread, result = asyncio.run(scenario())
    answer = result.latest(SyncProbe)
    assert answer is not None
    thread_id, tenant, text = answer.data.text.split(":")
    assert int(thread_id) == loop_thread
    assert tenant == "acme"
    assert text == "hello"
