"""recipes.cleanup — delete a turn's "scratch" artifacts once it's terminal (§24, §42).

A recurring shape across multi-stage flows: several intermediate artifacts
are correlated by some key (a turn's `query_id`, a thread id, ...), never
read again once a terminal artifact exists for that key, and exist only to
keep each stage's output typed and inspectable in between. Left alone,
`Context` (and anything that checkpoints it wholesale, e.g. `SessionStore`)
grows without bound as more turns/threads accumulate. Every app that has hit
this has hand-rolled the same `BaseNode` subclass: react to the
terminal artifact, recover its correlation key, delete each scratch id if
present. `EphemeralCleanup` (and `PrefixedEphemeralCleanup` for the common
`f"{prefix}:{key}"` id shape, §42's own stable-id idiom) is that subclass,
written once.

What this does *not* solve: deciding *whether* a new artifact type belongs
in a given cleanup's scratch list is still the app's call, made once, when
that artifact type is introduced — this recipe only removes the busywork of
re-deriving each id and re-typing the deletion loop by hand.
"""

from __future__ import annotations

from abc import abstractmethod
from collections.abc import Sequence
from typing import Any, Generic, TypeVar, get_args, get_origin

from pydantic import BaseModel

from .._step.annotations import Scope
from .._step.select import Select
from ..artifacts import Artifact, ArtifactKey, ArtifactType
from ..context import Context
from ..flow.nodes import BaseNode
from ..flow.primitives import Deleted

TerminalT = TypeVar("TerminalT", bound=BaseModel)


class EphemeralCleanup(BaseNode, Generic[TerminalT]):
    """Deletes a set of "scratch" artifacts once a terminal artifact exists
    for their shared correlation key.

    Subclass it, set `artifact_type` to the terminal type that triggers
    cleanup, and implement `correlation_of`/`scratch_ids`. Runs once per
    terminal artifact created; each candidate id is deleted only if present
    (idempotent — a scratch artifact that was never produced this turn, or
    was already cleaned up, is silently skipped, not an error).

    Never itself creates an artifact: `artifact_type` only names the terminal
    type that triggers it. `select=` defaults to `Select.on_create(terminal)`;
    pass `deletes=`/`scratch_types=`-style declarations when the contract
    should list the deleted types explicitly.
    """

    artifact_type: ArtifactType | None = None

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        if cls.artifact_type is not None:
            return
        for base in getattr(cls, "__orig_bases__", ()):
            origin = get_origin(base)
            if not (isinstance(origin, type) and issubclass(origin, EphemeralCleanup)):
                continue
            args = get_args(base)
            if args and isinstance(args[0], type):
                cls.artifact_type = args[0]
                return

    def __init__(
        self,
        *,
        artifact_type: ArtifactType | None = None,
        select: Select | Sequence[Select] | None = None,
        deletes: ArtifactType | Sequence[ArtifactType] | None = None,
        name: str | None = None,
    ) -> None:
        terminal = artifact_type or type(self).artifact_type
        if terminal is None:
            raise ValueError("EphemeralCleanup needs artifact_type=...")
        resolved = select
        if resolved is None:
            resolved = type(self).__dict__.get("selects")
        if resolved is None:
            resolved = Select.on_create(terminal)
        super().__init__(
            produces=(),
            deletes=deletes
            if deletes is not None
            else getattr(type(self), "deletes", None),
            select=resolved,
            name=name,
        )
        self.artifact_type = terminal

    @abstractmethod
    def correlation_of(self, terminal_artifact_id: str) -> str | None:
        """The key tying the terminal artifact back to its scratch siblings
        (e.g. the turn's `query_id`) — `None` skips cleanup for this
        artifact (e.g. it doesn't carry the expected id shape)."""

    @abstractmethod
    def scratch_ids(self, correlation_id: str) -> Sequence[str]:
        """Every scratch artifact id derived from `correlation_id`, however
        the app builds ids — e.g. `f"{prefix}:{correlation_id}"` for each of
        a fixed list of stage prefixes (see `PrefixedEphemeralCleanup` for
        that exact shape pre-built)."""

    async def run(
        self, context: Context, trigger: Artifact[Any] | None
    ) -> list[Deleted[Any]] | None:
        terminal = trigger
        if terminal is None:
            return None
        correlation_id = self.correlation_of(terminal.id)
        if not correlation_id:
            return None
        return [
            Deleted(artifact_id, reason="cleanup")
            for artifact_id in self.scratch_ids(correlation_id)
            if context.get(artifact_id) is not None
        ]


class CleanupStep(BaseNode):
    """Base for steps that only delete scratch artifacts (no creates)."""


class ScopedCleanup(CleanupStep):
    """Constructor-style cleanup for artifacts that share a scope, not ids.

    The common chat shape: a terminal `Answer` carries `query_id`, every
    intermediate artifact carries the same `query_id`, and their ids are
    arbitrary. `ScopedCleanup(Answer, scratch_types=(...,), scope=TURN_SCOPE)`
    reacts to `Consume.on_create(Answer)` and drops every scratch artifact in that
    turn, leaving other turns untouched. It declares `produces=()` and the
    real `deletes` types, so contracts do not claim the cleanup creates an
    `Answer`.

    `scope` is required (pass `None` explicitly for a deliberate global
    cleanup); `select=` defaults to `Select.on_create(terminal_type)`.
    """

    def __init__(
        self,
        terminal_type: type[BaseModel],
        *,
        scratch_types: Sequence[type[BaseModel]],
        scope: Scope | str | None,
        select: Select | Sequence[Select] | None = None,
        name: str = "cleanup",
    ) -> None:
        self.terminal_type = terminal_type
        self.scratch_types = tuple(scratch_types)
        if not self.scratch_types:
            raise ValueError("ScopedCleanup needs at least one scratch type")
        super().__init__(
            produces=(),
            deletes=self.scratch_types,
            select=select or Select.on_create(terminal_type),
            scope=scope,
            name=name,
        )

    async def run(self, trigger: Artifact[Any] | None) -> list[Deleted[Any]] | None:
        if trigger is None:
            return None
        return [
            Deleted(artifact, reason="scoped-cleanup")
            for artifact_type in self.scratch_types
            for artifact in self.related_all(artifact_type)
            if artifact.id != trigger.id
        ]


class KeyedCleanup(CleanupStep):
    """Cleanup for scratch artifacts addressed by `ArtifactKey` ids.

    `ScopedCleanup` scans by artifact type and scope; this recipe knows the
    exact stable ids. It reacts to the terminal key's artifact type and, for
    each scratch key, derives the id from the terminal artifact and drops it
    if present. Keys should share the terminal's correlation field (usually
    `query_id`) or be singleton keys:

        AnswerKey = ArtifactKey(Answer, prefix="answer", field="query_id")
        IntentKey = ArtifactKey(Intent, prefix="intent", field="query_id")
        cleanup = KeyedCleanup(AnswerKey, scratch_keys=[IntentKey])
    """

    def __init__(
        self,
        terminal_key: ArtifactKey[Any],
        *,
        scratch_keys: Sequence[ArtifactKey[Any]],
        select: Select | Sequence[Select] | None = None,
        name: str = "keyed-cleanup",
    ) -> None:
        self.terminal_key = terminal_key
        self.scratch_keys = tuple(scratch_keys)
        if not self.scratch_keys:
            raise ValueError("KeyedCleanup needs at least one scratch key")
        super().__init__(
            produces=(),
            deletes=tuple(key.artifact_type for key in self.scratch_keys),
            select=select or Select.on_create(terminal_key.artifact_type),
            name=name,
        )

    async def run(
        self, context: Context, trigger: Artifact[Any] | None
    ) -> list[Deleted[Any]] | None:
        if trigger is None:
            return None
        drops: list[Deleted[Any]] = []
        for key in self.scratch_keys:
            artifact_id = key.from_artifact(trigger)
            if artifact_id is None or artifact_id == trigger.id:
                continue
            if context.get(artifact_id) is not None:
                drops.append(Deleted(artifact_id, reason="cleanup"))
        return drops


class CleanupPlan(CleanupStep):
    """Delete scoped and keyed scratch artifacts from one trigger.

    Combines `ScopedCleanup` (types sharing a correlation field) and
    `KeyedCleanup` (stable `ArtifactKey` ids) in a single step, so a terminal
    artifact triggers one cleanup pass rather than two competing steps.
    """

    def __init__(
        self,
        terminal: ArtifactKey[Any] | type[BaseModel],
        *,
        scoped: Sequence[type[BaseModel]] = (),
        keyed: Sequence[ArtifactKey[Any]] = (),
        scope: Scope | str | None = None,
        select: Select | Sequence[Select] | None = None,
        name: str = "cleanup-plan",
    ) -> None:
        self.terminal_type = (
            terminal.artifact_type if isinstance(terminal, ArtifactKey) else terminal
        )
        self.scoped_types = tuple(scoped)
        self.keyed_keys = tuple(keyed)
        if not self.scoped_types and not self.keyed_keys:
            raise ValueError("CleanupPlan needs scoped= or keyed= entries")
        if self.scoped_types and scope is None:
            raise ValueError("CleanupPlan scoped= entries need scope=")
        super().__init__(
            produces=(),
            deletes=(
                *self.scoped_types,
                *(key.artifact_type for key in self.keyed_keys),
            ),
            select=select or Select.on_create(self.terminal_type),
            scope=scope,
            name=name,
        )

    async def run(
        self, context: Context, trigger: Artifact[Any] | None
    ) -> list[Deleted[Any]] | None:
        if trigger is None:
            return None
        drops: list[Deleted[Any]] = []
        for artifact_type in self.scoped_types:
            drops.extend(
                Deleted(artifact, reason="scoped-cleanup")
                for artifact in self.related_all(artifact_type)
                if artifact.id != trigger.id
            )
        for key in self.keyed_keys:
            artifact_id = key.from_artifact(trigger)
            if artifact_id is None or artifact_id == trigger.id:
                continue
            if context.get(artifact_id) is not None:
                drops.append(Deleted(artifact_id, reason="cleanup"))
        return drops or None


class PrefixedEphemeralCleanup(EphemeralCleanup[TerminalT], Generic[TerminalT]):
    """`EphemeralCleanup` for the common id shape: every scratch artifact's
    id is `f"{prefix}:{correlation_id}"` for some fixed list of prefixes (the
    stable-id idiom §42 itself uses as an example, e.g. `f"steer:{qid}:{round}"`
    in `effects.py`). Set `scratch_prefixes` and implement `correlation_of`;
    `scratch_ids` is derived for you.
    """

    scratch_prefixes: tuple[str, ...] = ()

    def scratch_ids(self, correlation_id: str) -> Sequence[str]:
        return [f"{prefix}:{correlation_id}" for prefix in self.scratch_prefixes]


__all__ = [
    "CleanupPlan",
    "CleanupStep",
    "EphemeralCleanup",
    "KeyedCleanup",
    "PrefixedEphemeralCleanup",
    "ScopedCleanup",
]
