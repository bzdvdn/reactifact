"""Evaluation of per-artifact and aggregate expectations."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from typing import Any

from pydantic import BaseModel

from ..artifacts import Artifact
from ..types import type_id_of
from ._type_ref import _artifact_type_matches, _artifact_type_name
from .models import (
    AggregateExpectation,
    AggregateOp,
    Expectation,
    ExpectationOp,
    ExpectationResult,
)

_MISSING = object()


def _resolve_field(data: Any, path: str) -> Any:
    if not path:
        return data
    current: Any = data
    for part in path.split("."):
        if part == "":
            return _MISSING
        if isinstance(current, Mapping):
            if part not in current:
                return _MISSING
            current = current[part]
        elif isinstance(current, (list, tuple)) and part.isdigit():
            index = int(part)
            if index >= len(current):
                return _MISSING
            current = current[index]
        elif hasattr(current, part):
            current = getattr(current, part)
        else:
            return _MISSING
    return current


def _display(value: Any) -> str:
    if value is _MISSING:
        return "<missing>"
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)
    except Exception:  # noqa: BLE001 — best-effort display for diagnostics
        return repr(value)


def _compare(op: ExpectationOp, actual: Any, expected: Any) -> tuple[bool, str]:
    if op is ExpectationOp.EXISTS:
        return actual is not _MISSING and actual is not None, ""
    if op is ExpectationOp.NOT_EXISTS:
        return actual is _MISSING or actual is None, ""
    if actual is _MISSING:
        return False, "field is missing"
    try:
        if op is ExpectationOp.EQ:
            passed = actual == expected
        elif op is ExpectationOp.NE:
            passed = actual != expected
        elif op is ExpectationOp.IN:
            passed = actual in expected
        elif op is ExpectationOp.NOT_IN:
            passed = actual not in expected
        elif op is ExpectationOp.GT:
            passed = actual > expected
        elif op is ExpectationOp.GE:
            passed = actual >= expected
        elif op is ExpectationOp.LT:
            passed = actual < expected
        elif op is ExpectationOp.LE:
            passed = actual <= expected
        elif op is ExpectationOp.CONTAINS:
            passed = expected in actual
        elif op is ExpectationOp.MATCHES:
            passed = re.search(str(expected), str(actual)) is not None
        else:  # pragma: no cover - enum exhaustiveness
            passed = False
    except (TypeError, ValueError) as exc:
        return False, f"comparison error: {type(exc).__name__}: {exc}"
    return bool(passed), ""


def evaluate_expectation(
    expectation: Expectation,
    artifact: Artifact[Any] | BaseModel | Any,
    *,
    artifact_id: str = "",
    artifact_type: str = "",
    artifact_type_id: str = "",
    artifact_version: int = 0,
    manifest_sha256: str = "",
) -> ExpectationResult | None:
    """Evaluate one expectation; `None` when its `artifact_type` does not match."""
    artifact_data_type = ""
    if isinstance(artifact, Artifact):
        data = artifact.data
        artifact_id = artifact.id
        artifact_version = artifact.version
        artifact_data_type = artifact.data_type
    else:
        data = artifact
    actual_type = artifact_type or type(data).__name__
    actual_type_id = artifact_type_id or artifact_data_type or type_id_of(type(data))
    if not _artifact_type_matches(
        expectation.artifact_type,
        expectation.artifact_type_id,
        data,
        actual_name=actual_type,
        actual_id=actual_type_id,
    ):
        return None
    actual = _resolve_field(data, expectation.field)
    passed, error = _compare(expectation.op, actual, expectation.value)
    expected_show = (
        ""
        if expectation.op in {ExpectationOp.EXISTS, ExpectationOp.NOT_EXISTS}
        else _display(expectation.value)
    )
    actual_show = _display(actual)
    if passed:
        message = ""
    elif expectation.message:
        message = expectation.message
    elif error:
        message = f"{expectation.field or 'artifact'}: {error}"
    else:
        target = expectation.field or "artifact"
        message = (
            f"{target}: expected {expectation.op.value} {expected_show}, "
            f"got {actual_show}"
        )
    return ExpectationResult(
        expectation_id=expectation.id,
        artifact_id=artifact_id,
        artifact_type=actual_type,
        artifact_type_id=actual_type_id,
        artifact_version=artifact_version,
        passed=passed,
        op=expectation.op,
        field=expectation.field,
        expected=expected_show,
        actual=actual_show,
        message=message,
        manifest_sha256=manifest_sha256,
    )


def _aggregate_value(
    expectation: AggregateExpectation, values: list[Any]
) -> tuple[Any, str]:
    op = expectation.aggregate
    if op is AggregateOp.COUNT:
        return len(values), ""
    if op is AggregateOp.DISTINCT_COUNT:
        present = [value for value in values if value is not _MISSING]
        return len({_display(value) for value in present}), ""
    missing = [value for value in values if value is _MISSING or value is None]
    if missing and op not in {AggregateOp.ALL, AggregateOp.ANY}:
        return _MISSING, f"field is missing on {len(missing)} artifact(s)"
    if op is AggregateOp.ALL:
        return bool(values) and all(
            bool(value) for value in values if value is not _MISSING
        ), ""
    if op is AggregateOp.ANY:
        return any(bool(value) for value in values if value is not _MISSING), ""
    present_values = [value for value in values if value is not _MISSING]
    if not present_values:
        return _MISSING, "no matching artifacts"
    try:
        if op is AggregateOp.SUM:
            return sum(present_values), ""
        if op is AggregateOp.MIN:
            return min(present_values), ""
        if op is AggregateOp.MAX:
            return max(present_values), ""
        if op is AggregateOp.MEAN:
            return sum(present_values) / len(present_values), ""
    except TypeError as exc:
        return _MISSING, f"comparison error: {type(exc).__name__}: {exc}"
    return _MISSING, "unknown aggregate"  # pragma: no cover


def evaluate_aggregate_expectation(
    expectation: AggregateExpectation,
    artifacts: Sequence[Artifact[Any] | BaseModel | Any],
    *,
    manifest_sha256: str = "",
) -> ExpectationResult:
    """Evaluate one aggregate expectation over all matching artifacts."""
    values: list[Any] = []
    matched_type_id = ""
    for item in artifacts:
        data = item.data if isinstance(item, Artifact) else item
        actual_id = (
            item.data_type if isinstance(item, Artifact) else type_id_of(type(data))
        )
        if not _artifact_type_matches(
            expectation.artifact_type,
            expectation.artifact_type_id,
            data,
            actual_id=actual_id,
        ):
            continue
        matched_type_id = actual_id
        values.append(_resolve_field(data, expectation.field))
    display_type = _artifact_type_name(expectation.artifact_type)
    actual, error = _aggregate_value(expectation, values)
    if actual is _MISSING:
        passed = False
    else:
        passed, compare_error = _compare(expectation.op, actual, expectation.value)
        if compare_error and not error:
            error = compare_error
    expected_show = (
        ""
        if expectation.op in {ExpectationOp.EXISTS, ExpectationOp.NOT_EXISTS}
        else _display(expectation.value)
    )
    actual_show = _display(actual)
    if passed:
        message = ""
    elif expectation.message:
        message = expectation.message
    elif error:
        message = f"{expectation.aggregate.value} over {display_type}: {error}"
    else:
        message = (
            f"{expectation.aggregate.value} over {display_type} "
            f"(field {expectation.field or 'artifact'}): expected "
            f"{expectation.op.value} {expected_show}, got {actual_show}"
        )
    return ExpectationResult(
        expectation_id=expectation.id,
        artifact_type=display_type,
        artifact_type_id=matched_type_id or expectation.artifact_type_id,
        passed=passed,
        op=expectation.op,
        field=expectation.field,
        expected=expected_show,
        actual=actual_show,
        message=message,
        manifest_sha256=manifest_sha256,
        aggregate=expectation.aggregate.value,
    )


__all__ = ["evaluate_aggregate_expectation", "evaluate_expectation"]
