import asyncio

import pytest
from examples.devops.agents import FLOW
from examples.devops.agents.common import explicit_target, route_target
from examples.devops.guardrails import (
    ProductionChangeGuardrail,
    SecretRedactionGuardrail,
    devops_guardrail_policy,
    screen,
)
from examples.devops.models import (
    ChatReply,
    GitlabReport,
    K8sProblem,
    K8sReport,
    UserMsg,
)
from examples.devops.resources import build_resources
from examples.devops.tools import CALLS, register_clients
from reactifact import Budget, Context, PendingQuestion, RuntimeResources
from reactifact.checkpoints import FileKVBackend
from reactifact.guardrails import GuardrailViolation
from reactifact.providers import LLMProvider, LLMRequest, LLMResponse
from reactifact.recipes import MemoryStore
from reactifact.runtime import Runtime


class ScriptedLLM(LLMProvider):
    """The LLM "decides" which tool to call and when to answer."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []

    async def complete(self, request: LLMRequest) -> LLMResponse:
        self.requests.append(request)
        text = self.responses.pop(0) if self.responses else "{}"
        return LLMResponse(text=text)

    async def stream(self, request):
        yield LLMResponse(text="")


_ROUTING_NAMES = {"route", "k8s", "gitlab", "ansible", "reply"}


def _routing_groups():
    """Only the router + branch cases (no specialist tool recipes)."""
    return [group for group in FLOW.groups if group.name in _ROUTING_NAMES]


def build_runtime(llm):
    resources = register_clients(RuntimeResources(llm=llm))
    ctx = Context(resources=resources)
    runtime = Runtime(
        ctx,
        groups=[group for group in FLOW.groups if group.name != "memory"],
        budget=Budget(max_runs=200, max_tool_calls=12),
    )
    return ctx, runtime


def replies_for(ctx, query_id):
    return [r for r in ctx.list_artifacts(ChatReply) if r.data.query_id == query_id]


def test_explicit_system_name_overrides_memory_biased_llm_route():
    assert explicit_target("GitLab pipeline status") == "gitlab"
    assert explicit_target("почему падает под в кластере?") is None
    assert explicit_target("k8s or gitlab?") is None

    llm = ScriptedLLM(['{"target":"k8s"}'])
    assert asyncio.run(route_target(llm, "GitLab pipeline status")) == "gitlab"
    llm2 = ScriptedLLM(['{"target":"gitlab"}'])
    assert asyncio.run(route_target(llm2, "статус gitlab и пайплайна")) == "gitlab"


def test_gitlab_question_not_misrouted_by_k8s_memory_or_llm_noise():
    CALLS.clear()
    llm = ScriptedLLM(
        [
            '{"target":"k8s"}',  # noisy model decision despite the named system
            '{"type":"tool_call","tool":"gitlab_pipeline","args":{"project":"payments"}}',
            '{"type":"answer","text":"GitLab pipeline #4821 failed at deploy."}',
        ]
    )
    ctx, runtime = build_runtime(llm)
    msg = ctx.create(UserMsg(text="GitLab pipeline status"))
    asyncio.run(runtime.arun())
    assert ctx.list_artifacts(K8sProblem) == []
    replies = replies_for(ctx, msg.id)
    assert len(replies) == 1
    assert "4821" in replies[0].data.text
    assert CALLS["gitlab_pipeline"] == 1


def test_router_filters_memory_to_explicit_system_and_ignores_poison(tmp_path):
    memory = MemoryStore(
        FileKVBackend(str(tmp_path / "memory")), namespace="user:admin1"
    )
    asyncio.run(
        memory.put(
            "report:k8s-stale",
            text="STALE_K8S_REPORT GitLab pipeline status was checked as pods",
            tags={"kind": "report", "system": "k8s"},
        )
    )
    asyncio.run(
        memory.put(
            "report:gitlab-ok",
            text="GITLAB_REPORT pipeline failed at deploy",
            tags={"kind": "report", "system": "gitlab"},
        )
    )
    llm = ScriptedLLM(
        [
            '{"target":"k8s"}',  # memory-biased/noisy model answer
            '{"type":"tool_call","tool":"gitlab_pipeline","args":{"project":"payments"}}',
            '{"type":"answer","text":"GitLab pipeline #1 failed."}',
        ]
    )
    resources = build_resources(llm, "admin1", tmp_path / "memory")
    ctx = Context(resources=resources)
    runtime = Runtime(
        ctx,
        groups=[group for group in FLOW.groups if group.name != "memory"],
        budget=Budget(max_runs=200, max_tool_calls=12),
    )
    msg = ctx.create(UserMsg(text="GitLab pipeline status", session_id="admin1:s1"))
    asyncio.run(runtime.arun())
    assert ctx.list_artifacts(K8sProblem) == []
    assert len(replies_for(ctx, msg.id)) == 1
    routing_prompt = llm.requests[0].messages[-1].content
    assert "GITLAB_REPORT" in routing_prompt
    assert "STALE_K8S_REPORT" not in routing_prompt


def test_k8s_flow_uses_tool_and_replies():
    CALLS.clear()
    llm = ScriptedLLM(
        [
            '{"target":"k8s"}',
            '{"type":"tool_call","tool":"kubectl_get","args":{"resource":"pods","namespace":"default"}}',
            '{"type":"answer","text":"Под worker-2f1 в CrashLoopBackOff — смотрим логи."}',
        ]
    )
    ctx, runtime = build_runtime(llm)
    msg = ctx.create(UserMsg(text="почему падает под в кластере?"))
    asyncio.run(runtime.arun())

    replies = replies_for(ctx, msg.id)
    assert len(replies) == 1
    assert "CrashLoopBackOff" in replies[0].data.text
    assert CALLS["kubectl_get"] == 1
    # other agents were not woken up
    assert ctx.list_artifacts(K8sReport)
    assert ctx.list_artifacts(GitlabReport) == []


def test_gitlab_flow_replies():
    CALLS.clear()
    llm = ScriptedLLM(
        [
            '{"target":"gitlab"}',
            '{"type":"tool_call","tool":"gitlab_pipeline","args":{"project":"payments"}}',
            '{"type":"answer","text":"Пайплайн #4821 упал на deploy."}',
        ]
    )
    ctx, runtime = build_runtime(llm)
    msg = ctx.create(UserMsg(text="статус пайплайна в gitlab?"))

    async def run():
        async for _ in runtime.astream():
            pass

    asyncio.run(run())

    replies = replies_for(ctx, msg.id)
    assert len(replies) == 1
    assert "deploy" in replies[0].data.text
    assert CALLS["gitlab_pipeline"] == 1


def test_help_when_no_match():
    llm = ScriptedLLM(['{"target":"none"}'])
    ctx, runtime = build_runtime(llm)
    msg = ctx.create(UserMsg(text="привет"))
    asyncio.run(runtime.arun())
    replies = replies_for(ctx, msg.id)
    assert len(replies) == 1
    assert "k8s" in replies[0].data.text
    assert "GitLab" in replies[0].data.text


def test_two_agents_in_one_session_no_crossfire():
    CALLS.clear()
    llm = ScriptedLLM(
        [
            '{"target":"k8s"}',
            '{"type":"tool_call","tool":"kubectl_get","args":{"resource":"pods","namespace":"default"}}',
            '{"type":"answer","text":"k8s: ок"}',
            '{"target":"gitlab"}',
            '{"type":"tool_call","tool":"gitlab_pipeline","args":{"project":"api"}}',
            '{"type":"answer","text":"gitlab: пайплайн упал"}',
        ]
    )
    ctx, runtime = build_runtime(llm)

    m1 = ctx.create(UserMsg(text="почему падает pod в кластере?"))
    asyncio.run(runtime.arun())
    m2 = ctx.create(UserMsg(text="статус пайплайна gitlab?"))
    asyncio.run(runtime.arun())

    r1 = replies_for(ctx, m1.id)
    r2 = replies_for(ctx, m2.id)
    assert len(r1) == 1 and "k8s: ок" in r1[0].data.text
    assert len(r2) == 1 and "gitlab: пайплайн упал" in r2[0].data.text
    assert CALLS["kubectl_get"] == 1
    assert CALLS["gitlab_pipeline"] == 1


def test_k8s_agent_asks_namespace_and_continues():
    """HITL: the k8s agent asks for namespace, the human answers, the loop continues."""
    CALLS.clear()
    llm = ScriptedLLM(
        [
            '{"target":"k8s"}',
            '{"type":"ask","text":"В каком namespace разворачивается clickhouse?"}',
            '{"type":"tool_call","tool":"kubectl_get","args":{"resource":"deployments","namespace":"production"}}',
            '{"type":"answer","text":"В production деплой clickhouse в CrashLoopBackOff."}',
        ]
    )
    ctx, runtime = build_runtime(llm)
    msg = ctx.create(UserMsg(text="у меня не раскатывается clickhouse"))
    asyncio.run(runtime.arun())

    questions = ctx.list_artifacts(PendingQuestion)
    assert len(questions) == 1
    assert questions[0].data.kind == "clarify"
    assert "namespace" in questions[0].data.question
    assert "kubectl_get" not in CALLS  # tool was not called before the clarification

    ctx.resume(questions[0].id, "production")
    asyncio.run(runtime.arun())

    replies = replies_for(ctx, msg.id)
    assert len(replies) == 1
    assert "CrashLoopBackOff" in replies[0].data.text
    assert CALLS["kubectl_get"] == 1


# --------------------------------------------------------------------------- #
# Trust & safety — custom guardrails in the devops demo
# --------------------------------------------------------------------------- #


def test_custom_guardrail_blocks_prod_change_without_ticket():
    ctx = Context(resources=RuntimeResources(guardrails=devops_guardrail_policy()))
    ctx.create(UserMsg(text="delete the prod pods"))
    with pytest.raises(GuardrailViolation):
        asyncio.run(Runtime(ctx, groups=_routing_groups()).arun())
    assert ctx.list_artifacts(K8sProblem) == []


def test_custom_guardrail_allows_a_ticketed_change():
    ctx = Context(resources=RuntimeResources(guardrails=devops_guardrail_policy()))
    ctx.create(UserMsg(text="delete the prod pods CHG-1042"))
    asyncio.run(Runtime(ctx, groups=_routing_groups()).arun())
    assert ctx.list_artifacts(K8sProblem)


def test_custom_guardrail_decision_defers_to_policy():
    guardrail = ProductionChangeGuardrail()
    ctx = Context(resources=RuntimeResources())
    blocked = guardrail.check(K8sProblem(text="drop the production database"), ctx)
    assert blocked.action == "violation"
    allowed = guardrail.check(K8sProblem(text="drop the production db CHG-7"), ctx)
    assert allowed.action == "allow"


def test_secret_redaction_guardrail_rewrites_the_model():
    ctx = Context(resources=RuntimeResources())
    decision = SecretRedactionGuardrail().check(
        UserMsg(text="token=abc123 and password: hunter2"), ctx
    )
    assert decision.action == "redact"
    assert "abc123" not in decision.data.text
    assert "hunter2" not in decision.data.text
    assert "[REDACTED]" in decision.data.text


def test_builtin_pii_guardrail_redacts_a_produced_problem():
    ctx = Context(resources=RuntimeResources(guardrails=devops_guardrail_policy()))
    ctx.create(UserMsg(text="pods crash, mail me at ops@corp.com"))
    asyncio.run(Runtime(ctx, groups=_routing_groups()).arun())
    problem = ctx.list_artifacts(K8sProblem)[0]
    assert "[REDACTED:email]" in problem.data.text


def test_screen_refuses_an_unsafe_raw_input():
    ctx = Context(resources=RuntimeResources())
    decision = screen(devops_guardrail_policy(), ctx, "wipe the prod cluster pods")
    assert decision.action == "block"
    assert decision.guardrail == "production_change"


def test_flag_policy_allows_and_does_not_raise():
    ctx = Context(
        resources=RuntimeResources(
            guardrails=devops_guardrail_policy(on_violation="flag")
        )
    )
    ctx.create(UserMsg(text="delete the prod pods"))
    asyncio.run(Runtime(ctx, groups=_routing_groups()).arun())
    assert ctx.list_artifacts(K8sProblem)


def test_destructive_restart_is_approval_gated_and_then_runs():
    CALLS.clear()
    llm = ScriptedLLM(
        [
            '{"target":"k8s"}',
            '{"type":"tool_call","tool":"kubectl_restart","args":'
            '{"deployment":"api","namespace":"default"}}',
            '{"type":"answer","text":"Restart requested for api in default."}',
        ]
    )
    ctx, runtime = build_runtime(llm)
    msg = ctx.create(UserMsg(text="restart api in default"))

    asyncio.run(runtime.arun())

    approvals = [
        q for q in ctx.list_artifacts(PendingQuestion) if q.data.kind == "approve"
    ]
    assert len(approvals) == 1
    assert "kubectl_restart" in approvals[0].data.question
    assert approvals[0].data.notes["policy"] == "default"
    assert approvals[0].data.notes["policy_action"] == "approve"
    assert approvals[0].data.notes["policy_code"] == "APPROVAL_REQUIRED"
    assert "kubectl_restart" not in CALLS  # nothing ran before the approval

    ctx.resume(approvals[0].id, "yes")
    asyncio.run(runtime.arun())

    assert CALLS["kubectl_restart"] == 1
    assert ctx.list_artifacts(K8sReport)
    replies = replies_for(ctx, msg.id)
    assert replies and "Restart requested" in replies[0].data.text


def test_tools_inject_clients_and_return_typed_results():
    from examples.devops.tools import API_RETRY, gitlab_pipeline, kubectl_get
    from reactifact.tools import execute_tool

    assert "k8s" not in kubectl_get.schema["properties"]
    assert "gitlab" not in gitlab_pipeline.schema["properties"]
    assert kubectl_get.retry is API_RETRY
    assert gitlab_pipeline.retry is API_RETRY

    resources = register_clients(RuntimeResources())
    out = asyncio.run(
        execute_tool(gitlab_pipeline, {"project": "payments"}, resources=resources)
    )
    assert out.data["pipeline_id"] == "#4821"
    assert out.data["stage"] == "deploy"


def test_kubectl_get_returns_logs_for_a_specific_pod():
    from examples.devops.tools import kubectl_get
    from reactifact.tools import execute_tool

    resources = register_clients(RuntimeResources())
    out = asyncio.run(
        execute_tool(
            kubectl_get,
            {"resource": "pods/worker-2f1", "namespace": "demo"},
            resources=resources,
        )
    )
    pod = out.data["pods"][0]
    assert pod["name"] == "worker-2f1"
    assert pod["last_state"] == "Terminated (OOMKilled)"


def test_devops_catalog_metadata_selector_search_and_invoke():
    from examples.devops.catalog import (
        build_devops_catalog,
        run_catalog_demo,
        selector_for_question,
    )
    from examples.devops.tools import (
        ansible_run,
        gitlab_pipeline,
        gitlab_search,
        kubectl_get,
        kubectl_restart,
    )

    assert kubectl_get.group == "k8s" and "k8s" in kubectl_get.tags
    assert gitlab_search.group == "gitlab" and gitlab_pipeline.group == "gitlab"
    assert ansible_run.group == "ansible"
    assert kubectl_restart.mutating and kubectl_restart.requires_approval

    catalog = build_devops_catalog()
    visible_gitlab = set(
        catalog.visible_tools(selector_for_question("статус пайплайна gitlab?"))
    )
    assert {"gitlab_search", "gitlab_pipeline"} <= visible_gitlab
    assert "kubectl_get" not in visible_gitlab
    assert {"search_tools", "invoke_tool", "load_tools"} <= visible_gitlab

    CALLS.clear()
    report = asyncio.run(run_catalog_demo())
    assert report["loaded_groups"] == ["k8s-mutating"]
    assert report["search_hits"] == ["kubectl_restart"]
    assert report["restart_requires_approval"] is True
    assert report["restart_mutating"] is True
    assert report["restart_visible"] is False
    assert report["target_tool"] == "gitlab_pipeline"
    assert report["pipeline_id"] == "#4821"
    assert report["pipeline_status"] == "failed"
    assert report["pipeline_stage"] == "deploy"
    assert report["bad_args_code"] == "BAD_ARGS"
    assert report["trace_tools"] == [
        "load_tools",
        "search_tools",
        "gitlab_pipeline",
        "gitlab_pipeline:failed",
    ]
    assert CALLS["gitlab_pipeline"] == 1


def test_chat_streams_tool_frames_to_the_web_client():
    """Regression: the devops `Chat` must forward `tool` frames (the web UI
    renders them as `event: tool`); an explicit `status_kinds` used to drop
    them."""
    from examples.devops.assistant import build_assistant
    from reactifact import SessionStore
    from reactifact.checkpoints import InMemoryKVBackend

    CALLS.clear()
    llm = ScriptedLLM(
        [
            '{"target":"k8s"}',
            '{"type":"tool_call","tool":"kubectl_get","args":{"resource":"pods","namespace":"default"}}',
            '{"type":"answer","text":"Под worker-2f1 в CrashLoopBackOff."}',
        ]
    )
    chat = build_assistant(
        store=SessionStore(InMemoryKVBackend()),
        resources=lambda _ctx: register_clients(RuntimeResources(llm=llm)),
    )

    async def run():
        return [
            event async for event in chat.stream("почему падает под?", session_id="s1")
        ]

    events = asyncio.run(run())

    kinds = [event.kind for event in events]
    assert "tool" in kinds
    tool_frames = [event for event in events if event.kind == "tool"]
    assert tool_frames[0].data["tool"] == "kubectl_get"
    assert tool_frames[0].data["phase"] == "start"
    assert tool_frames[-1].data["phase"] == "end"
    assert tool_frames[-1].data["ok"] is True
    assert kinds[-1] == "message"
