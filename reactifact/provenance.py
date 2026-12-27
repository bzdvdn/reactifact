"""The provenance relation vocabulary.

Relation names are strings on the wire, but code should import them rather
than spell them: a typo in a string silently creates an edge nothing queries.
`RelationName` is the closed core `StrEnum`; custom app-specific relations are
registered with `register_relation(...) -> RelationSpec` (name, description,
audit flag, aliases). `RelationSpec` serializes as its name string, while
`str` remains accepted for read tolerance and migration; `RelationRef` is the
typed authoring alias.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import TypeAlias

_RELATION_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*$")


class RelationName(StrEnum):
    """Known provenance edge names (custom strings are still accepted)."""

    SUPPORTED_BY = "supported_by"
    DERIVED_FROM = "derived_from"
    EXTRACTED_FROM = "extracted_from"
    MATERIALIZED_FROM = "materialized_from"
    RESOLVED_FROM = "resolved_from"
    CALCULATED_FROM = "calculated_from"
    REFUTED_BY = "refuted_by"
    CONTRADICTED_BY = "contradicted_by"


SUPPORTED_BY = RelationName.SUPPORTED_BY
DERIVED_FROM = RelationName.DERIVED_FROM
EXTRACTED_FROM = RelationName.EXTRACTED_FROM
MATERIALIZED_FROM = RelationName.MATERIALIZED_FROM
RESOLVED_FROM = RelationName.RESOLVED_FROM
CALCULATED_FROM = RelationName.CALCULATED_FROM
REFUTED_BY = RelationName.REFUTED_BY
CONTRADICTED_BY = RelationName.CONTRADICTED_BY

CORE_RELATIONS: tuple[RelationName, ...] = tuple(RelationName)
#: Relations `audit.build_report` follows when no explicit list is passed.
#: Kept as the core tuple for backward compatibility; use `default_relations()`
#: to include registered custom relations with `include_in_audit=True`.
DEFAULT_RELATIONS: tuple[str, ...] = tuple(relation.value for relation in RelationName)


class UnknownRelationError(ValueError):
    """Raised by `validate_relation` for an unregistered relation name."""

    def __init__(self, relation: str) -> None:
        self.relation = relation
        super().__init__(
            f"unknown provenance relation {relation!r}; use a RelationName or "
            "register it with register_relation(...)"
        )


@dataclass(frozen=True)
class RelationSpec:
    """Registered custom provenance relation (serializes as its name string)."""

    name: str
    description: str = ""
    include_in_audit: bool = True
    aliases: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not _RELATION_NAME_RE.fullmatch(self.name):
            raise ValueError(
                "relation name must be lower snake_case matching "
                f"[a-z][a-z0-9_]*, got {self.name!r}"
            )
        cleaned = tuple(dict.fromkeys(str(alias).strip() for alias in self.aliases))
        for alias in cleaned:
            if not _RELATION_NAME_RE.fullmatch(alias):
                raise ValueError(
                    "relation alias must be lower snake_case matching "
                    f"[a-z][a-z0-9_]*, got {alias!r}"
                )
            if alias == self.name:
                raise ValueError(f"relation alias {alias!r} duplicates its name")
        object.__setattr__(self, "aliases", cleaned)

    def __str__(self) -> str:
        return self.name


RelationRef: TypeAlias = RelationName | RelationSpec | str

_RELATIONS: dict[str, RelationSpec] = {
    relation.value: RelationSpec(relation.value) for relation in RelationName
}
_ALIASES: dict[str, RelationSpec] = {}
_CORE_NAMES = frozenset(relation.value for relation in RelationName)


def register_relation(
    name: str,
    *,
    description: str = "",
    include_in_audit: bool = True,
    aliases: Sequence[str] = (),
) -> RelationSpec:
    """Register a custom provenance relation and return its typed handle.

    Names/aliases are snake_case and process-global (like `types.register`);
    core `RelationName` values cannot be overridden. Existing persisted state
    with an unregistered string still loads — validation warns rather than
    breaking old sessions/receipts.
    """
    spec = RelationSpec(
        name=name,
        description=description,
        include_in_audit=include_in_audit,
        aliases=tuple(aliases),
    )
    if spec.name in _CORE_NAMES:
        raise ValueError(
            f"core relation {spec.name!r} cannot be registered; use its "
            "RelationName constant"
        )
    existing = _RELATIONS.get(spec.name)
    if existing is not None:
        if existing == spec:
            return existing
        raise ValueError(f"relation {spec.name!r} is already registered")
    for alias in spec.aliases:
        if alias in _CORE_NAMES:
            raise ValueError(f"alias {alias!r} is a core relation")
        if alias in _RELATIONS or alias in _ALIASES:
            raise ValueError(f"relation name/alias {alias!r} is already registered")
    _RELATIONS[spec.name] = spec
    for alias in spec.aliases:
        _ALIASES[alias] = spec
    return spec


def relation_name(ref: RelationRef) -> str:
    """Normalize a core enum, RelationSpec or string to its wire string."""
    if isinstance(ref, RelationSpec):
        return ref.name
    return str(ref)


def get_relation(ref: RelationRef) -> RelationSpec | None:
    """Resolve a name/alias/enum to its `RelationSpec`, or `None`."""
    name = relation_name(ref)
    return _RELATIONS.get(name) or _ALIASES.get(name)


def is_known_relation(ref: RelationRef) -> bool:
    """Whether `ref` is a core or registered relation (including aliases)."""
    return get_relation(ref) is not None


def validate_relation(ref: RelationRef) -> str:
    """Return the normalized name or raise `UnknownRelationError`."""
    name = relation_name(ref)
    if not name or not is_known_relation(ref):
        raise UnknownRelationError(name)
    return name


def registered_relations() -> tuple[RelationSpec, ...]:
    """All registered specs (core + custom), sorted by name."""
    return tuple(
        sorted(
            {**_RELATIONS, **{spec.name: spec for spec in _ALIASES.values()}}.values(),
            key=lambda spec: spec.name,
        )
    )


def default_relations() -> tuple[str, ...]:
    """Relation names followed by default in audit receipts (core + registered)."""
    names: set[str] = set()
    for name, spec in _RELATIONS.items():
        if spec.include_in_audit:
            names.add(name)
            names.update(spec.aliases)
    return tuple(sorted(names))


__all__ = [
    "CALCULATED_FROM",
    "CONTRADICTED_BY",
    "CORE_RELATIONS",
    "DEFAULT_RELATIONS",
    "DERIVED_FROM",
    "EXTRACTED_FROM",
    "MATERIALIZED_FROM",
    "REFUTED_BY",
    "RESOLVED_FROM",
    "RelationName",
    "RelationRef",
    "RelationSpec",
    "SUPPORTED_BY",
    "UnknownRelationError",
    "default_relations",
    "get_relation",
    "is_known_relation",
    "register_relation",
    "registered_relations",
    "relation_name",
    "validate_relation",
]
