"""`reactifact.recipes.memory` — bounded conversation memory (§27, §37).

`WindowSummarizer` replaces the hand-rolled Summarize step that used to live
only in `examples/summarize/main.py`; `WindowPruner` is the standalone pruning
tool, and `RollingDigestSummarizer` is the folding + pruning recipe.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from pydantic import BaseModel
from reactifact import DERIVED_FROM, Artifact, Context, Flow, RuntimeResources
from reactifact.contracts import describe_contracts
from reactifact.recipes import (
    add_rolling_digest_summarizer,
    add_window_pruner,
    add_window_summarizer,
)
from reactifact.runtime import Runtime


class Msg(BaseModel):
    role: str
    text: str


class Question(BaseModel):
    text: str


class FinalResponse(BaseModel):
    text: str


class Summary(BaseModel):
    round: int
    text: str


class Digest(BaseModel):
    text: str


class Done(BaseModel):
    text: str


def _done(final: FinalResponse) -> Done:
    return Done(text=final.text)


def _build(round_no: int, text: str) -> Summary:
    return Summary(round=round_no, text=text)


def _build_digest(text: str) -> Digest:
    return Digest(text=text)


async def _offline_summarize(resources: RuntimeResources, history: str) -> str | None:
    return None  # forces the fallback path, deterministic and offline


async def _offline_digest(
    resources: RuntimeResources, previous: str, stale: list[Artifact[Any]]
) -> str | None:
    return None  # forces the fallback path, deterministic and offline


async def _own_render_digest(
    resources: RuntimeResources, previous: str, stale: list[Artifact[Any]]
) -> str | None:
    # Stands in for a caller with its own role/content prompt builder — the
    # recipe hands over raw artifacts so this can inspect `.data` per type
    # instead of round-tripping through a pre-rendered string.
    parts = [f"{type(a.data).__name__}:{a.data.text}" for a in stale]
    return f"{previous};{','.join(parts)}" if previous else ",".join(parts)


def _flow(*, window: int = 4, every: int = 2) -> Flow:
    flow = Flow("memory")
    message = flow.input(Msg)
    add_window_summarizer(
        flow,
        source=message,
        artifact_type=Summary,
        summarize=_offline_summarize,
        build=_build,
        window=window,
        every=every,
        name="memory",
    )
    return flow


def _prune_flow(*, keep: int = 4) -> Flow:
    flow = Flow("prune")
    message = flow.input(Msg)
    add_window_pruner(flow, source=message, keep=keep, name="prune")
    return flow


def _run(messages: list[str], *, every: int = 2) -> Context:
    async def _arun() -> Context:
        ctx = Context()
        runtime = Runtime(ctx, groups=_flow(every=every).groups)
        for i, text in enumerate(messages):
            ctx.create(Msg(role="user" if i % 2 == 0 else "assistant", text=text))
            await runtime.arun()
        return ctx

    return asyncio.run(_arun())


def _run_prune(messages: list[str], *, keep: int = 4) -> Context:
    async def _arun() -> Context:
        ctx = Context()
        runtime = Runtime(ctx, groups=_prune_flow(keep=keep).groups)
        for text in messages:
            ctx.create(Msg(role="user", text=text))
            await runtime.arun()
        return ctx

    return asyncio.run(_arun())


def test_summarizes_every_n_messages_with_stable_round_ids():
    ctx = _run([f"msg {i}" for i in range(4)])
    summaries = sorted(ctx.list_artifacts(Summary), key=lambda s: s.data.round)
    assert [s.data.round for s in summaries] == [1, 2]
    assert ctx.get("summary:1") is not None
    assert ctx.get("summary:2") is not None


def test_summarizer_keeps_producing_rounds_without_a_pruner():
    ctx = _run([f"msg {i}" for i in range(20)], every=4)
    summaries = sorted(ctx.list_artifacts(Summary), key=lambda s: s.data.round)
    assert [s.data.round for s in summaries] == [1, 2, 3, 4, 5]


def test_summarizer_handles_a_batch_of_new_messages():
    async def _arun() -> Context:
        ctx = Context()
        runtime = Runtime(ctx, groups=_flow(every=4).groups)
        for i in range(5):
            ctx.create(Msg(role="user", text=f"m{i}"))
        await runtime.arun()
        for i in range(5, 9):
            ctx.create(Msg(role="user", text=f"m{i}"))
        await runtime.arun()
        return ctx

    ctx = asyncio.run(_arun())
    summaries = sorted(ctx.list_artifacts(Summary), key=lambda s: s.data.round)
    assert [s.data.round for s in summaries] == [1, 2]


def test_offline_summarizer_produces_honest_fallback_text():
    ctx = _run(["hello", "world"])
    summary = ctx.get("summary:1")
    assert summary is not None
    assert summary.data.text.startswith("(offline memory)")


def test_pruner_keeps_only_the_window():
    ctx = _run_prune([f"msg {i}" for i in range(10)])
    assert len(ctx.list_artifacts(Msg)) == 4  # keep=4


def test_pruner_alone_bounds_messages_without_a_summarizer():
    async def _arun() -> Context:
        ctx = Context()
        flow = Flow("prune-only")
        message = flow.input(Msg)
        add_window_pruner(flow, source=message, keep=2, name="prune-only")
        runtime = Runtime(ctx, groups=flow.groups)
        for i in range(5):
            ctx.create(Msg(role="user", text=f"m{i}"))
            await runtime.arun()
        return ctx

    ctx = asyncio.run(_arun())
    assert len(ctx.list_artifacts(Msg)) == 2
    remaining = sorted(ctx.list_artifacts(Msg), key=lambda m: m.data.text)
    assert [m.data.text for m in remaining] == ["m3", "m4"]


def test_no_summary_before_the_first_round_completes():
    ctx = _run(["only one message"])
    assert ctx.list_artifacts(Summary) == []


def test_memory_contracts_show_deletes_not_false_producers():
    groups = [*_flow().groups, *_prune_flow().groups, *_digest_flow().groups]
    report = describe_contracts(groups)
    by_name = {group.name: group for group in report.agents}

    assert "Msg" not in by_name["memory"].produces
    assert "Msg" not in by_name["prune"].produces
    assert by_name["prune"].deletes == ("Msg",)

    digest = by_name["digest"]
    assert "Digest" in digest.produces
    assert "Msg" not in digest.produces
    assert digest.deletes == ("Msg",)


def test_memory_configuration_is_validated():
    flow = Flow("memory")
    message = flow.input(Msg)
    with pytest.raises(ValueError, match="window"):
        add_window_summarizer(
            flow,
            source=message,
            artifact_type=Summary,
            summarize=_offline_summarize,
            build=_build,
            window=0,
        )
    with pytest.raises(ValueError, match="every"):
        add_window_summarizer(
            flow,
            source=message,
            artifact_type=Summary,
            summarize=_offline_summarize,
            build=_build,
            every=0,
        )
    with pytest.raises(ValueError, match="keep"):
        add_window_pruner(flow, source=message, keep=-1)
    with pytest.raises(ValueError, match="window"):
        add_rolling_digest_summarizer(
            flow,
            source=message,
            artifact_type=Digest,
            summarize=_offline_digest,
            build=_build_digest,
            window=-1,
        )
    with pytest.raises(ValueError, match="trigger"):
        add_rolling_digest_summarizer(
            flow,
            source=message,
            artifact_type=Digest,
            summarize=_offline_digest,
            build=_build_digest,
            trigger=0,
        )
    with pytest.raises(ValueError, match="trigger"):
        add_rolling_digest_summarizer(
            flow,
            source=message,
            artifact_type=Digest,
            summarize=_offline_digest,
            build=_build_digest,
            window=8,
            trigger=4,
        )
    with pytest.raises(ValueError, match="digest_id"):
        add_rolling_digest_summarizer(
            flow,
            source=message,
            artifact_type=Digest,
            summarize=_offline_digest,
            build=_build_digest,
            digest_id="",
        )
    with pytest.raises(TypeError, match="source"):
        add_window_pruner(
            flow,
            source=[message, "not-a-type"],
            keep=1,  # type: ignore[list-item]
        )


def _digest_flow(*, window: int = 4, trigger: int = 6) -> Flow:
    flow = Flow("digest")
    message = flow.input(Msg)
    add_rolling_digest_summarizer(
        flow,
        source=message,
        artifact_type=Digest,
        summarize=_offline_digest,
        build=_build_digest,
        window=window,
        trigger=trigger,
        name="digest",
    )
    return flow


def _run_digest(messages: list[str], *, window: int = 4, trigger: int = 6) -> Context:
    async def _arun() -> Context:
        ctx = Context()
        runtime = Runtime(
            ctx, groups=_digest_flow(window=window, trigger=trigger).groups
        )
        for i, text in enumerate(messages):
            ctx.create(Msg(role="user" if i % 2 == 0 else "assistant", text=text))
            await runtime.arun()
        return ctx

    return asyncio.run(_arun())


def test_digest_keeps_only_the_window_raw():
    ctx = _run_digest([f"msg {i}" for i in range(10)], window=4, trigger=6)
    assert len(ctx.list_artifacts(Msg)) == 4
    remaining = sorted(ctx.list_artifacts(Msg), key=lambda m: m.data.text)
    assert [m.data.text for m in remaining] == ["msg 6", "msg 7", "msg 8", "msg 9"]


def test_digest_folds_stale_messages_and_grows():
    ctx = _run_digest([f"msg {i}" for i in range(10)], window=4, trigger=6)
    digest = ctx.get("digest")
    assert digest is not None
    assert "msg 0" in digest.data.text
    assert "msg 3" in digest.data.text  # folded in the second round too


def test_digest_offline_fallback_carries_previous_text_forward():
    ctx = _run_digest([f"msg {i}" for i in range(10)], window=4, trigger=6)
    digest = ctx.get("digest")
    assert digest is not None
    assert digest.data.text.count("(offline memory)") == 2  # two folds happened


def test_no_digest_before_trigger_is_reached():
    ctx = _run_digest([f"msg {i}" for i in range(5)], window=4, trigger=6)
    assert ctx.get("digest") is None
    assert len(ctx.list_artifacts(Msg)) == 5


def test_digest_merges_multiple_message_types_and_calls_own_render():
    async def _arun() -> Context:
        ctx = Context()
        flow = Flow("digest-multi")
        question = flow.input(Question)
        response = flow.input(FinalResponse)
        add_rolling_digest_summarizer(
            flow,
            source=[question, response],
            artifact_type=Digest,
            summarize=_own_render_digest,
            build=_build_digest,
            window=4,
            trigger=6,
            name="digest-multi",
        )
        runtime = Runtime(ctx, groups=flow.groups)
        for i in range(10):
            if i % 2 == 0:
                ctx.create(Question(text=f"q{i}"))
            else:
                ctx.create(FinalResponse(text=f"r{i}"))
            await runtime.arun()
        return ctx

    ctx = asyncio.run(_arun())
    remaining_questions = ctx.list_artifacts(Question)
    remaining_responses = ctx.list_artifacts(FinalResponse)
    assert len(remaining_questions) + len(remaining_responses) == 4
    digest = ctx.get("digest")
    assert digest is not None
    assert "Question:q0" in digest.data.text
    assert "FinalResponse:r1" in digest.data.text


def test_pruner_bounds_multiple_message_types():
    async def _arun() -> Context:
        ctx = Context()
        flow = Flow("prune-multi")
        question = flow.input(Question)
        response = flow.input(FinalResponse)
        add_window_pruner(
            flow,
            source=[question, response],
            keep=4,
            name="prune-multi",
        )
        runtime = Runtime(ctx, groups=flow.groups)
        for i in range(10):
            if i % 2 == 0:
                ctx.create(Question(text=f"q{i}"))
            else:
                ctx.create(FinalResponse(text=f"r{i}"))
            await runtime.arun()
        return ctx

    ctx = asyncio.run(_arun())
    total = len(ctx.list_artifacts(Question)) + len(ctx.list_artifacts(FinalResponse))
    assert total == 4


def test_summarizer_merges_multiple_message_types():
    async def _arun() -> Context:
        ctx = Context()
        flow = Flow("summarize-multi")
        question = flow.input(Question)
        response = flow.input(FinalResponse)
        add_window_summarizer(
            flow,
            source=[question, response],
            artifact_type=Summary,
            summarize=_offline_summarize,
            build=_build,
            window=4,
            every=2,
            name="summarize-multi",
        )
        runtime = Runtime(ctx, groups=flow.groups)
        for i in range(4):
            if i % 2 == 0:
                ctx.create(Question(text=f"q{i}"))
            else:
                ctx.create(FinalResponse(text=f"r{i}"))
            await runtime.arun()
        return ctx

    ctx = asyncio.run(_arun())
    summaries = sorted(ctx.list_artifacts(Summary), key=lambda s: s.data.round)
    assert [s.data.round for s in summaries] == [1, 2]


def test_memory_recipes_accept_provenance_in_init() -> None:
    flow = Flow("provenance")
    message = flow.input(Msg)
    window = add_window_summarizer(
        flow,
        source=message,
        artifact_type=Summary,
        summarize=_offline_summarize,
        build=_build,
        provenance=DERIVED_FROM,
    )
    assert window.node is not None
    assert window.node.spec.provenance == DERIVED_FROM

    digest = add_rolling_digest_summarizer(
        flow,
        source=message,
        artifact_type=Digest,
        summarize=_offline_digest,
        build=_build_digest,
        provenance=DERIVED_FROM,
    )
    assert digest.node is not None
    assert digest.node.spec.provenance == DERIVED_FROM

    pruner = add_window_pruner(flow, source=message, provenance=True)
    assert pruner.spec.provenance is True

    default = add_rolling_digest_summarizer(
        flow,
        source=message,
        artifact_type=Digest,
        summarize=_offline_digest,
        build=_build_digest,
        name="default-digest",
    )
    assert default.node is not None
    assert default.node.spec.provenance is None


def test_digest_provenance_links_created_digest_to_trigger() -> None:
    flow = Flow("digest-prov")
    message = flow.input(Msg)
    add_rolling_digest_summarizer(
        flow,
        source=message,
        artifact_type=Digest,
        summarize=_offline_digest,
        build=_build_digest,
        window=4,
        trigger=6,
        provenance=DERIVED_FROM,
        name="digest-prov",
    )

    async def _arun() -> tuple[Context, list[str]]:
        ctx = Context()
        runtime = flow.compile(validate=False).runtime(ctx)
        ids: list[str] = []
        for i in range(8):
            created = ctx.create(Msg(role="user", text=f"msg {i}"))
            ids.append(created.id)
            await runtime.arun()
        return ctx, ids

    ctx, ids = asyncio.run(_arun())
    targets = [artifact.id for artifact in ctx.related("digest", "derived_from")]
    # The fold fires when the 7th message arrives (trigger=6).
    assert targets == [ids[6]]


def test_pruner_wakes_on_subclasses_via_port_subclasses():
    class BaseMsg(BaseModel):
        text: str

    class ChildMsg(BaseMsg):
        pass

    flow = Flow("subclasses")
    message = flow.input(BaseMsg).subclasses()
    add_window_pruner(flow, source=message, keep=1)
    ctx = Context()
    for i in range(3):
        ctx.create(ChildMsg(text=f"m{i}"))
    asyncio.run(flow.compile(validate=False).runtime(ctx).arun())
    remaining = ctx.list_artifacts(ChildMsg)
    assert [artifact.data.text for artifact in remaining] == ["m2"]


def test_digest_explicit_message_types_decouples_wake_from_collection():
    flow = Flow("digest-explicit")
    flow.input(Question)
    final = flow.input(FinalResponse)
    add_rolling_digest_summarizer(
        flow,
        source=final,
        message_types=[Question, FinalResponse],
        artifact_type=Digest,
        summarize=_own_render_digest,
        build=_build_digest,
        window=2,
        trigger=3,
        name="digest-explicit",
    )
    done = flow.node(_done, inputs={"final": final}, name="done")
    flow.output(done)

    async def _arun() -> Context:
        ctx = Context()
        runtime = flow.compile(validate=False).runtime(ctx)
        ctx.create(Question(text="q0"))
        await runtime.arun()
        assert ctx.get("digest") is None  # wake port is FinalResponse, not Question

        for i in range(5):
            ctx.create(Question(text=f"q{i}"))
            ctx.create(FinalResponse(text=f"r{i}"))
            await runtime.arun()
        return ctx

    ctx = asyncio.run(_arun())
    digest = ctx.get("digest")
    assert digest is not None
    assert "Question:q0" in digest.data.text
    assert "FinalResponse:r0" in digest.data.text
    remaining = [
        *ctx.list_artifacts(Question),
        *ctx.list_artifacts(FinalResponse),
    ]
    assert len(remaining) == 2


def test_pruner_and_summarizer_accept_explicit_message_types():
    async def _run() -> tuple[Context, Context]:
        prune_flow = Flow("prune-explicit")
        prune_flow.input(Question)
        final = prune_flow.input(FinalResponse)
        add_window_pruner(
            prune_flow,
            source=final,
            message_types=[Question, FinalResponse],
            keep=1,
            name="prune-explicit",
        )
        prune_done = prune_flow.node(_done, inputs={"final": final}, name="done")
        prune_flow.output(prune_done)

        ctx = Context()
        runtime = prune_flow.compile(validate=False).runtime(ctx)
        ctx.create(Question(text="q0"))
        await runtime.arun()
        assert len(ctx.list_artifacts(Question)) == 1  # not woken by Question
        ctx.create(FinalResponse(text="r0"))
        await runtime.arun()
        assert not ctx.list_artifacts(Question)
        assert len(ctx.list_artifacts(FinalResponse)) == 1

        summarize_flow = Flow("summarize-explicit")
        summarize_flow.input(Question)
        final2 = summarize_flow.input(FinalResponse)
        add_window_summarizer(
            summarize_flow,
            source=final2,
            message_types=[Question, FinalResponse],
            artifact_type=Summary,
            summarize=_offline_summarize,
            build=_build,
            window=2,
            every=2,
            name="summarize-explicit",
        )
        summarize_done = summarize_flow.node(
            _done, inputs={"final": final2}, name="done"
        )
        summarize_flow.output(summarize_done)
        ctx2 = Context()
        runtime2 = summarize_flow.compile(validate=False).runtime(ctx2)
        ctx2.create(Question(text="only-q"))
        await runtime2.arun()
        assert not ctx2.list_artifacts(Summary)
        ctx2.create(FinalResponse(text="then-r"))
        await runtime2.arun()
        return ctx, ctx2

    _pruned, summarized = asyncio.run(_run())
    summaries = summarized.list_artifacts(Summary)
    assert len(summaries) == 1
    assert "only-q" in summaries[0].data.text
    assert "then-r" in summaries[0].data.text


def test_memory_recipes_validate_explicit_message_types():
    flow = Flow("bad-types")
    final = flow.input(FinalResponse)
    with pytest.raises(ValueError, match="message_type"):
        add_window_pruner(flow, source=final, message_types=[], keep=1)
    with pytest.raises(TypeError, match="message_type"):
        add_window_summarizer(
            flow,
            source=final,
            message_types=["not-a-type"],  # type: ignore[list-item]
            artifact_type=Summary,
            summarize=_offline_summarize,
            build=_build,
        )
    with pytest.raises(TypeError, match="message_type"):
        add_rolling_digest_summarizer(
            flow,
            source=final,
            message_types=["not-a-type"],  # type: ignore[list-item]
            artifact_type=Digest,
            summarize=_offline_digest,
            build=_build_digest,
        )
