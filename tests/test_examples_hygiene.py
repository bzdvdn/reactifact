"""Examples stay on the current framework surface.

The bundled apps are documentation: a removed name or a legacy style that
survives in an example is copied by users. This pins the obvious drift points
without trying to lint every stylistic choice.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"
TEMPLATES = ROOT / "reactifact" / "templates"

#: name → why it should not appear in an example
FORBIDDEN = {
    "removed tool shim": re.compile(
        r"reactifact\.(?:tool_use|native_tool_use|agent_tool)\b"
    ),
    "removed agents API": re.compile(r"\b(?:create_agent|validate_agents)\b"),
    "removed Produce API": re.compile(r"\b(?:Produce|ProduceCall)\b|@produce\b"),
    "legacy grouping API": re.compile(r"\b(?:StepGroup|create_step_group)\b"),
    "legacy Agent alias": re.compile(
        r"\bAgent\s*\(|\bToolUseAgent\b|\bHITLToolAgent\b"
    ),
    "legacy pipeline.agent": re.compile(r"\.agent\s*\("),
    "legacy Agent.produces": re.compile(
        r"\b(?:StepGroup|Agent)\.produces\b|produces\s*=\s*\["
    ),
    "legacy Step kwargs": re.compile(r"\b(?:also_creates|reacts_to)\s*="),
    "legacy effects helpers": re.compile(r"\beffects\.(?:ask|resume|act)\s*\("),
    "direct state mutation": re.compile(r"\bcontext\.state\b|\bartifact\.update\s*\("),
    "legacy StepInvocation": re.compile(r"\bStepInvocation\b"),
}


def test_examples_construct_chat_from_a_pipeline() -> None:
    """`Chat(agents=/steps=/seed_type=/answer_type=)` is removed."""
    problems: list[str] = []
    removed = {"agents", "steps", "seed_type", "seed_field", "answer_type"}
    for path in sorted([*EXAMPLES.rglob("*.py"), *TEMPLATES.rglob("*.py")]):
        if "__pycache__" in path.parts:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = (
                func.id
                if isinstance(func, ast.Name)
                else func.attr
                if isinstance(func, ast.Attribute)
                else ""
            )
            if name not in {"Chat", "chat_agent"}:
                continue
            bad = sorted(
                keyword.arg for keyword in node.keywords if keyword.arg in removed
            )
            if bad:
                problems.append(
                    f"{path.relative_to(ROOT)}:{node.lineno}: {name}({', '.join(bad)}=...)"
                )
    assert not problems, (
        "Chat takes a pipeline and derives seed/answer types from it:\n"
        + "\n".join(problems)
    )


def test_examples_use_groups_for_runtime() -> None:
    """`Runtime` examples spell the scheduling units `groups=`."""
    problems: list[str] = []
    for path in sorted([*EXAMPLES.rglob("*.py"), *TEMPLATES.rglob("*.py")]):
        if "__pycache__" in path.parts:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = (
                func.id
                if isinstance(func, ast.Name)
                else func.attr
                if isinstance(func, ast.Attribute)
                else ""
            )
            if name != "Runtime":
                continue
            if any(keyword.arg == "agents" for keyword in node.keywords):
                problems.append(f"{path.relative_to(ROOT)}:{node.lineno}")
    assert not problems, (
        "Runtime takes groups=; agents= is only for compatibility:\n"
        + "\n".join(problems)
    )


def test_examples_do_not_teach_removed_or_legacy_api() -> None:
    problems: list[str] = []
    paths = [
        *EXAMPLES.rglob("*.py"),
        *EXAMPLES.rglob("*.ipynb"),
        *TEMPLATES.rglob("*.py"),
    ]
    for path in sorted(paths):
        if "__pycache__" in path.parts:
            continue
        text = path.read_text(encoding="utf-8")
        for label, pattern in FORBIDDEN.items():
            if pattern.search(text):
                problems.append(f"{path.relative_to(ROOT)}: {label}")
    assert not problems, "\n".join(problems)


_LEGACY_AUTHORING = {
    "Step",
    "Group",
    "Pipeline",
    "StepReaction",
    "StepInvocation",
    "Ensure",
    "Emit",
    "Edit",
    "Drop",
    "Relate",
    "Ask",
    "Act",
    "Resume",
    "step",
}


def test_examples_and_templates_use_flow_not_legacy_authoring() -> None:
    """Examples teach the current surface: Flow + BaseNode/NodeGroup + typed results."""
    problems: list[str] = []
    for path in sorted([*EXAMPLES.rglob("*.py"), *TEMPLATES.rglob("*.py")]):
        if "__pycache__" in path.parts:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        rel = path.relative_to(ROOT)
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "reactifact":
                bad = sorted(
                    alias.name
                    for alias in node.names
                    if alias.name in _LEGACY_AUTHORING
                )
                if bad:
                    problems.append(f"{rel}:{node.lineno}: imports {bad}")
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for decorator in node.decorator_list:
                    target = decorator
                    if isinstance(target, ast.Call):
                        target = target.func
                    if isinstance(target, ast.Name) and target.id == "step":
                        problems.append(f"{rel}:{node.lineno}: @step")
            if isinstance(node, ast.Call):
                func = node.func
                name = (
                    func.id
                    if isinstance(func, ast.Name)
                    else func.attr
                    if isinstance(func, ast.Attribute)
                    else ""
                )
                if name in _LEGACY_AUTHORING:
                    problems.append(f"{rel}:{node.lineno}: {name}(...)")
                if name == "to_application":
                    problems.append(f"{rel}:{node.lineno}: to_application()")
    assert not problems, (
        "Examples/templates should use Flow, BaseNode/NodeGroup and typed results:\n"
        + "\n".join(problems)
    )
