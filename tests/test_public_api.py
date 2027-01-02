"""The public API surface is versioned: removals and signature changes fail CI.

`tests/fixtures/public_api.json` records every module-level `__all__` in the
package (excluding `legacy` and `templates`) and the parameter shape of every
class/function exported from the root `reactifact` namespace.

The snapshot is intentionally strict: any change to it — additions included —
must be a reviewed diff. After an intentional (additive or breaking) change,
refresh it with:

    .venv/bin/python tests/test_public_api.py --update

or

    UPDATE_PUBLIC_API=1 .venv/bin/python -m pytest tests/test_public_api.py

Removing a Core-tier name is a breaking change and requires a migration guide
and a CHANGELOG entry (see `docs/en/api-stability.md`).
"""

from __future__ import annotations

import ast
import enum
import inspect
import json
import os
import sys
from pathlib import Path
from typing import Any

import reactifact

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "reactifact"
SNAPSHOT = Path(__file__).resolve().parent / "fixtures" / "public_api.json"
SKIP_DIRS = {"templates", "legacy", "__pycache__"}

#: Roadmap "Core" tier exported from the top-level `reactifact` namespace.
CORE_ROOT_EXPORTS = frozenset(
    {
        "AnyOfPort",
        "Application",
        "Artifact",
        "ArtifactConflict",
        "ArtifactKey",
        "Budget",
        "BudgetTracker",
        "Context",
        "ContextCheckpoint",
        "Create",
        "CurrentRequest",
        "Decision",
        "Delete",
        "Deleted",
        "Deletion",
        "DeletionEvent",
        "Depends",
        "DispatchFailedError",
        "DispatchOutcome",
        "DispatchUnknownError",
        "Effects",
        "Event",
        "EventType",
        "Flow",
        "FlowStage",
        "FunctionTool",
        "Handle",
        "Human",
        "Inject",
        "Injected",
        "InputPort",
        "Invocation",
        "InvocationStore",
        "Link",
        "Linked",
        "NodeHandle",
        "Outbox",
        "Patch",
        "PendingAction",
        "PendingQuestion",
        "Port",
        "Progress",
        "ProvenanceLink",
        "Relation",
        "RelationName",
        "RunConfig",
        "RunOutcome",
        "RunResult",
        "RunStats",
        "RuntimeResources",
        "Session",
        "SessionStore",
        "SessionView",
        "SubflowResult",
        "Tool",
        "ToolError",
        "ToolOutput",
        "Trigger",
        "TypeInfo",
        "TypeRegistry",
        "Unlink",
        "Unscoped",
        "Update",
        "Updated",
        "ValidationError",
        "ValidationIssue",
        "ValidationReport",
        "View",
        "current_invocation",
        "current_request",
        "register_type",
        "run_subflow",
        "tool",
        "validate_contracts",
    }
)

#: Core-tier names pinned in their owning submodules.
CORE_MODULE_EXPORTS: dict[str, frozenset[str]] = {
    "reactifact.audit": frozenset({"build_report", "context_hash", "data_hash"}),
    "reactifact.flow": frozenset(
        {"Flow", "FlowStage", "InputPort", "Linked", "NodeHandle", "Port"}
    ),
    "reactifact.runtime.schedule": frozenset({"Stage", "StagedSchedule"}),
}


def _module_name(path: Path) -> str:
    rel = path.relative_to(ROOT).with_suffix("")
    parts = list(rel.parts)
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _collect_modules() -> dict[str, list[str]]:
    modules: dict[str, list[str]] = {}
    for path in sorted(PACKAGE.rglob("*.py")):
        relative_parts = path.relative_to(PACKAGE).parts
        if SKIP_DIRS & set(relative_parts):
            continue
        if any(part.startswith("_") for part in relative_parts[:-1]):
            continue
        if path.name == "__main__.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in tree.body:
            if not isinstance(node, ast.Assign):
                continue
            if not any(
                isinstance(target, ast.Name) and target.id == "__all__"
                for target in node.targets
            ):
                continue
            if not isinstance(node.value, (ast.List, ast.Tuple)):
                continue
            names = [
                element.value
                for element in node.value.elts
                if isinstance(element, ast.Constant) and isinstance(element.value, str)
            ]
            modules[_module_name(path)] = sorted(set(names))
    return dict(sorted(modules.items()))


def _signature_shape(obj: Any) -> list[dict[str, Any]] | str:
    # `inspect.signature(SomeEnum)` differs across Python versions (EnumMeta
    # changed); pin member names instead so the snapshot is interpreter-stable.
    if inspect.isclass(obj) and issubclass(obj, enum.Enum):
        return "enum:" + ",".join(member.name for member in obj)
    try:
        signature = inspect.signature(obj)
    except (TypeError, ValueError) as exc:  # pragma: no cover - defensive
        return f"<unavailable: {type(exc).__name__}>"
    return [
        {
            "name": parameter.name,
            "kind": parameter.kind.name,
            "required": parameter.default is inspect.Parameter.empty,
        }
        for parameter in signature.parameters.values()
    ]


def _collect_signatures() -> dict[str, list[dict[str, Any]] | str]:
    signatures: dict[str, list[dict[str, Any]] | str] = {}
    for name in sorted(reactifact.__all__):
        obj = getattr(reactifact, name)
        is_reexported = inspect.isfunction(obj) or (
            inspect.isclass(obj)
            and str(getattr(obj, "__module__", "")).startswith("reactifact")
        )
        if is_reexported:
            signatures[name] = _signature_shape(obj)
    return signatures


def _collect() -> dict[str, Any]:
    return {
        "version": 1,
        "modules": _collect_modules(),
        "signatures": _collect_signatures(),
    }


def _write_snapshot() -> None:
    SNAPSHOT.parent.mkdir(parents=True, exist_ok=True)
    SNAPSHOT.write_text(
        json.dumps(_collect(), indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


def _surface_diff(expected: dict[str, Any], actual: dict[str, Any]) -> list[str]:
    problems: list[str] = []
    expected_modules: dict[str, list[str]] = expected["modules"]
    actual_modules: dict[str, list[str]] = actual["modules"]
    for module in sorted(set(expected_modules) | set(actual_modules)):
        if module not in actual_modules:
            problems.append(f"module removed: {module} (breaking)")
            continue
        if module not in expected_modules:
            problems.append(f"module added: {module}")
            continue
        before = set(expected_modules[module])
        after = set(actual_modules[module])
        for name in sorted(before - after):
            problems.append(f"{module}: removed {name} (breaking)")
        for name in sorted(after - before):
            problems.append(f"{module}: added {name}")

    expected_signatures = expected["signatures"]
    actual_signatures = actual["signatures"]
    for name in sorted(set(expected_signatures) | set(actual_signatures)):
        if name not in actual_signatures:
            problems.append(f"root export removed: {name} (breaking)")
        elif name not in expected_signatures:
            problems.append(f"root export added: {name}")
        elif expected_signatures[name] != actual_signatures[name]:
            problems.append(
                f"signature changed: {name}: "
                f"{expected_signatures[name]!r} -> {actual_signatures[name]!r}"
            )
    return problems


def test_public_api_matches_snapshot() -> None:
    if os.getenv("UPDATE_PUBLIC_API") == "1":
        _write_snapshot()
        return
    expected = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    actual = _collect()
    problems = _surface_diff(expected, actual)
    assert not problems, (
        "Public API changed. Review the diff, then refresh the snapshot:\n"
        "    .venv/bin/python tests/test_public_api.py --update\n\n"
        + "\n".join(problems)
    )


def test_core_tier_exports_are_present() -> None:
    modules = _collect_modules()
    root = set(modules["reactifact"])
    assert root >= CORE_ROOT_EXPORTS, sorted(CORE_ROOT_EXPORTS - root)
    assert set(reactifact.__all__) >= CORE_ROOT_EXPORTS
    for module, names in CORE_MODULE_EXPORTS.items():
        assert names <= set(modules[module]), (
            module,
            sorted(names - set(modules[module])),
        )


def test_root_exports_are_importable_and_unique() -> None:
    assert len(reactifact.__all__) == len(set(reactifact.__all__))
    missing = [name for name in reactifact.__all__ if not hasattr(reactifact, name)]
    assert not missing


if __name__ == "__main__":
    if "--update" not in sys.argv:
        print("usage: python tests/test_public_api.py --update")
        raise SystemExit(2)
    _write_snapshot()
    print(f"wrote {SNAPSHOT}")


def test_enum_signatures_are_member_names() -> None:
    actual = _collect()
    for name in ("AggregateOp", "EventType", "ExpectationAction", "RunOutcome"):
        assert actual["signatures"][name].startswith("enum:")
