"""Compose observability surfaces on a FastAPI app in one place.

Custom apps commonly mount traces + contracts + metrics + online eval +
knowledge status routers by hand (`examples/devops/web.py`,
`examples/repair/web.py`, ...). `create_observability_router` packages that
composition: each surface is optional, shared auth/dependencies apply to all
of them, and trace↔contracts links are enabled only when both surfaces are
present.
"""

from __future__ import annotations

import secrets
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from .._extras import require_extra


def _normalize_prefix(prefix: str) -> str:
    if not prefix or prefix == "/":
        return ""
    value = prefix if prefix.startswith("/") else f"/{prefix}"
    return value.rstrip("/")


def _basic_auth_dependency(username: str, password: str) -> Any:
    from fastapi import Depends, HTTPException
    from fastapi.security import HTTPBasic, HTTPBasicCredentials

    security = HTTPBasic(auto_error=False)
    expected_user = username
    expected_pass = password

    def _check(
        credentials: HTTPBasicCredentials | None = Depends(security),  # noqa: B008
    ) -> None:
        if credentials is None or not (
            secrets.compare_digest(credentials.username, expected_user)
            and secrets.compare_digest(credentials.password, expected_pass)
        ):
            raise HTTPException(
                status_code=401,
                detail="Unauthorized",
                headers={"WWW-Authenticate": "Basic"},
            )

    # `from __future__ import annotations` turns the annotation above into a
    # string resolved against this function's module globals; HTTPBasicCredentials
    # is local to this factory, so make it resolvable at decoration time.
    _check.__globals__["HTTPBasicCredentials"] = HTTPBasicCredentials
    return Depends(_check)


def _contracts_source(value: Any) -> Any:
    """Accept Flow/Application (`describe`), ContractReport or group sequence."""
    describe = getattr(value, "describe", None)
    if callable(describe):
        return describe
    return value


def _resolve_knowledge(value: Any) -> tuple[Any, Any, Any]:
    if isinstance(value, (tuple, list)):
        docstore, *rest = value
        index = rest[0] if rest else None
        ledger = rest[1] if len(rest) > 1 else None
        return docstore, index, ledger
    return value, None, None


def create_observability_router(
    *,
    traces: Any | None = None,
    contracts: Any | None = None,
    metrics: Any | None = None,
    online_eval: Any | None = None,
    knowledge: Any | None = None,
    prefix: str = "",
    dependencies: Sequence[Any] = (),
    username: str | None = None,
    password: str | None = None,
    scope: str | None = None,
    columns: Sequence[Any] | None = None,
    dashboard_id: str | None = None,
    contracts_title: str = "reactifact contracts",
    traces_url: str | None = None,
    contracts_url: str | None = None,
    trace_options: Mapping[str, Any] | None = None,
    contracts_options: Mapping[str, Any] | None = None,
    metrics_options: Mapping[str, Any] | None = None,
    online_eval_prefix: str = "/api/evals",
    knowledge_prefix: str = "/knowledge",
    tags: Sequence[str] | None = None,
) -> Any:
    """Return one `APIRouter` mounting the requested observability surfaces.

    Accepted surfaces (all optional, at least one required):

    - `traces`: `TraceStore`/`PostgresStore`/path (mounted at `/traces`, ...);
    - `contracts`: `Flow`/`Application`/`ContractReport`/groups/callable
      (mounted at `/contracts`, `/api/contracts`, `/contracts.md`);
    - `metrics`: a `reactifact.metrics.Metrics` instance (`GET /metrics`);
    - `online_eval`: an `OnlineEvaluator` (`/api/evals/...`);
    - `knowledge`: docstore or `(docstore, index?, ledger?)`
      (`/knowledge` page + its API).

    `prefix=` mounts every surface under one base (`/traces` -> `/ops/traces`).
    `traces ↔ contracts` links are added automatically when both are present,
    and omitted when either surface is absent — standalone routers never emit
    dangling links. `dependencies=` and `username=`/`password=` (HTTP Basic)
    apply uniformly to every enabled surface; `trace_options=`/
    `contracts_options=`/`metrics_options=` forward extra router keyword args.
    """
    require_extra("web.create_observability_router", "fastapi", "web")

    traces_enabled = traces is not None and traces is not False
    contracts_enabled = contracts is not None and contracts is not False
    if not any(
        (
            traces_enabled,
            contracts_enabled,
            metrics is not None,
            online_eval is not None,
            knowledge is not None,
        )
    ):
        raise ValueError(
            "create_observability_router requires at least one surface: "
            "traces=, contracts=, metrics=, online_eval= or knowledge="
        )
    if (username is not None or password is not None) and (
        username is None or password is None
    ):
        raise ValueError("username and password must be provided together")

    from fastapi import APIRouter

    normalized = _normalize_prefix(prefix)
    base = normalized or ""
    traces_path = f"{base}/traces"
    contracts_path = f"{base}/contracts"
    deps = list(dependencies)
    if username is not None and password is not None:
        deps.append(_basic_auth_dependency(username, password))
    tag_list: Any = list(tags) if tags is not None else None
    router = APIRouter(prefix=normalized)

    if traces_enabled:
        from ..tracing import TraceStore
        from ..tracing.web import create_trace_router

        store: Any = traces
        if isinstance(store, (str, Path)):
            store = TraceStore(str(store))
        trace_kwargs = dict(trace_options or {})
        if scope is not None:
            trace_kwargs.setdefault("scope", scope)
        if columns is not None:
            trace_kwargs.setdefault("columns", columns)
        if dashboard_id is not None:
            trace_kwargs.setdefault("dashboard_id", dashboard_id)
        effective_contracts_url = (
            contracts_url
            if contracts_url is not None
            else (contracts_path if contracts_enabled else None)
        )
        if effective_contracts_url is not None:
            trace_kwargs.setdefault("contracts_url", effective_contracts_url)
        router.include_router(
            create_trace_router(store, **trace_kwargs),
            dependencies=deps,
            tags=tag_list,
        )

    if contracts_enabled:
        from ..contracts.web import create_contracts_router

        contracts_kwargs = dict(contracts_options or {})
        contracts_kwargs.setdefault("title", contracts_title)
        effective_traces_url = (
            traces_url
            if traces_url is not None
            else (traces_path if traces_enabled else None)
        )
        if effective_traces_url is not None:
            contracts_kwargs.setdefault("traces_url", effective_traces_url)
        router.include_router(
            create_contracts_router(_contracts_source(contracts), **contracts_kwargs),
            dependencies=deps,
            tags=tag_list,
        )

    if metrics is not None:
        from ..metrics import create_metrics_router

        router.include_router(
            create_metrics_router(metrics, **dict(metrics_options or {})),
            dependencies=deps,
            tags=tag_list,
        )

    if online_eval is not None:
        from ..eval import create_online_eval_router

        router.include_router(
            create_online_eval_router(online_eval, prefix=online_eval_prefix),
            dependencies=deps,
            tags=tag_list,
        )

    if knowledge is not None:
        from ..knowledge.web import create_knowledge_router

        docstore, index, ledger = _resolve_knowledge(knowledge)
        router.include_router(
            create_knowledge_router(docstore, index=index, ledger=ledger),
            prefix=knowledge_prefix,
            dependencies=deps,
            tags=tag_list,
        )

    return router


def mount_observability(app: Any, **kwargs: Any) -> Any:
    """`app.include_router(create_observability_router(**kwargs))` shorthand."""
    router = create_observability_router(**kwargs)
    app.include_router(router)
    return router


__all__ = ["create_observability_router", "mount_observability"]
