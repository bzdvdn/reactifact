"""recipes.plan_execute — sequential plan → execute → finish (§24, §42, §69).

Ported from `examples/plan_execute`, generalized: that example hard-wires
its own `Goal`/`PlanStep`/`StepResult`/`FinalAnswer` models directly into
the control flow (`isinstance(goal.data, Goal)`, `PlanStep(goal=..., index=...)`).
Here the control flow — ordering, gating each step on its predecessor's
result, idempotent re-entry, completion detection — is owned by the recipe;
the domain owns the three actual decisions (`plan`, `execute_step`, `finish`)
and its own artifact shapes, LLM-free by design (§67) — nothing here calls
an LLM, that's on your hooks.

    class MyPlan(PlanExecute[Goal, PlanStep, StepResult, FinalAnswer]):
        goal_type = Goal
        step_type = PlanStep
        result_type = StepResult
        final_type = FinalAnswer

        async def plan(self, context, goal) -> list[PlanStep]: ...
        async def execute_step(self, context, step, history) -> StepResult: ...
        async def finish(self, context, goal, results) -> FinalAnswer: ...

    from reactifact import Flow
    from reactifact.recipes import add_plan_execute

    flow = Flow("plan-execute")
    goal = flow.input(Goal)
    final = add_plan_execute(flow, MyPlan(), source=goal)

`step_type` and `result_type` must each declare `goal_field`/`index_field`
(defaults: `"goal"` / `"index"`, matching the ported example's own field
names) — give them defaults (e.g. `index: int = 0`, `goal: str = ""`) so
`plan()`/`execute_step()` don't need to fill them in; the recipe stamps the
real values on every create and overwrites whatever you put there.
`final_type` is stamped with `goal_field` too, if it declares one (useful
to tell several goals' final artifacts apart in one `Context`, as
`test_recipe_plan_execute.py`'s concurrent-goals test does) — optional,
`finish()` isn't required to declare that field.
"""

from __future__ import annotations

import inspect
from abc import ABC, abstractmethod
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Generic, TypeVar, cast

from pydantic import BaseModel

from ..artifacts import Artifact
from ..context import Context
from ..flow import Flow, Linked, NodeHandle, Port

if TYPE_CHECKING:
    pass

GoalT = TypeVar("GoalT", bound=BaseModel)
StepT = TypeVar("StepT", bound=BaseModel)
ResultT = TypeVar("ResultT", bound=BaseModel)
FinalT = TypeVar("FinalT", bound=BaseModel)


class PlanExecute(Generic[GoalT, StepT, ResultT, FinalT], ABC):
    """Subclass with the three domain hooks; mount it with
    `add_plan_execute(flow, runner, source=...)` (see module docstring)."""

    goal_type: type[GoalT]
    step_type: type[StepT]
    result_type: type[ResultT]
    final_type: type[FinalT]
    goal_field: str = "goal"
    index_field: str = "index"

    @abstractmethod
    async def plan(self, context: Context, goal: Artifact[GoalT]) -> list[StepT]:
        """The ordered steps for `goal` (called once per goal, §42)."""

    @abstractmethod
    async def execute_step(
        self,
        context: Context,
        step: Artifact[StepT],
        history: list[Artifact[ResultT]],
    ) -> ResultT:
        """Execute exactly one step; `history` holds every prior step's
        result for this goal, in order (§24: one step per generation)."""

    @abstractmethod
    async def finish(
        self,
        context: Context,
        goal: Artifact[GoalT] | None,
        results: list[Artifact[ResultT]],
    ) -> FinalT:
        """Combine every step's result (in order) into the final artifact."""

    @classmethod
    def from_funcs(
        cls,
        *,
        goal_type: type[GoalT],
        step_type: type[StepT],
        result_type: type[ResultT],
        final_type: type[FinalT],
        plan: Callable[..., Any],
        execute_step: Callable[..., Any],
        finish: Callable[..., Any],
        goal_field: str | None = None,
        index_field: str | None = None,
    ) -> PlanExecute[GoalT, StepT, ResultT, FinalT]:
        """Builds the flow from plain functions instead of a subclass.

        Hooks may be sync or async, mirroring the methods they replace:

        ```python
        flow = PlanExecute.from_funcs(
            goal_type=Goal,
            step_type=PlanStep,
            result_type=StepResult,
            final_type=FinalAnswer,
            plan=plan,
            execute_step=execute_step,
            finish=finish,
        )
        typed = Flow("plan-execute")
        goal = typed.input(Goal)
        add_plan_execute(typed, flow, source=goal)
        ```
        """
        return _FuncPlanExecute(
            goal_type=goal_type,
            step_type=step_type,
            result_type=result_type,
            final_type=final_type,
            plan=plan,
            execute_step=execute_step,
            finish=finish,
            goal_field=goal_field,
            index_field=index_field,
        )

    def _step_id(self, goal_id: str, index: int) -> str:
        return f"step:{goal_id}:{index}"

    def _result_id(self, step_id: str) -> str:
        return f"result:{step_id}"

    def _final_id(self, goal_id: str) -> str:
        return f"final:{goal_id}"

    def _ordered_steps(self, context: Context, goal_id: str) -> list[Artifact[StepT]]:
        steps = [
            s
            for s in context.list_artifacts(self.step_type)
            if getattr(s.data, self.goal_field, None) == goal_id
        ]
        return sorted(steps, key=lambda s: getattr(s.data, self.index_field))


class _FuncPlanExecute(PlanExecute[GoalT, StepT, ResultT, FinalT]):
    """`PlanExecute.from_funcs` adapter: delegates each hook to a callable."""

    def __init__(
        self,
        *,
        goal_type: type[GoalT],
        step_type: type[StepT],
        result_type: type[ResultT],
        final_type: type[FinalT],
        plan: Callable[..., Any],
        execute_step: Callable[..., Any],
        finish: Callable[..., Any],
        goal_field: str | None,
        index_field: str | None,
    ):
        self.goal_type = goal_type
        self.step_type = step_type
        self.result_type = result_type
        self.final_type = final_type
        self._plan = plan
        self._execute_step = execute_step
        self._finish = finish
        if goal_field is not None:
            self.goal_field = goal_field
        if index_field is not None:
            self.index_field = index_field

    async def plan(self, context: Context, goal: Artifact[GoalT]) -> list[StepT]:
        result = self._plan(context, goal)
        if inspect.isawaitable(result):
            result = await result
        return cast("list[StepT]", list(result))

    async def execute_step(
        self, context: Context, step: Artifact[StepT], history: list[Artifact[ResultT]]
    ) -> ResultT:
        result = self._execute_step(context, step, history)
        if inspect.isawaitable(result):
            result = await result
        return cast("ResultT", result)

    async def finish(
        self,
        context: Context,
        goal: Artifact[GoalT] | None,
        results: list[Artifact[ResultT]],
    ) -> FinalT:
        result = self._finish(context, goal, results)
        if inspect.isawaitable(result):
            result = await result
        return cast("FinalT", result)


def add_plan_execute(
    flow: Flow,
    runner: PlanExecute[Any, Any, Any, Any],
    *,
    source: Port[Any] | NodeHandle[Any],
    name: str = "plan-execute",
) -> Port[Any]:
    """Mount plan → execute → finish on a typed Flow; returns final port."""
    source_port = source.created if isinstance(source, NodeHandle) else source
    goal_type = runner.goal_type
    step_type = runner.step_type
    result_type = runner.result_type
    final_type = runner.final_type

    async def planner(
        context: Context, goal_art: Artifact[Any] | None
    ) -> list[Linked[Artifact[Any]]] | None:
        if goal_art is None or not isinstance(goal_art.data, goal_type):
            return None
        if runner._ordered_steps(context, goal_art.id):
            return None
        steps = await runner.plan(context, goal_art)
        return [
            Linked(
                Artifact(
                    step_data.model_copy(
                        update={
                            runner.goal_field: goal_art.id,
                            runner.index_field: index,
                        }
                    ),
                    id=runner._step_id(goal_art.id, index),
                ),
                links=(("from_goal", goal_art.id),),
            )
            for index, step_data in enumerate(steps)
        ]

    planner.__annotations__ = {
        "context": Context,
        "goal_art": Artifact[goal_type] | None,  # type: ignore[valid-type]
        "return": list[Linked[Artifact[step_type]]] | None,  # type: ignore[valid-type]
    }
    planner_node = flow.node(
        planner,
        name=f"{name}:planner",
        inputs={"goal_art": source_port},
        provenance=None,
    )
    step_port = planner_node.case(step_type).changed

    async def executor(
        context: Context,
        step_art: Artifact[Any] | None,
        result_art: Artifact[Any] | None,
    ) -> Linked[Artifact[Any]] | None:
        del step_art, result_art
        steps = sorted(
            context.list_artifacts(step_type),
            key=lambda s: (
                str(getattr(s.data, runner.goal_field)),
                getattr(s.data, runner.index_field),
            ),
        )
        for step in steps:
            goal_id = getattr(step.data, runner.goal_field)
            if context.get(runner._result_id(step.id)) is not None:
                continue
            history: list[Artifact[Any]] = []
            for prior in runner._ordered_steps(context, goal_id):
                existing = context.get(runner._result_id(prior.id))
                if existing is not None:
                    history.append(existing)
                if prior.id == step.id:
                    break
            result_data = await runner.execute_step(context, step, history)
            stamped = result_data.model_copy(
                update={
                    runner.goal_field: goal_id,
                    runner.index_field: getattr(step.data, runner.index_field),
                }
            )
            return Linked(
                Artifact(stamped, id=runner._result_id(step.id)),
                links=(("executes", step),),
            )
        return None

    executor.__annotations__ = {
        "context": Context,
        "step_art": Artifact[step_type] | None,  # type: ignore[valid-type]
        "result_art": Artifact[result_type] | None,  # type: ignore[valid-type]
        "return": Linked[Artifact[result_type]] | None,  # type: ignore[valid-type]
    }
    executor_node = flow.node(
        executor,
        name=f"{name}:executor",
        inputs={"step_art": step_port},
        provenance=None,
    )
    result_port = executor_node.case(result_type).changed
    flow.connect(result_port, executor_node.in_(result_type, param="result_art"))

    async def finisher(
        result_art: Artifact[Any] | None,
    ) -> list[Linked[Artifact[Any]]] | None:
        del result_art
        return None

    async def finish_completed(
        context: Context,
        result_art: Artifact[Any] | None,
    ) -> list[Linked[Artifact[Any]]] | None:
        del result_art
        goal_ids = list(
            dict.fromkeys(
                getattr(step.data, runner.goal_field)
                for step in context.list_artifacts(step_type)
            )
        )
        finals: list[Linked[Artifact[Any]]] = []
        for goal_id in goal_ids:
            if not isinstance(goal_id, str):
                continue
            final_id = runner._final_id(goal_id)
            if context.get(final_id) is not None:
                continue
            steps = runner._ordered_steps(context, goal_id)
            if not steps:
                continue
            results: list[Artifact[Any]] = []
            complete = True
            for step in steps:
                result = context.get(runner._result_id(step.id))
                if result is None:
                    complete = False
                    break
                results.append(result)
            if not complete:
                continue
            goal = context.get(goal_id)
            final_data = await runner.finish(context, goal, results)
            if hasattr(final_data, runner.goal_field):
                final_data = final_data.model_copy(update={runner.goal_field: goal_id})
            finals.append(
                Linked(
                    Artifact(final_data, id=final_id),
                    links=tuple(("supported_by", result) for result in results),
                )
            )
        return finals or None

    finish_completed.__annotations__ = {
        "context": Context,
        "result_art": Artifact[result_type] | None,  # type: ignore[valid-type]
        "return": list[Linked[Artifact[final_type]]] | None,  # type: ignore[valid-type]
    }
    final_node = flow.node(
        finish_completed,
        name=f"{name}:finisher",
        inputs={"result_art": result_port},
        provenance=None,
    )
    final_port = final_node.case(final_type)
    flow.output(final_port)
    return final_port


__all__ = ["PlanExecute", "add_plan_execute"]
