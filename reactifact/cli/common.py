"""Shared helpers for CLI subcommands: module-path agent loading, KV-backend
opening by path/extension, and the default local trace store. No argparse
wiring here — see each subcommand module for that."""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

from ..application import Application
from ..flow import Flow
from ..flow.compiled import CompiledFlow

#: Where `reactifact run` writes traces and `reactifact trace` reads them.
DEFAULT_TRACE_PATH = ".reactifact/traces.db"

if TYPE_CHECKING:
    from ..checkpoints import FileKVBackend, SQLiteKVBackend


def load_attr(spec: str) -> Any:
    """Imports `module:attr` for CLI commands that need one object."""
    module_name, has_attr, attr = spec.partition(":")
    if not has_attr:
        raise SystemExit(f"expected 'module:attr', got {spec!r}")
    try:
        module = importlib.import_module(module_name)
    except ModuleNotFoundError as exc:
        raise SystemExit(f"could not import {module_name!r}: {exc}") from exc
    try:
        return getattr(module, attr)
    except AttributeError as exc:
        raise SystemExit(f"{spec!r} not found") from exc


def _is_unit(value: Any) -> bool:
    return (
        hasattr(value, "matching_triggers")
        and hasattr(value, "steps")
        and not isinstance(value, type)
    )


def _is_definition(value: Any) -> bool:
    return isinstance(value, (Flow, CompiledFlow, Application)) or (
        hasattr(value, "groups")
        and hasattr(value, "validate")
        and hasattr(value, "seed_type")
        and not hasattr(value, "matching_triggers")
    )


def _call_factory(value: Any, spec: str) -> Any:
    """Call a `module:build_pipeline` factory once, if the attr is callable."""
    if callable(value) and not _is_unit(value) and not _is_definition(value):
        try:
            return value()
        except TypeError as exc:
            raise SystemExit(
                f"{spec!r} factory call failed: {exc}. Pass a zero-argument "
                "factory or a ready object"
            ) from exc
    return value


def load_source(spec: str) -> Any:
    """Resolve `module:attr`, calling a zero-argument factory when needed."""
    module_name, has_attr, attr = spec.partition(":")
    if not has_attr:
        raise SystemExit(f"expected 'module:attr', got {spec!r}")
    try:
        module = importlib.import_module(module_name)
    except ModuleNotFoundError as exc:
        raise SystemExit(
            f"could not import {module_name!r}: {exc}. If this is a local "
            "module (not installed as a package), run via "
            f"`uv run python -m reactifact graph {spec}` instead."
        ) from exc
    try:
        value = getattr(module, attr)
    except AttributeError as exc:
        raise SystemExit(f"{spec!r} not found") from exc
    return _call_factory(value, spec)


def as_agents(value: Any, spec: str) -> list[Any]:
    """Normalize a Flow/Application/list into runtime scheduling units."""
    if _is_unit(value):
        return [value]
    if isinstance(value, (list, tuple)):
        result: list[Any] = []
        for item in value:
            result.extend(as_agents(item, spec))
        if not result:
            raise SystemExit(f"{spec!r} resolved to no agents")
        return result
    groups = getattr(value, "groups", None)
    if groups is not None:
        if callable(groups):
            groups = groups()
        result = list(groups)
        if not result:
            raise SystemExit(f"{spec!r} resolved to no agents")
        return result
    source = getattr(value, "as_units", None)
    if callable(source):
        result = list(source())
        if result:
            return result
    pipeline = getattr(value, "pipeline", None)
    if pipeline is not None:
        return as_agents(pipeline, spec)
    raise SystemExit(
        f"{spec!r} must resolve to a Flow, Application, runtime unit or a list; "
        f"got {type(value).__name__}"
    )


def load_definition(spec: str) -> Any:
    """Resolve a Flow/Application definition from a module or `module:attr`."""
    if ":" in spec:
        value = load_source(spec)
    else:
        try:
            module = importlib.import_module(spec)
        except ModuleNotFoundError:
            return None
        value = None
        candidates = ("FLOW", "flow", "PIPELINE", "pipeline")
        for name in candidates:
            item = getattr(module, name, None)
            if isinstance(item, Flow) or _is_definition(item):
                value = item
                break
        if value is None:
            for item in vars(module).values():
                if isinstance(item, Flow) or _is_definition(item):
                    value = item
                    break
        if value is None:
            return None
    if isinstance(value, Flow):
        return value
    if _is_definition(value):
        return value
    pipeline = getattr(value, "pipeline", None)
    if pipeline is not None and _is_definition(pipeline):
        return value
    return None


def load_pipeline(spec: str) -> Any:
    """Resolves `module:attr` (or its zero-argument factory) to a definition."""
    value = load_source(spec)
    if isinstance(value, Flow):
        return value
    pipeline = getattr(value, "pipeline", value)
    if isinstance(pipeline, Flow):
        return pipeline
    if not _is_definition(pipeline):
        raise SystemExit(
            f"{spec!r} must resolve to a Flow or compiled definition, got "
            f"{type(value).__name__}"
        )
    return pipeline


def load_agents(spec: str) -> list[Any]:
    module_name, has_attr, attr = spec.partition(":")
    try:
        module = importlib.import_module(module_name)
    except ModuleNotFoundError as exc:
        raise SystemExit(
            f"could not import {module_name!r}: {exc}. If this is a local "
            "module (not installed as a package), run via "
            f"`uv run python -m reactifact graph {spec}` instead."
        ) from exc
    if has_attr:
        return as_agents(load_source(spec), spec)

    agents: list[Any] = []
    for name, value in vars(module).items():
        if name.startswith("_"):
            continue
        if _is_unit(value):
            agents.append(value)
        elif (
            isinstance(value, (list, tuple))
            and value
            and all(_is_unit(item) for item in value)
        ):
            agents.extend(value)
    if not agents:
        for candidate in ("FLOW", "flow", "PIPELINE", "pipeline"):
            value = getattr(module, candidate, None)
            if _is_definition(value):
                agents = as_agents(value, spec)
                break
    if not agents:
        raise SystemExit(
            f"no Flow, runtime units or agent list found in {module_name!r}; "
            'use the "module:Attr" form'
        )
    return agents


def open_store(path: str, backend: str) -> FileKVBackend | SQLiteKVBackend:
    from ..checkpoints import FileKVBackend, SQLiteKVBackend

    if backend == "sqlite" or path.endswith((".db", ".sqlite", ".sqlite3")):
        return SQLiteKVBackend(path)
    return FileKVBackend(path)
