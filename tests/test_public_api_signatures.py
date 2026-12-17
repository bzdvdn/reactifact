"""Lightweight signature freeze for the core public callables.

`tests/test_public_api.py` remains the authority for exported names; this file
pins constructor parameter names, kinds and default presence for the core
entry points so an accidental parameter rename/removal is caught before 1.0.
Only parameter *shape* is frozen here — annotations and concrete default values
may evolve when the changelog documents it.
"""

from __future__ import annotations

import inspect

from reactifact import Artifact, Context
from reactifact._group import Group
from reactifact._pipeline import Pipeline
from reactifact._step import Step
from reactifact.application import Application
from reactifact.runtime import Runtime

# name -> [(parameter_name, kind, has_default), ...]
SIGNATURES: dict[type, list[tuple[str, str, bool]]] = {
    Context: [
        ("resources", "POSITIONAL_OR_KEYWORD", True),
    ],
    Artifact: [
        ("data", "POSITIONAL_OR_KEYWORD", False),
        ("id", "POSITIONAL_OR_KEYWORD", True),
        ("created_by_commit", "POSITIONAL_OR_KEYWORD", True),
        ("version", "KEYWORD_ONLY", True),
        ("content_hash", "KEYWORD_ONLY", True),
        ("created_at", "KEYWORD_ONLY", True),
        ("updated_at", "KEYWORD_ONLY", True),
        ("store", "KEYWORD_ONLY", True),
    ],
    Step: [
        ("artifact_type", "POSITIONAL_OR_KEYWORD", True),
        ("produces", "KEYWORD_ONLY", True),
        ("deletes", "KEYWORD_ONLY", True),
        ("select", "KEYWORD_ONLY", True),
        ("selects", "KEYWORD_ONLY", True),
        ("_inputs", "KEYWORD_ONLY", True),
        ("guard", "KEYWORD_ONLY", True),
        ("timeout", "KEYWORD_ONLY", True),
        ("provenance", "KEYWORD_ONLY", True),
        ("scope", "KEYWORD_ONLY", True),
        ("priority", "KEYWORD_ONLY", True),
        ("concurrency_limit", "KEYWORD_ONLY", True),
        ("name", "KEYWORD_ONLY", True),
        ("retry", "KEYWORD_ONLY", True),
        ("once", "KEYWORD_ONLY", True),
    ],
    Group: [
        ("unit", "POSITIONAL_OR_KEYWORD", True),
        ("args", "VAR_POSITIONAL", False),
        ("kwargs", "VAR_KEYWORD", False),
    ],
    Pipeline: [
        ("name", "KEYWORD_ONLY", True),
        ("seed_type", "KEYWORD_ONLY", True),
        ("seed_field", "KEYWORD_ONLY", True),
        ("answer_type", "KEYWORD_ONLY", True),
        ("extra_seed_types", "KEYWORD_ONLY", True),
        ("extra_terminal_types", "KEYWORD_ONLY", True),
        ("allow_cycles", "KEYWORD_ONLY", True),
    ],
    Runtime: [
        ("context", "POSITIONAL_OR_KEYWORD", False),
        ("max_concurrency", "POSITIONAL_OR_KEYWORD", True),
        ("session", "POSITIONAL_OR_KEYWORD", True),
        ("budget", "POSITIONAL_OR_KEYWORD", True),
        ("tracer", "POSITIONAL_OR_KEYWORD", True),
        ("scheduler", "POSITIONAL_OR_KEYWORD", True),
        ("isolate_errors", "POSITIONAL_OR_KEYWORD", True),
        ("on_agent_error", "POSITIONAL_OR_KEYWORD", True),
        ("session_save_policy", "POSITIONAL_OR_KEYWORD", True),
        ("dispatcher", "POSITIONAL_OR_KEYWORD", True),
        ("on_dispatch_error", "POSITIONAL_OR_KEYWORD", True),
        ("drain_unmatched_events", "POSITIONAL_OR_KEYWORD", True),
        ("drain_expected", "POSITIONAL_OR_KEYWORD", True),
        ("post_turn", "POSITIONAL_OR_KEYWORD", True),
        ("trace_scope", "POSITIONAL_OR_KEYWORD", True),
        ("groups", "POSITIONAL_OR_KEYWORD", True),
        ("steps", "POSITIONAL_OR_KEYWORD", True),
        ("pipeline", "POSITIONAL_OR_KEYWORD", True),
        ("turn_schedule", "POSITIONAL_OR_KEYWORD", True),
    ],
    Application: [
        ("pipeline", "POSITIONAL_OR_KEYWORD", False),
        ("config", "POSITIONAL_OR_KEYWORD", True),
        ("validate", "KEYWORD_ONLY", True),
        ("strict", "KEYWORD_ONLY", True),
        ("resource_types", "KEYWORD_ONLY", True),
    ],
}


def _shape(cls: type) -> list[tuple[str, str, bool]]:
    signature = inspect.signature(cls)
    return [
        (
            parameter.name,
            parameter.kind.name,
            parameter.default is not inspect.Parameter.empty,
        )
        for parameter in signature.parameters.values()
    ]


def test_core_public_callable_signatures_are_frozen() -> None:
    actual = {cls: _shape(cls) for cls in SIGNATURES}
    assert actual == SIGNATURES
