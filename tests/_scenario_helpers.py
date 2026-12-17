"""Build an `Application` for scenario tests from bare agents."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from reactifact import Application, RunConfig
from reactifact._group import Group
from reactifact._pipeline import Pipeline
from reactifact.budget import Budget
from reactifact.resources import RuntimeResources
from reactifact.testing import ScenarioLab


def application_for(
    agents: Sequence[Group],
    *,
    resources: RuntimeResources | Any | None = None,
    budget: Budget | None = None,
    max_concurrency: int | None = None,
    seed_type: type | None = None,
    answer_type: type | None = None,
) -> Application:
    pipeline = Pipeline(name="scenario", seed_type=seed_type, answer_type=answer_type)
    pipeline.mount(list(agents))
    config = RunConfig(
        resources=resources,
        budget=budget,
        max_concurrency=max_concurrency,
    )
    return Application(pipeline, config=config, validate=False)


def scenario_lab(
    agents: Sequence[Group],
    *,
    resources: RuntimeResources | Any | None = None,
    budget: Budget | None = None,
    max_concurrency: int | None = None,
    seed_type: type | None = None,
    answer_type: type | None = None,
    **kwargs: Any,
) -> ScenarioLab:
    return ScenarioLab(
        application_for(
            agents,
            resources=resources,
            budget=budget,
            max_concurrency=max_concurrency,
            seed_type=seed_type,
            answer_type=answer_type,
        ),
        **kwargs,
    )
