"""Correlated and idempotent consume variants."""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, Field

from ..artifacts import Artifact, ArtifactType
from ..context import Context
from ..events import EventType
from ..triggers import Trigger
from .base import Consume

DuplicatePolicy = (
    Literal["error", "latest"] | Callable[[Any, Sequence[Artifact[Any]]], Artifact[Any]]
)


class JoinCandidate(BaseModel):
    """One artifact that participated in an ambiguous join."""

    artifact_id: str
    artifact_type: str
    version: int = 0
    content_hash: str = ""


class AmbiguousJoinError(RuntimeError):
    """More than one artifact of a required type matches one join key.

    Raised before a joined node runs/commits unless the join opts into an
    explicit policy (`LatestBy` or a selector). It is never auto-escalated to
    a `PendingQuestion`; a domain that wants HITL must opt into that too.

    The error is also a replay handle: it records the join key/type, candidate
    ids/versions/content hashes, the node/trigger, `run_id`/`generation` and
    the state fingerprint (`context_version`/`context_sha256`) so a caller can
    verify that a same-Context/session retry starts from the same state.
    """

    def __init__(
        self,
        key: Any,
        artifact_type: type | str,
        candidates: Sequence[Artifact[Any]] = (),
        *,
        joined_candidates: Sequence[JoinCandidate] | None = None,
        agent: str = "",
        event_type: str = "",
        event_artifact_id: str = "",
        run_id: str = "",
        generation: int = 0,
        context_version: int | None = None,
        context_sha256: str = "",
        policy: str = "error",
        artifact_cls: type | None = None,
        key_fn: Callable[[Any], Any] | None = None,
    ) -> None:
        self.key = key
        self._artifact_cls = artifact_cls
        self._key_fn = key_fn
        self.artifact_type = (
            artifact_type.__name__
            if isinstance(artifact_type, type)
            else str(artifact_type)
        )
        self.candidates: list[JoinCandidate] = (
            list(joined_candidates)
            if joined_candidates is not None
            else [
                JoinCandidate(
                    artifact_id=artifact.id,
                    artifact_type=type(artifact.data).__name__,
                    version=artifact.version,
                    content_hash=artifact.content_hash,
                )
                for artifact in candidates
            ]
        )
        self.agent = agent
        self.event_type = event_type
        self.event_artifact_id = event_artifact_id
        self.run_id = run_id
        self.generation = generation
        self.context_version = context_version
        self.context_sha256 = context_sha256
        self.policy = policy
        ids = ", ".join(self.candidate_ids)
        super().__init__(
            f"ambiguous join for {self.artifact_type} key={key!r}: "
            f"multiple artifacts match ({ids}); use a stable id per business "
            "entity or an explicit on_duplicate=LatestBy/selector policy"
        )

    @property
    def candidate_ids(self) -> list[str]:
        return [candidate.artifact_id for candidate in self.candidates]

    def with_context(
        self,
        *,
        agent: str = "",
        event_type: str = "",
        event_artifact_id: str = "",
        run_id: str = "",
        generation: int = 0,
        context_version: int | None = None,
        context_sha256: str = "",
    ) -> AmbiguousJoinError:
        """Return a copy enriched with execution/replay context."""
        return AmbiguousJoinError(
            self.key,
            self.artifact_type,
            joined_candidates=self.candidates,
            agent=agent or self.agent,
            event_type=event_type or self.event_type,
            event_artifact_id=event_artifact_id or self.event_artifact_id,
            run_id=run_id or self.run_id,
            generation=generation or self.generation,
            context_version=(
                context_version if context_version is not None else self.context_version
            ),
            context_sha256=context_sha256 or self.context_sha256,
            policy=self.policy,
            artifact_cls=self._artifact_cls,
            key_fn=self._key_fn,
        )

    @staticmethod
    def _json_key(value: Any) -> Any:
        if value is None or isinstance(value, (str, int, float, bool)):
            return value
        if isinstance(value, (list, tuple)):
            return [AmbiguousJoinError._json_key(item) for item in value]
        if isinstance(value, dict):
            return {
                str(key): AmbiguousJoinError._json_key(item)
                for key, item in value.items()
            }
        return str(value)

    def to_dict(self) -> dict[str, Any]:
        return {
            "error": type(self).__name__,
            "message": str(self),
            "artifact_type": self.artifact_type,
            "key": self._json_key(self.key),
            "candidates": [
                candidate.model_dump(mode="json") for candidate in self.candidates
            ],
            "candidate_ids": self.candidate_ids,
            "agent": self.agent,
            "event_type": self.event_type,
            "event_artifact_id": self.event_artifact_id,
            "run_id": self.run_id,
            "generation": self.generation,
            "context_version": self.context_version,
            "context_sha256": self.context_sha256,
            "policy": self.policy,
        }


@dataclass(frozen=True)
class LatestBy:
    """Explicit join duplicate policy: pick the latest candidate by a key.

    `field` may be an artifact attribute (`"version"`, `"created_at"`) or a
    callable taking the `Artifact`; ties break deterministically by artifact
    id. Use `LatestBy("version")` or `LatestBy("created_at")` only when the
    latest artifact is the real business rule, not as a silent default.
    """

    field: str | Callable[[Artifact[Any]], Any] = "created_at"

    def _value(self, artifact: Artifact[Any]) -> Any:
        if callable(self.field):
            return self.field(artifact)
        if hasattr(artifact, self.field):
            return getattr(artifact, self.field)
        return getattr(artifact.data, self.field)

    def __call__(self, key: Any, candidates: Sequence[Artifact[Any]]) -> Artifact[Any]:
        del key
        if not candidates:
            raise ValueError("LatestBy needs at least one candidate")

        def rank(artifact: Artifact[Any]) -> tuple[bool, Any, str]:
            value = self._value(artifact)
            return (value is not None, value if value is not None else 0, artifact.id)

        return max(candidates, key=rank)


class IdempotentConsume(Consume):
    """Wake on `artifact_type` only while the derived target id is absent.

    The declarative form of the common idempotency guard:

        if context.get(f"draft:{topic.id}") is not None:
            return None

    becomes:

        consumes = (IdempotentConsume(Topic, id_of=lambda topic: f"draft:{topic.id}"),)

    `id_of` receives the triggering `Artifact` (id + data), so a key may use
    either. Returning `None` means "no target for this artifact" — it never
    wakes and is excluded from `collect()`, mirroring `AbsentConsume`'s
    unblocked-only inputs.
    """

    def __init__(
        self,
        artifact_type: ArtifactType,
        id_of: Callable[[Artifact[Any]], str | None],
        condition: Callable[[Artifact[Any]], bool] | None = None,
        event_types: Sequence[EventType] | None = None,
        *,
        wakes: bool | None = None,
        debounce: bool | None = None,
        required: bool | None = None,
        collection: bool | None = None,
        include_subclasses: bool | None = None,
        cross_turn: bool | None = None,
    ):
        if not callable(id_of):
            raise TypeError("IdempotentConsume id_of must be callable")
        super().__init__(
            artifact_type,
            condition,
            event_types,
            wakes=wakes,
            debounce=debounce,
            required=required,
            collection=collection,
            include_subclasses=include_subclasses,
            cross_turn=cross_turn,
        )
        self.id_of = id_of

    def _target_id(self, artifact: Artifact[Any]) -> str | None:
        return self.id_of(artifact)

    def to_triggers(self) -> list[Trigger]:
        if not self.wakes:
            return []

        def _matches(artifact: Artifact[Any], context: Context) -> bool:
            if self.condition is not None and not self.condition(artifact):
                return False
            target = self._target_id(artifact)
            return target is not None and context.get(target) is None

        return [
            Trigger(
                event_type,
                self.artifact_type,
                context_condition=_matches,
                debounce=self.debounce,
                include_subclasses=self.include_subclasses,
            )
            for event_type in self.event_types
        ]

    def collect(self, context: Context) -> list[Artifact[Any]]:
        return [
            artifact
            for artifact in super().collect(context)
            if (target := self._target_id(artifact)) is not None
            and context.get(target) is None
        ]


class CorrelatedConsume(Consume):
    """Fires (and feeds inputs) only for a correlation key (by `key`) where
    every type in `require` is present and every type in `forbid` is
    absent — the shared mechanism behind `JoinConsume` (`forbid=()`) and
    `AbsentConsume` (`require` of one type, `forbid` of another), unified
    here because both turned out to be the same "group by key, check who's
    in the group" scan, just with a different pass/fail rule. Written
    directly against this when a case needs *both* at once — "an approved
    `PendingQuestion` and its `Report` exist, but no `HelpdeskTicket` for
    that thread yet" — which neither `JoinConsume` nor `AbsentConsume` alone
    can express without nesting one inside the other.

    ```python
    consumes = [
        CorrelatedConsume(
            key=lambda d: d.thread_id,
            require=[Report, PendingQuestion],
            require_conditions={PendingQuestion: lambda d: d.answered},
            forbid=[HelpdeskTicket],
        ),
    ]
    ```

    `key` takes an artifact's `.data` (not the `Artifact` wrapper); every
    type in `require`/`forbid` needs to expose whatever it reads.
    `require_conditions`/`forbid_conditions`, if given, filter candidates of
    a specific type before they can count toward completing/blocking a
    group (e.g. only an *answered* `PendingQuestion` completes the group;
    only a *sent* notification blocks). Listens to CREATED/UPDATED events on
    every `require` type (so the agent wakes up regardless of which one
    completes the group last) — not on `forbid` types, matching
    `AbsentConsume`'s original documented choice not to re-fire when a
    blocking instance is later deleted.

    `collect()` returns every `require` type's artifact from each group that
    is both complete and unblocked, in `context.list_artifacts()` order — a
    produce reads them by `isinstance`, the same way it would read a mixed
    `inputs` list from several ordinary `Consume`s.
    """

    def __init__(
        self,
        *,
        key: Callable[[Any], Any],
        require: Sequence[ArtifactType],
        require_conditions: dict[ArtifactType, Callable[[Any], bool]] | None = None,
        forbid: Sequence[ArtifactType] = (),
        forbid_conditions: dict[ArtifactType, Callable[[Any], bool]] | None = None,
        event_types: Sequence[EventType] = (
            EventType.ARTIFACT_CREATED,
            EventType.ARTIFACT_UPDATED,
        ),
        wakes: bool = True,
        debounce: bool = False,
        cross_turn: bool = False,
        on_duplicate: DuplicatePolicy = "error",
    ):
        if not require:
            raise ValueError(
                "CorrelatedConsume needs at least one required artifact type"
            )
        if len(set(require)) != len(require):
            names = ", ".join(getattr(item, "__name__", str(item)) for item in require)
            raise TypeError(
                "CorrelatedConsume/join require each artifact type once; "
                f"got duplicate types in ({names}). Use distinct wrapper models "
                "or a predicate instead."
            )
        if not (on_duplicate in ("error", "latest") or callable(on_duplicate)):
            raise TypeError(
                "on_duplicate must be 'error', 'latest', LatestBy or a selector callable"
            )
        self.key = key
        self.require = tuple(require)
        self.on_duplicate: DuplicatePolicy | LatestBy = (
            LatestBy("created_at") if on_duplicate == "latest" else on_duplicate
        )
        self.require_conditions = dict(require_conditions or {})
        self.forbid = tuple(forbid)
        self.forbid_conditions = dict(forbid_conditions or {})
        # Base Consume fields exist for isinstance/API compatibility
        # (`Group._validate_contracts`'s `isinstance(c, Consume)` check) —
        # `artifact_type` is nominally the first required type;
        # `to_triggers()`/`collect()` below never actually consult it.
        super().__init__(
            self.require[0],
            event_types=event_types,
            wakes=wakes,
            debounce=debounce,
            cross_turn=cross_turn,
        )

    def _passes_require(self, part_type: ArtifactType, artifact: Artifact[Any]) -> bool:
        condition = self.require_conditions.get(part_type)
        return condition is None or condition(artifact.data)

    def _group_candidates(
        self, context: Context
    ) -> dict[Any, dict[ArtifactType, list[Artifact[Any]]]]:
        groups: dict[Any, dict[ArtifactType, list[Artifact[Any]]]] = {}
        for part_type in self.require:
            for artifact in context.list_artifacts(part_type):
                if not self._passes_require(part_type, artifact):
                    continue
                groups.setdefault(self.key(artifact.data), {}).setdefault(
                    part_type, []
                ).append(artifact)
        return groups

    def _choose_duplicate(
        self,
        key: Any,
        part_type: ArtifactType,
        candidates: Sequence[Artifact[Any]],
    ) -> Artifact[Any]:
        policy = self.on_duplicate
        if policy == "error":
            raise AmbiguousJoinError(
                key,
                part_type,
                candidates,
                artifact_cls=part_type if isinstance(part_type, type) else None,
                key_fn=self.key,
            )
        if policy == "latest":
            return LatestBy("created_at")(key, candidates)
        if isinstance(policy, LatestBy):
            return policy(key, candidates)
        selected = policy(key, candidates)
        if not isinstance(selected, Artifact) or selected.id not in {
            item.id for item in candidates
        }:
            raise TypeError(
                "join on_duplicate selector must return one of the candidate artifacts"
            )
        return selected

    def _groups(self, context: Context) -> dict[Any, dict[ArtifactType, Artifact[Any]]]:
        groups: dict[Any, dict[ArtifactType, Artifact[Any]]] = {}
        for key, by_type in self._group_candidates(context).items():
            selected: dict[ArtifactType, Artifact[Any]] = {}
            for part_type in self.require:
                candidates = by_type.get(part_type)
                if not candidates:
                    continue
                selected[part_type] = (
                    candidates[0]
                    if len(candidates) == 1
                    else self._choose_duplicate(key, part_type, candidates)
                )
            groups[key] = selected
        return groups

    def _blocked(self, k: Any, context: Context) -> bool:
        for forbidden_type in self.forbid:
            condition = self.forbid_conditions.get(forbidden_type)
            for artifact in context.list_artifacts(forbidden_type):
                if self.key(artifact.data) != k:
                    continue
                if condition is None or condition(artifact.data):
                    return True
        return False

    def _group_ready(self, k: Any, context: Context) -> bool:
        group = self._groups(context).get(k, {})
        if not all(part_type in group for part_type in self.require):
            return False
        return not self._blocked(k, context)

    def group_for(
        self, context: Context, key: Any
    ) -> dict[ArtifactType, Artifact[Any]]:
        """The complete, unblocked group for `key` (empty if not ready)."""
        group = self._groups(context).get(key, {})
        if len(group) != len(self.require) or self._blocked(key, context):
            return {}
        return group

    def _make_condition(
        self, part_type: ArtifactType
    ) -> Callable[[Artifact[Any], Context], bool]:
        """A real closure (not an in-loop lambda) so each trigger's
        `part_type` is pinned to the value it was built for — a lambda
        defined directly inside the `to_triggers()` loop would instead see
        whatever `part_type` ends up as after the loop finishes (Python's
        late-agent closures over a loop variable)."""

        def condition(artifact: Artifact[Any], context: Context) -> bool:
            if not self._passes_require(part_type, artifact):
                return False
            try:
                return self._group_ready(self.key(artifact.data), context)
            except AmbiguousJoinError:
                # Schedule the joined node; its input resolution raises the
                # typed error inside execution so isolate_errors/on_agent_error
                # handle it like any other agent failure instead of aborting
                # during trigger matching.
                return True

        return condition

    def to_triggers(self) -> list[Trigger]:
        if not self.wakes:
            return []
        triggers = []
        for part_type in self.require:
            condition = self._make_condition(part_type)
            for event_type in self.event_types:
                triggers.append(
                    Trigger(
                        event_type,
                        part_type,
                        context_condition=condition,
                        debounce=self.debounce,
                    )
                )
        return triggers

    def collect(self, context: Context) -> list[Artifact[Any]]:
        result: list[Artifact[Any]] = []
        for k, group in self._groups(context).items():
            if len(group) == len(self.require) and not self._blocked(k, context):
                result.extend(group.values())
        return result


def JoinConsume(
    *parts: ArtifactType,
    key: Callable[[Any], Any],
    part_conditions: dict[ArtifactType, Callable[[Any], bool]] | None = None,
    event_types: Sequence[EventType] = (
        EventType.ARTIFACT_CREATED,
        EventType.ARTIFACT_UPDATED,
    ),
    wakes: bool = True,
    debounce: bool = False,
    on_duplicate: DuplicatePolicy = "error",
) -> CorrelatedConsume:
    """`CorrelatedConsume(require=parts)` — fires (and feeds inputs) only
    once artifacts of *every* type in `parts` exist, correlated by `key`,
    e.g. an approval gate waiting on a `Report` and its `PendingQuestion` by
    `thread_id`. `on_duplicate` defaults to `"error"`; pass `LatestBy(...)` or
    a selector only when a deterministic precedence rule is explicit. See
    `CorrelatedConsume`'s docstring for the mechanism and why this is a thin
    factory over it, not its own class.
    """
    if len(parts) < 2:
        raise ValueError("JoinConsume needs at least two artifact types to join")
    return CorrelatedConsume(
        key=key,
        require=parts,
        require_conditions=part_conditions,
        event_types=event_types,
        wakes=wakes,
        debounce=debounce,
        on_duplicate=on_duplicate,
    )


def AbsentConsume(
    artifact_type: ArtifactType,
    *,
    absent_type: ArtifactType,
    key: Callable[[Any], Any],
    absent_condition: Callable[[Any], bool] | None = None,
    condition: Callable[[Any], bool] | None = None,
    event_types: Sequence[EventType] = (
        EventType.ARTIFACT_CREATED,
        EventType.ARTIFACT_UPDATED,
    ),
    wakes: bool = True,
    debounce: bool = False,
) -> CorrelatedConsume:
    """`CorrelatedConsume(require=[artifact_type], forbid=[absent_type])` —
    `JoinConsume`'s mirror image: fires (and feeds inputs) only for
    artifacts of `artifact_type` that have *no* matching `absent_type` yet,
    correlated by `key` — the declarative form of the create_once/id-guard
    idempotency check a produce would otherwise hand-roll to avoid a
    duplicate side effect (don't file a `HelpdeskTicket` for a thread that
    already has one). `condition` (on `artifact_type`, unlike
    `part_conditions` above — note it takes `.data`, not the `Artifact`)
    and `absent_condition` (on `absent_type`) map onto
    `CorrelatedConsume`'s `require_conditions`/`forbid_conditions`. See
    `CorrelatedConsume`'s docstring for the mechanism and for why this only
    reacts to `artifact_type`'s own events, not `absent_type`'s.
    """
    return CorrelatedConsume(
        key=key,
        require=[artifact_type],
        require_conditions={artifact_type: condition}
        if condition is not None
        else None,
        forbid=[absent_type],
        forbid_conditions={absent_type: absent_condition}
        if absent_condition is not None
        else None,
        event_types=event_types,
        wakes=wakes,
        debounce=debounce,
    )


class JoinCandidateDiff(BaseModel):
    """A recorded join candidate whose current artifact changed."""

    artifact_id: str
    recorded_version: int
    recorded_hash: str
    current_version: int
    current_hash: str


ReplayMode = Literal["replay", "fresh_after_drift", "drift"]

_REPLAY_REASON_CODE_RE = re.compile(
    r"^(?:core|app\.[a-z][a-z0-9_]*)\.[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)*$"
)


class ReplayReasonCodeEntry(BaseModel):
    """One registered replay-drift reason code.

    `deprecated_since`/`replaced_by` keep retired codes readable through the
    audit retention window; new writes using a deprecated code are rejected.
    """

    code: str
    description: str = ""
    deprecated_since: str = ""
    replaced_by: str = ""

    def to_dict(self) -> dict[str, str]:
        return self.model_dump(mode="json")


_REPLAY_REASON_CODES: dict[str, ReplayReasonCodeEntry] = {}

#: Built-in core reason codes; applications register their own `app.<name>.*`
#: codes with `register_replay_reason_code`.
CORE_REPLAY_REASON_CODES: tuple[ReplayReasonCodeEntry, ...] = (
    ReplayReasonCodeEntry(
        code="core.operator_override",
        description="An operator reviewed the drift and accepted the fresh run",
    ),
    ReplayReasonCodeEntry(
        code="core.upstream_refresh",
        description="The upstream source changed and was deliberately refreshed",
    ),
    ReplayReasonCodeEntry(
        code="core.retry_after_review",
        description="Retried after a manual review of the recorded state diff",
    ),
)


def _validate_replay_reason_code_shape(code: str) -> None:
    if not _REPLAY_REASON_CODE_RE.match(code):
        raise ValueError(
            f"reason code {code!r} must be namespaced as "
            "`core.<name>` or `app.<app>.<name>` (lower snake_case)"
        )


def register_replay_reason_code(
    code: str,
    *,
    description: str = "",
    deprecated_since: str = "",
    replaced_by: str = "",
) -> ReplayReasonCodeEntry:
    """Register one writable reason code in the queryable registry.

    Codes are namespaced (`core.*` or `app.<name>.*`), lower snake_case, and
    write-strict: only registered active codes are accepted by
    `verify_replay_state(..., reason_code=...)`.
    """
    _validate_replay_reason_code_shape(code)
    replacement = replaced_by.strip()
    if replacement:
        _validate_replay_reason_code_shape(replacement)
        if replacement == code:
            raise ValueError("a reason code cannot replace itself")
        if replacement not in _REPLAY_REASON_CODES:
            raise ValueError(
                f"replaced_by {replacement!r} is not a registered reason code"
            )
    if code in _REPLAY_REASON_CODES:
        raise ValueError(f"reason code {code!r} is already registered")
    entry = ReplayReasonCodeEntry(
        code=code,
        description=description,
        deprecated_since=deprecated_since.strip(),
        replaced_by=replacement,
    )
    _REPLAY_REASON_CODES[code] = entry
    return entry


def deprecate_replay_reason_code(
    code: str,
    *,
    since: str,
    replaced_by: str = "",
) -> ReplayReasonCodeEntry:
    """Mark a registered code deprecated; reads keep working, new writes fail."""
    entry = _REPLAY_REASON_CODES.get(code)
    if entry is None:
        raise ValueError(f"unknown reason code {code!r}")
    if not since.strip():
        raise ValueError("deprecate_replay_reason_code requires a non-empty since")
    if entry.deprecated_since:
        raise ValueError(f"reason code {code!r} is already deprecated")
    replacement = replaced_by.strip()
    if replacement:
        _validate_replay_reason_code_shape(replacement)
        if replacement == code:
            raise ValueError("a reason code cannot replace itself")
        if replacement not in _REPLAY_REASON_CODES:
            raise ValueError(
                f"replaced_by {replacement!r} is not a registered reason code"
            )
    updated = entry.model_copy(
        update={"deprecated_since": since.strip(), "replaced_by": replacement}
    )
    _REPLAY_REASON_CODES[code] = updated
    return updated


def classify_replay_reason_code(code: str) -> str:
    """Classify a stored code read-tolerantly: active / deprecated / unclassified."""
    if not code:
        return ""
    entry = _REPLAY_REASON_CODES.get(code)
    if entry is None:
        return "unclassified"
    return "deprecated" if entry.deprecated_since else "active"


def export_replay_reason_codes() -> list[dict[str, str]]:
    """Export the registry snapshot (active + deprecated) for audit hand-off."""
    return [
        _REPLAY_REASON_CODES[code].to_dict() for code in sorted(_REPLAY_REASON_CODES)
    ]


def _validate_replay_reason_code_write(code: str) -> ReplayReasonCodeEntry:
    _validate_replay_reason_code_shape(code)
    entry = _REPLAY_REASON_CODES.get(code)
    if entry is None:
        raise ValueError(
            f"unknown reason code {code!r}; register it with "
            "register_replay_reason_code() before writing it"
        )
    if entry.deprecated_since:
        replacement = (
            f"; use {entry.replaced_by!r} instead" if entry.replaced_by else ""
        )
        raise ValueError(
            f"reason code {code!r} was deprecated in {entry.deprecated_since}"
            f"{replacement}"
        )
    return entry


for _entry in CORE_REPLAY_REASON_CODES:
    _REPLAY_REASON_CODES[_entry.code] = _entry


class ReplayDrift(BaseModel):
    """State/candidate drift found before retrying an ambiguous join.

    `mode` distinguishes a true same-state replay (`replay`) from a fresh run
    whose drift was explicitly accepted (`fresh_after_drift`, with `accepted`
    and a required `reason`), and from a rejected mismatch (`drift`).

    `reason_code` is an optional namespaced token (`core.*` / `app.<name>.*`)
    registered in the replay reason-code registry. Reads are tolerant: an
    unknown or future code is preserved and its `reason_code_status` is
    `unclassified` rather than rejected.
    """

    expected_sha256: str
    actual_sha256: str
    hash_matches: bool
    missing: list[str] = Field(default_factory=list)
    changed: list[JoinCandidateDiff] = Field(default_factory=list)
    added: list[JoinCandidate] = Field(default_factory=list)
    mode: ReplayMode = "drift"
    accepted: bool = False
    reason: str = ""
    actor: str = ""
    reason_code: str = ""

    @property
    def candidates_changed(self) -> bool:
        return bool(self.missing or self.changed or self.added)

    @property
    def reason_code_status(self) -> str:
        """`active` / `deprecated` / `unclassified` (or `""` when unset)."""
        return classify_replay_reason_code(self.reason_code)

    def to_dict(self) -> dict[str, Any]:
        payload = self.model_dump(mode="json")
        if self.reason_code:
            payload["reason_code_status"] = self.reason_code_status
        return payload


class ReplayRecord(BaseModel):
    """Provenance artifact recording a replay check before a retry run."""

    drift: ReplayDrift


class ReplayStateMismatch(RuntimeError):
    """The Context is not the same state recorded in AmbiguousJoinError."""

    def __init__(
        self,
        expected_sha256: str,
        actual_sha256: str,
        drift: ReplayDrift,
    ) -> None:
        self.expected_sha256 = expected_sha256
        self.actual_sha256 = actual_sha256
        self.drift = drift
        details: list[str] = []
        if drift.missing:
            details.append(f"missing={drift.missing}")
        if drift.changed:
            details.append(
                "changed="
                + ", ".join(
                    f"{item.artifact_id}@{item.recorded_version}->{item.current_version}"
                    for item in drift.changed
                )
            )
        if drift.added:
            details.append(f"added={[item.artifact_id for item in drift.added]}")
        suffix = f" ({'; '.join(details)})" if details else ""
        super().__init__(
            "replay state mismatch: expected context_sha256="
            f"{expected_sha256 or '(unrecorded)'}, actual={actual_sha256}{suffix}"
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "error": type(self).__name__,
            "message": str(self),
            "expected_sha256": self.expected_sha256,
            "actual_sha256": self.actual_sha256,
            "drift": self.drift.model_dump(mode="json"),
        }


def verify_replay_state(
    error: AmbiguousJoinError,
    context: Context,
    *,
    allow_drift: bool = False,
    reason: str = "",
    actor: str = "",
    reason_code: str = "",
) -> ReplayDrift:
    """Verify a same-Context retry is still on the recorded state.

    A `context_sha256` mismatch raises `ReplayStateMismatch` by default; pass
    `allow_drift=True` with a non-empty `reason` (and optionally `actor`) to
    deliberately start a fresh run and mark the returned drift as
    `mode="fresh_after_drift"`, `accepted=True`. Candidate drift compares the
    recorded `JoinCandidate`s with the current artifacts: missing ids, changed
    version/content_hash, and added same-type artifacts matching the same key
    when the join key is known. Record the returned drift in the new run's
    provenance with `record_replay_provenance(context, drift)`.

    `reason_code` is optional. When supplied it is validated write-strictly
    against the registry: it must be a registered, non-deprecated name
    (`core.*` or `app.<name>.*`). Codes read back from older/future records are
    preserved and classified read-tolerantly.
    """
    from ..audit import context_hash

    normalized_code = reason_code.strip()
    if normalized_code:
        _validate_replay_reason_code_write(normalized_code)

    actual = context_hash(context)
    expected = error.context_sha256
    recorded_ids = {item.artifact_id for item in error.candidates}
    missing: list[str] = []
    changed: list[JoinCandidateDiff] = []
    for item in error.candidates:
        current = context.get(item.artifact_id)
        if current is None:
            missing.append(item.artifact_id)
            continue
        if current.version != item.version or current.content_hash != item.content_hash:
            changed.append(
                JoinCandidateDiff(
                    artifact_id=item.artifact_id,
                    recorded_version=item.version,
                    recorded_hash=item.content_hash,
                    current_version=current.version,
                    current_hash=current.content_hash,
                )
            )
    added: list[JoinCandidate] = []
    artifact_cls: Any = error._artifact_cls
    key_fn = error._key_fn
    if artifact_cls is not None and key_fn is not None:
        for artifact in context.list_artifacts(artifact_cls):
            if artifact.id in recorded_ids:
                continue
            try:
                matches = key_fn(artifact.data) == error.key
            except Exception:  # noqa: BLE001 — drift inspection is best-effort
                matches = False
            if matches:
                added.append(
                    JoinCandidate(
                        artifact_id=artifact.id,
                        artifact_type=type(artifact.data).__name__,
                        version=artifact.version,
                        content_hash=artifact.content_hash,
                    )
                )
    matches = actual == expected
    drift = ReplayDrift(
        expected_sha256=expected,
        actual_sha256=actual,
        hash_matches=matches,
        missing=missing,
        changed=changed,
        added=added,
        mode="replay" if matches else "drift",
    )
    if not matches:
        if not allow_drift:
            raise ReplayStateMismatch(expected, actual, drift)
        if not reason.strip():
            raise ValueError(
                "verify_replay_state(allow_drift=True) requires a non-empty reason"
            )
        drift = drift.model_copy(
            update={
                "mode": "fresh_after_drift",
                "accepted": True,
                "reason": reason.strip(),
                "actor": actor.strip(),
                "reason_code": normalized_code,
            }
        )
    else:
        drift = drift.model_copy(
            update={
                "reason": reason.strip(),
                "actor": actor.strip(),
                "reason_code": normalized_code,
            }
        )
    return drift


def record_replay_provenance(
    context: Context,
    drift: ReplayDrift,
    *,
    artifact_id: str = "",
) -> Artifact[ReplayRecord]:
    """Write a replay check/accepted drift into the Context's provenance.

    Call this before starting the retry run: the resulting `ReplayRecord`
    artifact is surfaced by `AuditReport.replays` (JSON/Markdown), so an
    auditor can tell a true `replay` from a `fresh_after_drift` run. Rejected
    drift (`mode="drift"`) cannot be recorded; accepted drift must carry a
    reason.
    """
    if drift.mode == "drift" or (not drift.hash_matches and not drift.accepted):
        raise ValueError(
            "cannot record unaccepted replay drift; pass allow_drift=True and "
            "a reason to verify_replay_state()"
        )
    if drift.accepted and not drift.reason.strip():
        raise ValueError("accepted replay drift requires a non-empty reason")
    record = ReplayRecord(drift=drift)
    target_id = artifact_id or (
        f"replay:{drift.expected_sha256[:12] or 'none'}:{drift.actual_sha256[:12]}"
    )
    existing = context.get(target_id)
    if existing is not None:
        if existing.data == record:
            return existing
        updated = context.update(target_id, record)
        assert updated is not None
        return updated
    return context.create(record, id=target_id)


__all__ = [
    "AbsentConsume",
    "AmbiguousJoinError",
    "CORE_REPLAY_REASON_CODES",
    "CorrelatedConsume",
    "DuplicatePolicy",
    "IdempotentConsume",
    "JoinCandidate",
    "JoinCandidateDiff",
    "JoinConsume",
    "LatestBy",
    "ReplayDrift",
    "ReplayMode",
    "ReplayReasonCodeEntry",
    "ReplayRecord",
    "ReplayStateMismatch",
    "classify_replay_reason_code",
    "deprecate_replay_reason_code",
    "export_replay_reason_codes",
    "record_replay_provenance",
    "register_replay_reason_code",
    "verify_replay_state",
]
