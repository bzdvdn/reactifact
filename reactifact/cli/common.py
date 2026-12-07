"""Shared helpers for CLI subcommands: module-path agent loading, KV-backend
opening by path/extension, and the default local trace store. No argparse
wiring here — see each subcommand module for that."""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

from ..group import Agent
from ..pipeline import Pipeline, PipelineDefinition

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


def _call_factory(value: Any, spec: str) -> Any:
    """Call a `module:build_pipeline` factory once, if the attr is callable."""
    if callable(value) and not isinstance(value, Agent):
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


def as_agents(value: Any, spec: str) -> list[Agent]:
    """Normalize an Agent/Pipeline/Application/list into scheduling units."""
    if isinstance(value, Agent):
        return [value]
    if isinstance(value, (list, tuple)):
        result: list[Agent] = []
        for item in value:
            result.extend(as_agents(item, spec))
        if not result:
            raise SystemExit(f"{spec!r} resolved to no agents")
        return result
    groups = getattr(value, "groups", None)
    if groups is not None:
        if callable(groups):
            groups = groups()
        return list(groups)
    source = getattr(value, "as_units", None)
    if callable(source):
        return list(source())
    pipeline = getattr(value, "pipeline", None)
    if pipeline is not None:
        return as_agents(pipeline, spec)
    raise SystemExit(
        f"{spec!r} must resolve to Agent, Pipeline, Application or a list; "
        f"got {type(value).__name__}"
    )


def load_definition(spec: str) -> PipelineDefinition | Any | None:
    """Resolve a Pipeline/Application definition, if the spec names one."""
    if ":" not in spec:
        return None
    value = load_source(spec)
    if isinstance(value, PipelineDefinition):
        return value
    pipeline = getattr(value, "pipeline", None)
    if isinstance(pipeline, PipelineDefinition):
        return value
    return None


def load_pipeline(spec: str) -> Pipeline:
    """Resolves `module:attr` (or its zero-argument factory) to a `Pipeline`."""
    value = load_source(spec)
    pipeline = getattr(value, "pipeline", value)
    if not isinstance(pipeline, Pipeline):
        raise SystemExit(
            f"{spec!r} must resolve to a Pipeline, got {type(value).__name__}"
        )
    return pipeline


def load_agents(spec: str) -> list[Agent]:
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

    agents = [value for value in vars(module).values() if isinstance(value, Agent)]
    if not agents:
        # The demos instantiate their agents inline — synthesize the blueprint
        # from every Agent subclass defined in the module (stateless containers).
        classes = [
            value
            for _name, value in sorted(vars(module).items())
            if isinstance(value, type)
            and issubclass(value, Agent)
            and value is not Agent
            and value.__module__ == module_name
        ]
        agents = [cls() for cls in classes]
    if not agents:
        raise SystemExit(
            f"no Agent instances or Agent subclasses found in "
            f'{module_name!r}; use the "module:Attr" form'
        )
    return agents


def open_store(path: str, backend: str) -> FileKVBackend | SQLiteKVBackend:
    from ..checkpoints import FileKVBackend, SQLiteKVBackend

    if backend == "sqlite" or path.endswith((".db", ".sqlite", ".sqlite3")):
        return SQLiteKVBackend(path)
    return FileKVBackend(path)
