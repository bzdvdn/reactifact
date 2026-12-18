"""recipes.supervisor — classify → route, and ask-before-finalize (§60, §67).

Ported from `examples/supervisor`, generalized into two independent,
composable pieces (that example's `Specialist` step — actually doing the
routed work — stays fully domain: there is nothing generic about "what a
route does", so it isn't a recipe here):

- `Router` — classify a request into one of a fixed set of routes,
  idempotently, with a deterministic fallback (§67) when the classifying
  call is unavailable or returns something outside `routes`.
- `ApprovalGate` — ask a human to sign off on a report before finalizing it
  (§60 HITL). Tracks the *whole* history of a thread's approval questions,
  not just the unanswered ones, so re-entry after a rejection doesn't spawn
  a duplicate question chain. Uses `kind=QuestionKind.APPROVE` — the same vocabulary
  `reactifact.tools.use`'s destructive-tool gate and `verify.py`'s `Verify` already
  use, so one control-plane UI built for "approve" requests handles all
  three, instead of each recipe inventing its own `kind` string.

Neither calls an LLM — `Router.classify` and `ApprovalGate.on_approve`/
`on_reject` are domain hooks. As in `recipes.plan_execute`, `task_type`
should give `thread_field`/`route_field` defaults (e.g. `thread: str = ""`,
`route: str = ""`) so `build_task()`/`on_approve()`/`on_reject()` don't need
to fill them in — the recipe stamps the real values on every create.

    class MyRouter(Router[Request, Task]):
        request_type = Request
        task_type = Task
        routes = ("budget", "timeline", "quality")

        async def classify(self, context, request) -> str | None: ...
        def fallback_route(self, context, request) -> str: ...

    class MyGate(ApprovalGate[SpecialistReport, FinalReply]):
        report_type = SpecialistReport
        final_type = FinalReply

        def approval_question(self, context, report) -> str: ...
        async def on_approve(self, context, report) -> FinalReply: ...
        async def on_reject(self, context, report, answer) -> FinalReply: ...

    class MySupervisor(NodeGroup):
        consumes = [Consume(Request), Consume(Task), Consume(SpecialistReport),
                    Consume(PendingQuestion)]
        steps = [MyRouter().produce(), Specialist(), MyGate().produce(),
                 BaseNode(PendingQuestion)]  # Router/ApprovalGate return Ask

The `PendingQuestion` entry is an inert placeholder: none of the real steps
above is uniquely the one that creates it — `Router`/`ApprovalGate` create it
through `Ask(...)` inside their own HITL machinery at runtime. When a
*single* step's body writes an extra type (`Emit(Bar(...))`), declare that type
in the step's `produces` tuple directly instead of adding a placeholder here.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Generic, TypeVar

from pydantic import BaseModel

from ..artifacts import Artifact
from ..context import Context
from ..flow import Flow, Human, Linked, NodeHandle, Port
from ..interrupt import PendingQuestion, QuestionKind

RequestT = TypeVar("RequestT", bound=BaseModel)
TaskT = TypeVar("TaskT", bound=BaseModel)
ReportT = TypeVar("ReportT", bound=BaseModel)
FinalT = TypeVar("FinalT", bound=BaseModel)

_YES = {"y", "yes", "да", "ok", "okay", "approve", "approved", "true"}


class _GateApprovalAnswer(BaseModel):
    approved: bool | None = None


class Router(Generic[RequestT, TaskT], ABC):
    """Classify a request into a `Task` carrying one of `routes` (§67)."""

    request_type: type[RequestT]
    task_type: type[TaskT]
    routes: tuple[str, ...]
    thread_field: str = "thread"
    route_field: str = "route"

    @abstractmethod
    async def classify(
        self, context: Context, request: Artifact[RequestT]
    ) -> str | None:
        """The chosen route, or `None`/anything outside `routes` to fall
        back to `fallback_route` — never dead-ends without a route (§67)."""

    def fallback_route(self, context: Context, request: Artifact[RequestT]) -> str:
        """Deterministic fallback when `classify` gives up. Default: the
        first declared route — override for keyword matching, etc."""
        return self.routes[0]

    def build_task(
        self, context: Context, request: Artifact[RequestT], route: str
    ) -> TaskT:
        """Constructs the `Task`; override to fill in extra fields.
        `thread_field`/`route_field` are stamped afterwards regardless."""
        return self.task_type()


class ApprovalGate(Generic[ReportT, FinalT], ABC):
    """Ask a human to approve `report` before finalizing it (§60)."""

    report_type: type[ReportT]
    final_type: type[FinalT]
    thread_field: str = "thread"

    @abstractmethod
    def approval_question(self, context: Context, report: Artifact[ReportT]) -> str: ...

    @abstractmethod
    async def on_approve(self, context: Context, report: Artifact[ReportT]) -> FinalT:
        """Builds the final artifact once a human approves `report`."""

    @abstractmethod
    async def on_reject(
        self, context: Context, report: Artifact[ReportT], answer: str
    ) -> FinalT:
        """Builds the final artifact when a human rejects `report` (`answer`
        is their raw resolution text, for logging/explaining the rejection)."""

    def is_yes(self, answer: str) -> bool:
        return answer.strip().lower() in _YES

    def _final_id(self, thread_id: str) -> str:
        return f"final:{thread_id}"

    def _thread_id_of(self, artifact: Artifact[Any]) -> str | None:
        if isinstance(artifact.data, self.report_type):
            value = getattr(artifact.data, self.thread_field, None)
            return value if isinstance(value, str) else None
        if isinstance(artifact.data, PendingQuestion):
            question = artifact.data
            if question.kind != "approve" or not question.answered:
                return None
            value = question.notes.get("thread")
            return value if isinstance(value, str) else None
        return None

    def _report_of(self, context: Context, thread_id: str) -> Artifact[ReportT] | None:
        for report in context.list_artifacts(self.report_type):
            if getattr(report.data, self.thread_field, None) == thread_id:
                return report
        return None


def add_router(
    flow: Flow,
    router: Router[RequestT, TaskT],
    *,
    source: Port[Any] | NodeHandle[Any],
    name: str = "router",
) -> Port[TaskT]:
    """Mount a typed router node; returns its ``Task`` port."""
    source_port = source.created if isinstance(source, NodeHandle) else source
    request_type = router.request_type
    task_type = router.task_type

    async def route(
        context: Context,
        request_art: Artifact[Any],
    ) -> Linked[Artifact[Any]] | None:
        if not isinstance(request_art.data, request_type):
            return None
        task_id = f"task:{request_art.id}"
        if context.get(task_id) is not None:
            return None
        chosen = await router.classify(context, request_art)
        if chosen not in router.routes:
            chosen = router.fallback_route(context, request_art)
        task_data = router.build_task(context, request_art, chosen).model_copy(
            update={
                router.thread_field: request_art.id,
                router.route_field: chosen,
            }
        )
        return Linked(
            Artifact(task_data, id=task_id),
            links=(("for_request", request_art.id),),
        )

    route.__annotations__ = {
        "context": Context,
        "request_art": Artifact[request_type],  # type: ignore[valid-type]
        "return": Linked[Artifact[task_type]] | None,  # type: ignore[valid-type]
    }
    node = flow.node(
        route,
        name=name,
        inputs={"request_art": source_port},
        provenance=None,
    )
    return node.case(task_type)


def add_approval_gate(
    flow: Flow,
    gate: ApprovalGate[ReportT, FinalT],
    *,
    source: Port[Any] | NodeHandle[Any],
    pending: Port[PendingQuestion] | NodeHandle[PendingQuestion] | None = None,
    name: str = "approval-gate",
) -> Port[FinalT]:
    """Mount a typed approval gate; returns the finalized reply port."""
    source_port = source.created if isinstance(source, NodeHandle) else source
    if pending is None:
        pending_port = flow.input(PendingQuestion).changed
    else:
        pending_port = (
            pending.created.changed
            if isinstance(pending, NodeHandle)
            else pending.changed
        )
    report_type = gate.report_type
    final_type = gate.final_type

    async def gate_node(
        context: Context,
        report_art: Artifact[Any] | None,
        pending_questions: list[Artifact[PendingQuestion]],
    ) -> Human[_GateApprovalAnswer] | Linked[Artifact[Any]] | None:
        if report_art is None or not isinstance(report_art.data, report_type):
            return None
        thread_id = gate._thread_id_of(report_art)
        if thread_id is None or context.get(gate._final_id(thread_id)) is not None:
            return None
        report = gate._report_of(context, thread_id)
        if report is None:
            return None
        thread_questions = [
            q
            for q in context.list_artifacts(PendingQuestion)
            if q.data.kind == "approve" and q.data.notes.get("thread") == thread_id
        ]
        if not thread_questions:
            return Human(
                gate.approval_question(context, report),
                kind=QuestionKind.APPROVE,
                notes={"thread": thread_id},
            )
        if any(not q.data.answered for q in thread_questions):
            return None
        answer = thread_questions[-1].data.answer_text()
        final_data = (
            await gate.on_approve(context, report)
            if gate.is_yes(answer)
            else await gate.on_reject(context, report, answer)
        )
        if hasattr(final_data, gate.thread_field):
            final_data = final_data.model_copy(update={gate.thread_field: thread_id})
        return Linked(
            Artifact(final_data, id=gate._final_id(thread_id)),
            links=(("based_on", report),),
        )

    gate_node.__annotations__ = {
        "context": Context,
        "report_art": Artifact[report_type] | None,  # type: ignore[valid-type]
        "pending_questions": list[Artifact[PendingQuestion]],
        "return": (Human[_GateApprovalAnswer] | Linked[Artifact[final_type]] | None),  # type: ignore[valid-type]
    }
    node = flow.node(
        gate_node,
        name=name,
        inputs={
            "report_art": source_port,
            "pending_questions": pending_port,
        },
        provenance=None,
    )
    return node.case(final_type)


__all__ = [
    "ApprovalGate",
    "Router",
    "add_approval_gate",
    "add_router",
]
