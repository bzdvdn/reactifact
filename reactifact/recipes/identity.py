"""recipes.identity — per-request data into a turn as typed Flow nodes (§24, §42).

``add_seed_request`` reads the active ``CurrentRequest`` set at
``Runtime.arun(request=...)``/``Chat`` entry and writes a typed identity
artifact. ``add_seed_identity`` does the same from a caller-owned
``ContextVar`` (e.g. data richer than the runtime request mapping).
"""

from __future__ import annotations

from collections.abc import Callable
from contextvars import ContextVar
from typing import Any, TypeVar

from pydantic import BaseModel

from ..artifacts import Artifact, ArtifactKey
from ..context import Context
from ..flow import Flow, FlowStage, NodeHandle, Port
from ..request import current_request

IdentityT = TypeVar("IdentityT", bound=BaseModel)


def _source_port(source: Port[Any] | NodeHandle[Any]) -> Port[Any]:
    return source.created if isinstance(source, NodeHandle) else source


def add_seed_request(
    flow: Flow | FlowStage,
    *,
    source: Port[Any] | NodeHandle[Any],
    identity_type: type[IdentityT],
    id: str | ArtifactKey[Any] | Callable[[Artifact[Any]], str],
    build: Callable[[Artifact[Any], Any], IdentityT | None] | None = None,
    request_key: str | None = None,
    name: str = "seed-request",
) -> Port[IdentityT]:
    """Mount a node that seeds ``identity_type`` from the active request."""
    if build is None and request_key is None:
        raise TypeError("SeedRequest needs build= or request_key=")
    if build is not None and request_key is not None:
        raise TypeError("SeedRequest takes build= or request_key=, not both")
    source_port = _source_port(source)
    source_model: Any = source_port.base_model

    def id_for(query: Artifact[Any]) -> str:
        if isinstance(id, str):
            return id
        if isinstance(id, ArtifactKey):
            return id(query.id)
        return id(query)

    async def seed(
        context: Context,
        query: Artifact[Any],
    ) -> Artifact[Any] | None:
        request = current_request()
        if build is not None:
            data = build(query, request)
        else:
            raw = request.get(request_key or "")
            data = raw if isinstance(raw, identity_type) else None
        if data is None:
            return None
        artifact_id = id_for(query)
        if context.get(artifact_id) is not None:
            return None
        return Artifact(data, id=artifact_id)

    seed.__annotations__ = {
        "context": Context,
        "query": Artifact[source_model],
        "return": Artifact[identity_type] | None,  # type: ignore[valid-type]
    }
    node = flow.node(
        seed,
        name=name,
        inputs={"query": source_port},
        provenance=None,
    )
    return node.case(identity_type)


def add_seed_identity(
    flow: Flow | FlowStage,
    *,
    source: Port[Any] | NodeHandle[Any],
    identity_type: type[IdentityT],
    identity_var: ContextVar[Any],
    identity_id: str = "identity",
    extract: Callable[[Any], IdentityT | None] | None = None,
    fallback: Callable[[], IdentityT] | None = None,
    name: str = "seed-identity",
) -> Port[IdentityT]:
    """Mount a node that writes the current ``ContextVar`` value as an artifact."""
    source_port = _source_port(source)
    source_model: Any = source_port.base_model

    async def seed(
        _source: Artifact[Any],
    ) -> Artifact[Any] | None:
        raw = identity_var.get()
        identity: Any = extract(raw) if raw is not None and extract is not None else raw
        if identity is None:
            if fallback is None:
                return None
            identity = fallback()
        return Artifact(identity, id=identity_id)

    seed.__annotations__ = {
        "_source": Artifact[source_model],
        "return": Artifact[identity_type] | None,  # type: ignore[valid-type]
    }
    node = flow.node(
        seed,
        name=name,
        inputs={"_source": source_port},
        provenance=None,
    )
    return node.case(identity_type)


__all__ = ["add_seed_identity", "add_seed_request"]
