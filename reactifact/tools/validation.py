"""Dependency-free JSON Schema validation for tool arguments.

`@tool`/`FunctionTool` derive a Pydantic model from the signature and validate
arguments through it. Raw `Tool` subclasses only carry a JSON Schema dict, so
this module provides a small, dependency-free Draft 2020-12 subset validator
used by the execution instrumentation (`Tool.validate_args` / `invoke_tool`).

Covered: `type`, `required`, `properties`, `patternProperties`,
`additionalProperties`, `minProperties`, `maxProperties`, `enum`, `const`,
`anyOf`/`oneOf`/`allOf`/`not`, `if`/`then`/`else`, `items`/`prefixItems`,
`minItems`/`maxItems`/`uniqueItems`, `contains`, string length/pattern,
numeric bounds/multipleOf, and local `$ref` pointers (`#/$defs/...`,
`#/definitions/...`, or any `#/...` JSON Pointer). Unknown keywords are
ignored on purpose: the validator is a safety net, not a full implementation.
"""

from __future__ import annotations

import json
import math
import re
from typing import Any

_MAX_DEPTH = 32


def _json_type(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return type(value).__name__


def _matches_type(expected: str, value: Any) -> bool:
    if expected == "null":
        return value is None
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "string":
        return isinstance(value, str)
    if expected == "array":
        return isinstance(value, list)
    if expected == "object":
        return isinstance(value, dict)
    return True


def _resolve_ref(ref: str, root: Any) -> Any:
    if ref == "#":
        return root
    if not ref.startswith("#/"):
        return None
    node = root
    for raw_part in ref[2:].split("/"):
        part = raw_part.replace("~1", "/").replace("~0", "~")
        if isinstance(node, dict) and part in node:
            node = node[part]
        elif isinstance(node, list) and part.isdigit():
            index = int(part)
            if 0 <= index < len(node):
                node = node[index]
            else:
                return None
        else:
            return None
    return node


def _validate_children(
    schema: Any, value: Any, path: str, root: Any, errors: list[str], depth: int
) -> list[str]:
    nested: list[str] = []
    _validate(schema, value, path, root, nested, depth + 1)
    return nested


def _child_path(path: str, key: Any) -> str:
    if isinstance(key, int):
        return f"{path}[{key}]"
    if path == "$":
        return str(key)
    return f"{path}.{key}"


def validate_json_schema(schema: Any, value: Any) -> list[str]:
    """Return human-readable validation errors (empty list when valid)."""
    errors: list[str] = []
    _validate(schema, value, "$", schema, errors, 0)
    return errors


def _validate(
    schema: Any,
    value: Any,
    path: str,
    root: Any,
    errors: list[str],
    depth: int,
) -> None:
    if depth > _MAX_DEPTH:
        return
    if schema is True or schema is None:
        return
    if schema is False:
        errors.append(f"{path}: no value is allowed here")
        return
    if not isinstance(schema, dict):
        return

    ref = schema.get("$ref")
    if isinstance(ref, str):
        target = _resolve_ref(ref, root)
        if target is not None:
            _validate(target, value, path, root, errors, depth + 1)

    expected = schema.get("type")
    if isinstance(expected, str):
        if not _matches_type(expected, value):
            errors.append(f"{path}: expected type {expected}, got {_json_type(value)}")
    elif isinstance(expected, (list, tuple)):
        types = [str(item) for item in expected]
        if types and not any(_matches_type(item, value) for item in types):
            errors.append(
                f"{path}: expected type {' or '.join(types)}, got {_json_type(value)}"
            )

    if (
        "enum" in schema
        and isinstance(schema["enum"], (list, tuple))
        and not any(value == item for item in schema["enum"])
    ):
        errors.append(f"{path}: value is not one of the allowed values")
    if "const" in schema and value != schema["const"]:
        errors.append(f"{path}: value must equal {schema['const']!r}")

    all_of = schema.get("allOf")
    if isinstance(all_of, list):
        for sub in all_of:
            _validate(sub, value, path, root, errors, depth + 1)
    any_of = schema.get("anyOf")
    if isinstance(any_of, list) and not any(
        not _validate_children(sub, value, path, root, errors, depth) for sub in any_of
    ):
        errors.append(f"{path}: value does not match any allowed schema")
    one_of = schema.get("oneOf")
    if isinstance(one_of, list):
        matches = sum(
            1
            for sub in one_of
            if not _validate_children(sub, value, path, root, errors, depth)
        )
        if matches != 1:
            errors.append(f"{path}: value must match exactly one allowed schema")
    if "not" in schema and not _validate_children(
        schema["not"], value, path, root, errors, depth
    ):
        errors.append(f"{path}: value matches a forbidden schema")
    if "if" in schema:
        condition_matches = not _validate_children(
            schema["if"], value, path, root, errors, depth
        )
        branch = schema.get("then") if condition_matches else schema.get("else")
        if branch is not None:
            _validate(branch, value, path, root, errors, depth + 1)

    if isinstance(value, dict):
        _validate_object(schema, value, path, root, errors, depth)
    if isinstance(value, list):
        _validate_array(schema, value, path, root, errors, depth)
    if isinstance(value, str):
        _validate_string(schema, value, path, errors)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        _validate_number(schema, value, path, errors)


def _validate_object(
    schema: dict[str, Any],
    value: dict[str, Any],
    path: str,
    root: Any,
    errors: list[str],
    depth: int,
) -> None:
    required = schema.get("required")
    if isinstance(required, (list, tuple)):
        for key in required:
            if isinstance(key, str) and key not in value:
                errors.append(f"{_child_path(path, key)}: required property is missing")
    min_properties = schema.get("minProperties")
    if isinstance(min_properties, int) and len(value) < min_properties:
        errors.append(
            f"{path}: expected at least {min_properties} properties, got {len(value)}"
        )
    max_properties = schema.get("maxProperties")
    if isinstance(max_properties, int) and len(value) > max_properties:
        errors.append(
            f"{path}: expected at most {max_properties} properties, got {len(value)}"
        )

    properties = schema.get("properties")
    props = properties if isinstance(properties, dict) else {}
    pattern_properties = schema.get("patternProperties")
    patterns = pattern_properties if isinstance(pattern_properties, dict) else {}
    matched: set[str] = set()
    for key, item in value.items():
        child = _child_path(path, key)
        if key in props:
            matched.add(key)
            _validate(props[key], item, child, root, errors, depth + 1)
        for pattern, subschema in patterns.items():
            try:
                hit = bool(re.search(pattern, str(key)))
            except re.error:
                hit = False
            if hit:
                matched.add(key)
                _validate(subschema, item, child, root, errors, depth + 1)
    additional = schema.get("additionalProperties")
    if additional is not None:
        extras = [key for key in value if key not in matched]
        if additional is False:
            for key in extras:
                errors.append(
                    f"{_child_path(path, key)}: additional property is not allowed"
                )
        elif isinstance(additional, dict):
            for key in extras:
                _validate(
                    additional,
                    value[key],
                    _child_path(path, key),
                    root,
                    errors,
                    depth + 1,
                )


def _validate_array(
    schema: dict[str, Any],
    value: list[Any],
    path: str,
    root: Any,
    errors: list[str],
    depth: int,
) -> None:
    prefix_items = schema.get("prefixItems")
    start = 0
    if isinstance(prefix_items, list):
        for index, subschema in enumerate(prefix_items):
            if index >= len(value):
                break
            _validate(
                subschema,
                value[index],
                _child_path(path, index),
                root,
                errors,
                depth + 1,
            )
        start = len(prefix_items)
    items = schema.get("items")
    if isinstance(items, list):
        # Draft-07 tuple validation, still common in hand-written schemas.
        for index, subschema in enumerate(items):
            if index >= len(value):
                break
            _validate(
                subschema,
                value[index],
                _child_path(path, index),
                root,
                errors,
                depth + 1,
            )
        start = max(start, len(items))
    elif items is not None:
        for index in range(start, len(value)):
            _validate(
                items,
                value[index],
                _child_path(path, index),
                root,
                errors,
                depth + 1,
            )
    min_items = schema.get("minItems")
    if isinstance(min_items, int) and len(value) < min_items:
        errors.append(f"{path}: expected at least {min_items} items, got {len(value)}")
    max_items = schema.get("maxItems")
    if isinstance(max_items, int) and len(value) > max_items:
        errors.append(f"{path}: expected at most {max_items} items, got {len(value)}")
    if schema.get("uniqueItems") is True:
        seen: set[str] = set()
        for item in value:
            key = json.dumps(item, sort_keys=True, default=str)
            if key in seen:
                errors.append(f"{path}: items must be unique")
                break
            seen.add(key)
    contains = schema.get("contains")
    if (
        contains is not None
        and isinstance(contains, (dict, bool))
        and not any(
            not _validate_children(contains, item, path, root, errors, depth)
            for item in value
        )
    ):
        errors.append(f"{path}: array must contain a matching item")


def _validate_string(
    schema: dict[str, Any], value: str, path: str, errors: list[str]
) -> None:
    min_length = schema.get("minLength")
    if isinstance(min_length, int) and len(value) < min_length:
        errors.append(f"{path}: string is shorter than minLength {min_length}")
    max_length = schema.get("maxLength")
    if isinstance(max_length, int) and len(value) > max_length:
        errors.append(f"{path}: string is longer than maxLength {max_length}")
    pattern = schema.get("pattern")
    if isinstance(pattern, str):
        try:
            if re.search(pattern, value) is None:
                errors.append(f"{path}: string does not match pattern {pattern!r}")
        except re.error:
            pass


def _validate_number(
    schema: dict[str, Any], value: int | float, path: str, errors: list[str]
) -> None:
    minimum = schema.get("minimum")
    if (
        isinstance(minimum, (int, float))
        and not isinstance(minimum, bool)
        and value < minimum
    ):
        errors.append(f"{path}: value must be >= {minimum}")
        return
    maximum = schema.get("maximum")
    if (
        isinstance(maximum, (int, float))
        and not isinstance(maximum, bool)
        and value > maximum
    ):
        errors.append(f"{path}: value must be <= {maximum}")
        return
    exclusive_minimum = schema.get("exclusiveMinimum")
    if exclusive_minimum is True:
        bound = schema.get("minimum")
        if (
            isinstance(bound, (int, float))
            and not isinstance(bound, bool)
            and value <= bound
        ):
            errors.append(f"{path}: value must be > {bound}")
            return
    elif isinstance(exclusive_minimum, (int, float)) and not isinstance(
        exclusive_minimum, bool
    ):
        if value <= exclusive_minimum:
            errors.append(f"{path}: value must be > {exclusive_minimum}")
            return
    exclusive_maximum = schema.get("exclusiveMaximum")
    if exclusive_maximum is True:
        bound = schema.get("maximum")
        if (
            isinstance(bound, (int, float))
            and not isinstance(bound, bool)
            and value >= bound
        ):
            errors.append(f"{path}: value must be < {bound}")
            return
    elif isinstance(exclusive_maximum, (int, float)) and not isinstance(
        exclusive_maximum, bool
    ):
        if value >= exclusive_maximum:
            errors.append(f"{path}: value must be < {exclusive_maximum}")
            return
    multiple_of = schema.get("multipleOf")
    if (
        isinstance(multiple_of, (int, float))
        and not isinstance(multiple_of, bool)
        and multiple_of > 0
    ):
        quotient = value / multiple_of
        if not math.isclose(quotient, round(quotient), rel_tol=1e-9, abs_tol=1e-9):
            errors.append(f"{path}: value must be a multiple of {multiple_of}")


__all__ = ["validate_json_schema"]
