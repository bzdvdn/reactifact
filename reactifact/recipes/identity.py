"""recipes.identity — per-request data into a turn via a contextvar (§24, §42).

`Chat` builds one long-lived instance per process; neither its
`resources=` factory (opt-in `session_id`-arity only, see `chat.py`'s own
docstring) nor an agent's `produce()` receive arbitrary per-request HTTP
data — only the caller of `.stream()`/`.invoke()` (a web route) knows which
request is in flight, and that data is often richer than a bare `session_id`
(an authenticated user, a tenant id, a feature-flag set, ...). A
`contextvars.ContextVar` set right before that call is visible from there
through `Runtime.arun()`: same asyncio task, no thread/task hop in between.

`SeedIdentity` is the other half: a plain reactive `Step` that reads that
contextvar once per turn and writes it as an ordinary, create-or-refresh
artifact into the *same* `Context` the turn's other artifacts live in —
deliberately not a `resources`-side dict keyed by `session_id`:
`Context.to_kv`/`SessionStore` checkpoint artifacts, never `resources`, so a
value that belongs with the session should be an artifact (stays scoped to
its own session, survives a restart the same way the rest of the turn does)
rather than an unbounded process-lifetime dict.

    identity_var: ContextVar[RequestIdentity | None] = ContextVar("request", default=None)

    class UserAgent(Binding):
        consumes = [Consume(Question)]
        steps = [
            SeedIdentity(UserContext, identity_var, identity_id="user_context",
                         extract=lambda ri: ri.user, fallback=lambda: UserContext(uid="unknown")),
        ]

    # right before chat.stream()/.invoke():
    token = identity_var.set(RequestIdentity(session_id=sid, user=user))
    try:
        async for event in assistant.stream(text, session_id=sid): ...
    finally:
        identity_var.reset(token)
"""

from __future__ import annotations

from collections.abc import Callable
from contextvars import ContextVar
from typing import Any, Generic, TypeVar

from pydantic import BaseModel

from ..artifacts import Artifact, ArtifactKey
from ..request import CurrentRequest
from ..step import Emit, Ensure, Step
from ..step.annotations import Scope
from ..step.select import Select

IdentityT = TypeVar("IdentityT", bound=BaseModel)


class SeedRequest(Step[IdentityT], Generic[IdentityT]):
    """Seed an artifact from the current turn's ``CurrentRequest``.

    The common app pattern: the web layer puts a typed value into
    ``Runtime.arun(request={"user": ...})``, and the turn needs that value as
    an ordinary artifact with a stable id. ``build(query, request)`` owns the
    domain mapping; without it, the raw ``request[request_key]`` value is used
    when it already has ``identity_type``.

    ``id`` accepts a fixed string, an `ArtifactKey` (called with
    ``query.id``), or a callable receiving the query artifact.
    """

    def __init__(
        self,
        identity_type: type[IdentityT],
        query_type: type[BaseModel],
        *,
        id: str | ArtifactKey[Any] | Callable[[Artifact[Any]], str],
        build: Callable[[Artifact[Any], CurrentRequest], IdentityT | None]
        | None = None,
        request_key: str | None = None,
        needs: Any | None = None,
        reads: Any | None = None,
        scope: Scope | str | None = None,
        name: str = "seed-request",
    ) -> None:
        if build is None and request_key is None:
            raise TypeError("SeedRequest needs build= or request_key=")
        if build is not None and request_key is not None:
            raise TypeError("SeedRequest takes build= or request_key=, not both")
        self._identity_type = identity_type
        self._build = build
        self._request_key = request_key
        self._id = id
        if needs is not None and reads is not None:
            raise TypeError("Pass needs= or reads=, not both")
        resolved_needs = needs if needs is not None else reads
        super().__init__(
            artifact_type=identity_type,
            needs=resolved_needs
            if resolved_needs is not None
            else Select.on_create(query_type),
            scope=scope,
            name=name,
        )

    def _id_for(self, query: Artifact[Any]) -> str:
        if isinstance(self._id, str):
            return self._id
        if isinstance(self._id, ArtifactKey):
            return self._id(query.id)
        return self._id(query)

    async def run(
        self, request: CurrentRequest, trigger: Artifact[Any] | None
    ) -> Ensure | None:
        query = trigger
        if query is None:
            return None
        if self._build is not None:
            data = self._build(query, request)
        else:
            raw = request.get(self._request_key or "")
            data = raw if isinstance(raw, self._identity_type) else None
        if data is None:
            return None
        return Ensure(data, id=self._id_for(query))


class SeedIdentity(Step[IdentityT], Generic[IdentityT]):
    """Writes `identity_var`'s current value as an `identity_type` artifact
    (id `identity_id`) once per turn.

    `extract` pulls the artifact data out of whatever the contextvar holds
    when it isn't already that exact shape (e.g. a richer per-request
    envelope carrying more than one field) — omit it when the contextvar
    already holds `identity_type` directly. `fallback` supplies a value when
    the contextvar is unset (e.g. a request made outside the web layer, a
    test) instead of silently skipping the write — omit it to skip instead
    (no artifact written that turn).
    """

    def __init__(
        self,
        identity_type: type[IdentityT],
        identity_var: ContextVar[Any],
        *,
        identity_id: str = "identity",
        extract: Callable[[Any], IdentityT | None] | None = None,
        fallback: Callable[[], IdentityT] | None = None,
    ) -> None:
        super().__init__(artifact_type=identity_type)
        self._identity_var = identity_var
        self._identity_id = identity_id
        self._extract = extract
        self._fallback = fallback

    async def run(self) -> Emit | None:
        raw = self._identity_var.get()
        identity: IdentityT | None
        if raw is not None and self._extract is not None:
            identity = self._extract(raw)
        else:
            identity = raw
        if identity is None:
            if self._fallback is None:
                return None
            identity = self._fallback()
        return Emit(identity, id=self._identity_id)


__all__ = ["SeedIdentity", "SeedRequest"]
