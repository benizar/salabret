"""Typed attribute filters shared by project configuration and preparation."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import math
_OPERATOR_ALIASES = {
    "=": "eq",
    "==": "eq",
    "eq": "eq",
    "!=": "ne",
    "ne": "ne",
    ">": "gt",
    "gt": "gt",
    ">=": "gte",
    "gte": "gte",
    "<": "lt",
    "lt": "lt",
    "<=": "lte",
    "lte": "lte",
}
_ORDERED_OPERATORS = {"gt", "gte", "lt", "lte"}
_OPERATOR_SYMBOLS = {
    "eq": "=",
    "ne": "!=",
    "gt": ">",
    "gte": ">=",
    "lt": "<",
    "lte": "<=",
}


def _is_complex(value: object) -> bool:
    return isinstance(value, (Mapping, Sequence)) and not isinstance(value, str)


def _normalize_expression(expression: object) -> object:
    if not isinstance(expression, Mapping):
        if _is_complex(expression):
            raise ValueError("Attribute filter values must be scalar")
        return expression
    if set(expression) != {"operator", "value"}:
        raise ValueError(
            "Attribute filter expressions require only operator and value"
        )
    raw_operator = expression["operator"]
    if not isinstance(raw_operator, str):
        raise ValueError("Attribute filter operator must be a string")
    try:
        operator = _OPERATOR_ALIASES[raw_operator.strip().lower()]
    except KeyError as error:
        raise ValueError(
            f"Unsupported attribute filter operator: {raw_operator}"
        ) from error
    value = expression["value"]
    if _is_complex(value):
        raise ValueError("Attribute filter values must be scalar")
    if operator in _ORDERED_OPERATORS and (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(float(value))
    ):
        raise ValueError("Ordered attribute filters require a finite number")
    return {"operator": operator, "value": value}


def normalize_attribute_filters(
    filters: Mapping[str, object] | None,
) -> dict[str, object]:
    """Validate filters while preserving legacy scalar equality expressions."""
    normalized: dict[str, object] = {}
    for raw_name, expression in (filters or {}).items():
        if not isinstance(raw_name, str) or not raw_name.strip():
            raise ValueError("Attribute filters require non-empty field names")
        normalized[raw_name.strip()] = _normalize_expression(expression)
    return normalized


def attribute_filter_parts(expression: object) -> tuple[str, object]:
    """Return the canonical operator and value of one filter expression."""
    normalized = _normalize_expression(expression)
    if isinstance(normalized, Mapping):
        return str(normalized["operator"]), normalized["value"]
    return "eq", normalized


def matches_attribute_filter(actual: object, expression: object) -> bool:
    """Evaluate one normalized or legacy filter against a source value."""
    operator, expected = attribute_filter_parts(expression)
    if operator == "eq":
        return actual == expected
    if operator == "ne":
        return actual != expected
    if (
        isinstance(actual, bool)
        or not isinstance(actual, (int, float))
        or not math.isfinite(float(actual))
    ):
        raise ValueError("Ordered attribute filters require numeric source values")
    left = float(actual)
    right = float(expected)  # normalized ordered expressions are numeric
    if operator == "gt":
        return left > right
    if operator == "gte":
        return left >= right
    if operator == "lt":
        return left < right
    return left <= right


def format_attribute_filter(name: str, expression: object) -> str:
    """Format one filter expression for preflight and diagnostics."""
    operator, value = attribute_filter_parts(expression)
    rendered = str(value).lower() if isinstance(value, bool) else str(value)
    return f"{name} {_OPERATOR_SYMBOLS[operator]} {rendered}"
