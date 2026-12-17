"""Normalize manifest values and measured quantities for JSON statistics."""

from __future__ import annotations

from typing import Any
import hashlib
import json
import math


def _json_value(value: object) -> Any:
    try:
        return json.loads(str(value))
    except (TypeError, ValueError, json.JSONDecodeError):
        return None


def _json_mapping(value: object) -> dict[str, Any]:
    parsed = _json_value(value)
    return parsed if isinstance(parsed, dict) else {}


def _json_safe(value: Any) -> Any:
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    return None


def _optional_text(value: Any) -> str | None:
    if value is None or value == "":
        return None
    return str(value)


def _fingerprint(value: object) -> str | None:
    safe_value = _json_safe(value)
    if safe_value in (None, [], {}):
        return None
    encoded = json.dumps(
        safe_value,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _area(properties: dict[str, Any]) -> float | None:
    value = properties.get("area_m2")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    area = float(value)
    return area if math.isfinite(area) and area >= 0 else None


def _sum_area(values: list[float]) -> float | None:
    if not values:
        return None
    try:
        total = math.fsum(values)
    except OverflowError:
        return None
    return total if math.isfinite(total) else None


def _finite_number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _nonnegative_integer(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value
