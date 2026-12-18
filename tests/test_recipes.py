"""The recipes (reactive patterns) behave as documented when used directly."""

import asyncio
from pathlib import Path

from pydantic import BaseModel
from reactifact import ArtifactKey, Consume, Context, Effects, RuntimeResources
from reactifact._group import Group
from reactifact._step import Select, Step, StepInvocation
from reactifact.artifacts import Artifact
from reactifact.recipes import (
    StatusMachine,
    fan_out_sources,
    materialize_doc,
    search_sources,
    source_ref_id,
)
from reactifact.runtime import Runtime
from reactifact.sources import FileSystemSource, Source, SourceRef


class Job(BaseModel):
    query_id: str
    status: str = "pending"
    text: str = ""


class Doc(BaseModel):
    query_id: str
    path: str
    content: str


def build_pages(tmp_path) -> FileSystemSource:
    pages = Path(tmp_path) / "pages"
    pages.mkdir()
    (pages / "a.md").write_text(
        "vitamin D supplementation prevents colds.", encoding="utf-8"
    )
    (pages / "b.md").write_text("unrelated content about cars.", encoding="utf-8")
    return FileSystemSource(str(pages), source_id="papers")


def test_fan_out_sources_builds_owner_tagged_refs(tmp_path):
    """fan_out_sources writes idempotent refs into the produce's effects slot."""

    class Scout(Step):
        artifact_type = SourceRef

        async def run(self, call: StepInvocation):
            await fan_out_sources(
                call.context,
                "vitamin D nutritional supplementation",
                owner_id="job1",
                limit=2,
            )
            call.effects.create(Job(query_id="job1", text="scouted"), id="marker:job1")
            return None

    class Engine(Group):
        steps = [Scout(), Step(Job)]

    ctx = Context(resources=RuntimeResources(sources={"papers": build_pages(tmp_path)}))
    runtime = Runtime(ctx, groups=[Group(Engine(), on=(Consume(Job),))])
    ctx.create(Job(query_id="job1", status="pending"))
    asyncio.run(runtime.arun())

    refs = ctx.list_artifacts(SourceRef)
    assert refs
    assert all(r.data.metadata.get("owner_id") == "job1" for r in refs)
    assert all(r.data.query_id == "job1" for r in refs)
    assert all(r.id.startswith("ref:") for r in refs)
    # the effects slot compiled and committed both the refs and the marker
    assert ctx.get("marker:job1") is not None


def test_materialize_doc_builds_doc_with_provenance(tmp_path):
    """materialize_doc creates the doc + link in effects (resolved_from, §34)."""

    class Scout(Step):
        artifact_type = SourceRef

        async def run(self, call: StepInvocation):
            await fan_out_sources(
                call.context, "prevents colds", owner_id="q1", limit=1
            )
            return None

    class Resolver(Step):
        artifact_type = Doc

        async def run(self, call: StepInvocation):
            ref_art = call.trigger
            if ref_art is None or not isinstance(ref_art.data, SourceRef):
                return None

            def factory(_ctx: Context, _ref: Artifact[SourceRef], content: str) -> Doc:
                return Doc(
                    query_id=_ref.data.query_id,
                    path=_ref.data.locator,
                    content=content,
                )

            await materialize_doc(
                call.context, ref_art, factory, relation="resolved_from"
            )
            return None

    class Engine(Group):
        steps = [Scout(), Resolver()]

    ctx = Context(resources=RuntimeResources(sources={"papers": build_pages(tmp_path)}))
    runtime = Runtime(
        ctx,
        groups=[Group(Engine(), on=[Consume(Job), Consume(SourceRef)])],
    )
    ctx.create(Job(query_id="q1", status="pending"))
    asyncio.run(runtime.arun())

    docs = ctx.list_artifacts(Doc)
    assert docs
    doc = docs[0]
    assert doc.data.query_id == "q1"
    assert len(ctx.related(doc.id, relation="resolved_from")) == 1


class Fill(Step):
    artifact_type = Job

    async def run(self, call: StepInvocation):
        target = call.trigger
        if target is None:
            return None
        call.effects.update(target, text="filled")
        return None


class Survey(StatusMachine[Job]):
    terminal = frozenset({"done"})

    def next_status(self, state):
        jobs = state.all(Job)
        return "done" if jobs and any(j.data.text for j in jobs) else None


class Engine(Group):
    steps = [Fill(), Survey()]


def test_status_machine_advances_lifecycle():
    ctx = Context()
    runtime = Runtime(ctx, groups=[Group(Engine(), on=[Consume(Job)])])
    ctx.create(Job(query_id="q1", status="pending"))
    asyncio.run(runtime.arun())
    job = ctx.list_artifacts(Job)[0]
    assert job.data.status == "done"


# --------------------------------------------------------------------------- #
# recipes.cleanup — delete scratch artifacts once a terminal one exists (§24, §42)
# --------------------------------------------------------------------------- #


class Question(BaseModel):
    text: str


class Scratch(BaseModel):
    text: str


class Final(BaseModel):
    text: str


def test_ephemeral_cleanup_deletes_scratch_once_terminal_exists():
    from reactifact import Flow
    from reactifact.recipes.cleanup import add_prefixed_cleanup

    flow = Flow("cleanup")
    final = flow.input(Final)
    add_prefixed_cleanup(
        flow,
        source=final,
        scratch_prefixes=("scratch",),
        correlation_of=lambda artifact_id: (
            artifact_id[len("final:") :] if artifact_id.startswith("final:") else None
        ),
    )
    context = Context()
    context.create(Scratch(text="hello"), id="scratch:1")
    context.create(Final(text="HELLO"), id="final:1")
    asyncio.run(flow.compile(validate=False).runtime(context).arun())
    assert context.get("scratch:1") is None


def test_ephemeral_cleanup_is_idempotent_when_scratch_already_gone():
    from reactifact import Flow
    from reactifact.recipes.cleanup import add_prefixed_cleanup

    flow = Flow("cleanup")
    final = flow.input(Final)
    add_prefixed_cleanup(
        flow,
        source=final,
        scratch_prefixes=("scratch",),
        correlation_of=lambda artifact_id: (
            artifact_id[len("final:") :] if artifact_id.startswith("final:") else None
        ),
    )
    context = Context()
    context.create(Final(text="DIRECT"), id="final:missing")
    asyncio.run(flow.compile(validate=False).runtime(context).arun())
    assert context.get("scratch:missing") is None


# --------------------------------------------------------------------------- #
# recipes.identity — per-request data into a turn via a contextvar (§24, §42)
# --------------------------------------------------------------------------- #


class UserContext(BaseModel):
    uid: str


class RequestIdentity(BaseModel):
    session_id: str = ""
    user: UserContext


def test_seed_identity_writes_the_contextvar_value_as_an_artifact():
    import asyncio
    from contextvars import ContextVar

    from reactifact import Context, Flow
    from reactifact.recipes import add_seed_identity

    identity_var: ContextVar[UserContext | None] = ContextVar("identity", default=None)
    flow = Flow("identity")
    question = flow.input(Question)
    add_seed_identity(
        flow,
        source=question,
        identity_type=UserContext,
        identity_var=identity_var,
        identity_id="user_context",
    )
    ctx = Context()
    token = identity_var.set(UserContext(uid="alice"))
    try:
        ctx.create(Question(text="hi"))
        asyncio.run(flow.compile(validate=False).runtime(ctx).arun())
    finally:
        identity_var.reset(token)
    seeded = ctx.get("user_context")
    assert seeded is not None and seeded.data.uid == "alice"


def test_seed_request_reads_a_request_key_and_writes_a_fixed_id():
    import asyncio

    from reactifact import Context, Flow
    from reactifact.recipes import add_seed_request

    flow = Flow("identity")
    question = flow.input(Question)
    add_seed_request(
        flow,
        source=question,
        identity_type=UserContext,
        request_key="user",
        id="user_context",
    )
    ctx = Context()
    q = ctx.create(Question(text="hi"))
    asyncio.run(
        flow.compile(validate=False)
        .runtime(ctx)
        .arun(request={"user": UserContext(uid="alice")})
    )
    seeded = ctx.get("user_context")
    assert seeded is not None and seeded.data.uid == "alice"
    assert q.id


def test_seed_request_build_can_key_by_query_and_apply_a_fallback():
    import asyncio

    from reactifact import Context, Flow
    from reactifact.recipes import add_seed_request

    class TurnUser(BaseModel):
        uid: str
        session_id: str = ""
        query_id: str = ""

    class UserQuery(BaseModel):
        session_id: str

    user_key = ArtifactKey(TurnUser, prefix="turn-user", field="query_id")

    def build(query, request):
        user = request.get("user")
        if isinstance(user, TurnUser):
            return user.model_copy(
                update={"session_id": query.data.session_id, "query_id": query.id}
            )
        return TurnUser(
            uid=query.data.session_id or "unknown",
            session_id=query.data.session_id,
            query_id=query.id,
        )

    flow = Flow("identity")
    query_port = flow.input(UserQuery)
    add_seed_request(
        flow,
        source=query_port,
        identity_type=TurnUser,
        id=user_key,
        build=build,
    )
    ctx = Context()
    query = ctx.create(UserQuery(session_id="s1"))
    asyncio.run(flow.compile(validate=False).runtime(ctx).arun())
    seeded = ctx.get(user_key(query.id))
    assert seeded is not None
    assert seeded.data.uid == "s1"
    assert seeded.data.session_id == "s1"
    assert seeded.data.query_id == query.id


def test_seed_request_requires_exactly_one_source():
    import pytest
    from reactifact import Flow
    from reactifact.recipes import add_seed_request

    flow = Flow("identity")
    question = flow.input(Question)
    with pytest.raises(TypeError, match="build= or request_key="):
        add_seed_request(
            flow,
            source=question,
            identity_type=UserContext,
            id="user_context",
        )
    with pytest.raises(TypeError, match="not both"):
        add_seed_request(
            flow,
            source=question,
            identity_type=UserContext,
            id="user_context",
            build=lambda query, request: UserContext(uid="x"),
            request_key="user",
        )


def test_seed_identity_extracts_from_a_richer_envelope():
    import asyncio
    from contextvars import ContextVar

    from reactifact import Context, Flow
    from reactifact.recipes import add_seed_identity

    identity_var: ContextVar[RequestIdentity | None] = ContextVar(
        "identity", default=None
    )
    flow = Flow("identity")
    question = flow.input(Question)
    add_seed_identity(
        flow,
        source=question,
        identity_type=UserContext,
        identity_var=identity_var,
        identity_id="user_context",
        extract=lambda ri: ri.user,
    )
    ctx = Context()
    token = identity_var.set(
        RequestIdentity(session_id="s1", user=UserContext(uid="bob"))
    )
    try:
        ctx.create(Question(text="hi"))
        asyncio.run(flow.compile(validate=False).runtime(ctx).arun())
    finally:
        identity_var.reset(token)
    seeded = ctx.get("user_context")
    assert seeded is not None and seeded.data.uid == "bob"


def test_seed_identity_uses_the_fallback_when_the_contextvar_is_unset():
    import asyncio
    from contextvars import ContextVar

    from reactifact import Context, Flow
    from reactifact.recipes import add_seed_identity

    identity_var: ContextVar[UserContext | None] = ContextVar("identity", default=None)
    flow = Flow("identity")
    question = flow.input(Question)
    add_seed_identity(
        flow,
        source=question,
        identity_type=UserContext,
        identity_var=identity_var,
        identity_id="user_context",
        fallback=lambda: UserContext(uid="unknown"),
    )
    ctx = Context()
    ctx.create(Question(text="hi"))
    asyncio.run(flow.compile(validate=False).runtime(ctx).arun())
    seeded = ctx.get("user_context")
    assert seeded is not None and seeded.data.uid == "unknown"


def test_seed_identity_skips_the_write_when_unset_and_no_fallback():
    import asyncio
    from contextvars import ContextVar

    from reactifact import Context, Flow
    from reactifact.recipes import add_seed_identity

    identity_var: ContextVar[UserContext | None] = ContextVar("identity", default=None)
    flow = Flow("identity")
    question = flow.input(Question)
    add_seed_identity(
        flow,
        source=question,
        identity_type=UserContext,
        identity_var=identity_var,
        identity_id="user_context",
    )
    ctx = Context()
    ctx.create(Question(text="hi"))
    asyncio.run(flow.compile(validate=False).runtime(ctx).arun())
    assert ctx.get("user_context") is None


# --------------------------------------------------------------------------- #
# recipes.text — deterministic keyword scoring (§67)
# --------------------------------------------------------------------------- #


def test_keyword_score_english_ignores_stopwords():
    from reactifact.recipes import EN_STOPWORDS, keyword_score

    text = "How to set up authentication and handle sessions securely"
    assert keyword_score(text, "set up authentication") == 1.0
    assert keyword_score(text, "authentication sessions", stopwords=EN_STOPWORDS) >= 0.5
    assert keyword_score("unrelated page", "authentication") == 0.0
    assert keyword_score(text, "") == 0.0  # empty query → no score


def test_keyword_score_folds_english_plurals():
    from reactifact.recipes import keyword_score

    text = "Refunds are available within 14 days."
    # without folding, a singular query misses the plural in the text
    assert keyword_score(text, "refund") == 0.0
    assert keyword_score(text, "refund", fold_plurals=True) == 1.0
    # conservative: "status"/"class" are not naively de-pluralized
    assert keyword_score("status page", "status", fold_plurals=True) == 1.0
    assert keyword_score("policies apply", "policy", fold_plurals=True) == 1.0


def test_keyword_score_russian_stems_match_inflections():
    from reactifact.recipes import keyword_score

    # «аутентификацию» and «аутентификация» share the stem «аутентификац»
    score = keyword_score("Установка аутентификации", "аутентификацию", use_stems=True)
    assert score == 1.0
    plain = keyword_score("Установка аутентификации", "аутентификацию", use_stems=False)
    assert plain == 0.0  # without stems the inflections do not match


def test_stem_words_splits_cyrillic_and_latin():
    from reactifact.recipes import stem_words

    stems = stem_words("Ремонт комнаты и kitchen")
    assert "ремонт" in stems
    assert "комнат" in stems
    assert "kitchen" in stems


# --------------------------------------------------------------------------- #
# recipes.rollback — change → rebuild (§22/§24)
# --------------------------------------------------------------------------- #

_FIELD_STAGES = {
    "room": "collect",
    "style": "design_choice",
    "area": "plan",
    "budget": "estimate",
}
_STAGE_ORDER = ("collect", "design_choice", "plan", "estimate")


class _Proj(BaseModel):
    room: str | None = None
    style: str | None = None
    area: float | None = None
    budget: float | None = None


def test_changed_fields_ignores_unknown_none():
    from reactifact.recipes import changed_fields

    old = _Proj(room="kitchen", budget=100)
    new = _Proj(room="bathroom", budget=None)  # budget unknown → not a change
    assert changed_fields(old, new) == {"room"}


def test_earliest_stage_routes_to_the_first_affected():
    from reactifact.recipes import earliest_stage

    assert (
        earliest_stage({"style"}, field_stages=_FIELD_STAGES, order=_STAGE_ORDER)
        == "design_choice"
    )
    assert (
        earliest_stage(
            {"area", "budget"}, field_stages=_FIELD_STAGES, order=_STAGE_ORDER
        )
        == "plan"
    )
    assert earliest_stage(set(), field_stages=_FIELD_STAGES, order=_STAGE_ORDER) is None


def test_downstream_fields_reset_inclusive_suffix():
    from reactifact.recipes import downstream_fields

    resets = downstream_fields("plan", field_stages=_FIELD_STAGES, order=_STAGE_ORDER)
    assert resets == frozenset(
        {"area", "budget"}
    )  # plan + estimate stay, upstream is kept


def test_fan_out_sources_as_artifacts_then_materialize_doc(tmp_path):
    """`as_artifacts=True` gives handles that materialize_doc can link directly."""

    class ScoutResolve(Step):
        produces = (SourceRef, Doc)
        select = (Consume(Job),)

        async def run(self, call: StepInvocation) -> None:
            handles = await fan_out_sources(
                call.context,
                "prevents colds",
                owner_id="handles",
                limit=1,
                as_artifacts=True,
            )
            assert handles
            await materialize_doc(
                call.context,
                handles[0],
                doc_type=Doc,
                text_field="content",
                field_map={"path": "locator"},
            )
            return None

    ctx = Context(resources=RuntimeResources(sources={"papers": build_pages(tmp_path)}))
    ctx.create(Job(query_id="handles", status="pending"))
    runtime = Runtime(ctx, steps=[ScoutResolve()])
    asyncio.run(runtime.arun())

    docs = ctx.list_artifacts(Doc)
    assert len(docs) == 1
    assert docs[0].data.query_id == "handles"
    assert docs[0].data.content
    assert ctx.related(docs[0].id, relation="materialized_from")


class CountingSource(Source):
    def __init__(self) -> None:
        super().__init__("count")
        self.calls = 0

    async def resolve(self, ref: SourceRef) -> str:
        self.calls += 1
        return "payload"


def test_materialize_doc_reuses_an_existing_document():
    source = CountingSource()

    class First(Step):
        produces = (SourceRef, Doc)
        select = (Consume(Job),)

        async def run(self, call: StepInvocation) -> None:
            await materialize_doc(
                call.context,
                SourceRef(source_id="count", locator="x"),
                doc_type=Doc,
                text_field="content",
                field_map={"path": "locator"},
                refresh=False,
            )
            return None

    class Again(Step):
        produces = (SourceRef, Doc)
        select = (Consume(Doc),)

        async def run(self, call: StepInvocation) -> None:
            await materialize_doc(
                call.context,
                SourceRef(source_id="count", locator="x"),
                doc_type=Doc,
                text_field="content",
                field_map={"path": "locator"},
                refresh=False,
            )
            return None

    ctx = Context(resources=RuntimeResources(sources={"count": source}))
    ctx.create(Job(query_id="reuse", status="pending"))
    asyncio.run(Runtime(ctx, steps=[First(), Again()]).arun())

    assert source.calls == 1
    assert len(ctx.list_artifacts(Doc)) == 1


def test_materialize_doc_reports_a_missing_source():
    errors: list[tuple[SourceRef, BaseException | None]] = []

    class Missing(Step):
        produces = (Doc,)
        select = (Consume(Job),)

        async def run(self, call: StepInvocation) -> None:
            result = await materialize_doc(
                call.context,
                SourceRef(source_id="missing", locator="x"),
                doc_type=Doc,
                text_field="content",
                on_error=lambda ref, exc: errors.append((ref, exc)),
            )
            assert result is None
            return None

    ctx = Context(resources=RuntimeResources())
    ctx.create(Job(query_id="missing", status="pending"))
    asyncio.run(Runtime(ctx, steps=[Missing()]).arun())

    assert errors
    assert errors[0][0].source_id == "missing"
    assert errors[0][1] is None


def test_status_machine_from_funcs_and_state_status():
    transitions: list[tuple[str, str, str]] = []
    machine = StatusMachine.from_funcs(
        artifact_type=Job,
        terminal={"done"},
        next_status=lambda state: "done" if state.status == "pending" else None,
        on_transition=lambda ctx, key, old, new: transitions.append((key, old, new)),
    )
    group = Group(Group("status", steps=[machine]), on=[Consume(Job)])
    ctx = Context()
    ctx.create(Job(query_id="func", status="pending"))
    asyncio.run(Runtime(ctx, groups=[group]).arun())

    assert ctx.list_artifacts(Job)[0].data.status == "done"
    assert transitions == [("func", "pending", "done")]


def test_status_machine_builds_an_agent_with_explicit_consumes():
    machine = StatusMachine.from_funcs(
        artifact_type=Job,
        terminal={"done"},
        next_status=lambda state: "done" if state.status == "pending" else None,
        select=Select[Job],
    )

    agent = Group(Group("status-agent", steps=[machine]), on=[Consume(Job)])

    assert agent.name == "status-agent"
    assert agent.steps == [machine]
    assert [consume.artifact_type for consume in agent.consumes or ()] == [Job]


def test_status_machine_advances_the_latest_target_for_a_key():
    machine = StatusMachine.from_funcs(
        artifact_type=Job,
        next_status=lambda state: (
            "done" if state.target.data.text == "newest" else None
        ),
    )
    group = Group(Group("status", steps=[machine]), on=[Consume(Job)])
    ctx = Context()
    first = ctx.create(Job(query_id="same", status="pending", text="old"))
    second = ctx.create(Job(query_id="same", status="pending", text="newest"))
    asyncio.run(Runtime(ctx, groups=[group]).arun())

    assert ctx.get(first.id).data.status == "pending"
    assert ctx.get(second.id).data.status == "done"


def test_status_machine_scopes_inputs_through_owner_key():
    class KeyedJob(BaseModel):
        key: str
        status: str = "pending"

    class Marker(BaseModel):
        key: str

    class KeyedMachine(StatusMachine[KeyedJob]):
        def owner_key(self, artifact):
            return artifact.data.key

        def next_status(self, state):
            return "done" if state.any(Marker) else None

    group = Group(
        Group(
            "keyed-status",
            steps=[KeyedMachine()],
        ),
        on=[Consume(KeyedJob), Consume(Marker)],
    )
    ctx = Context()
    ctx.create(KeyedJob(key="k1"))
    ctx.create(Marker(key="k1"))
    asyncio.run(Runtime(ctx, groups=[group]).arun())

    assert ctx.latest(KeyedJob).data.status == "done"


def test_search_sources_is_pure(tmp_path):
    ctx = Context(resources=RuntimeResources(sources={"papers": build_pages(tmp_path)}))

    refs = asyncio.run(search_sources(ctx, "vitamin D", owner_id="job1", limit=2))

    assert refs
    assert all(ref.metadata.get("owner_id") == "job1" for ref in refs)
    assert ctx.list_artifacts(SourceRef) == []  # no effects written


def test_source_ref_id_is_stable(tmp_path):
    ref = SourceRef(source_id="papers", locator="a.md")
    assert source_ref_id(ref, "job1") == f"ref:{ref.stable_id()}:job1"


def test_fan_out_sources_accepts_an_explicit_effect_slot(tmp_path):
    ctx = Context(resources=RuntimeResources(sources={"papers": build_pages(tmp_path)}))
    slot = Effects(ctx)

    refs = asyncio.run(fan_out_sources(ctx, "vitamin D", owner_id="job1", effects=slot))

    assert refs
    assert slot.operations  # the refs were queued in the explicit slot
