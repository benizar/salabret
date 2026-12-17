"""Typed scalars used to decode project and plan forms."""

from __future__ import annotations

import math
from typing import Any, Mapping
from urllib.parse import urlparse


def _text(payload: Mapping[str, Any], name: str, *, required: bool = True) -> str:
    value = str(payload.get(name, "")).strip()
    if required and not value:
        raise ValueError(f"Project field '{name}' is required")
    return value


def _url(value: str, name: str) -> str:
    parsed = urlparse(value)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError(f"Project field '{name}' must be an HTTP(S) URL")
    return value


def _integer(
    payload: Mapping[str, Any],
    name: str,
    *,
    minimum: int | None = None,
    maximum: int | None = None,
) -> int:
    try:
        value = int(payload[name])
    except (KeyError, TypeError, ValueError) as error:
        raise ValueError(f"Project field '{name}' must be an integer") from error
    if minimum is not None and value < minimum:
        raise ValueError(f"Project field '{name}' must be at least {minimum}")
    if maximum is not None and value > maximum:
        raise ValueError(f"Project field '{name}' must be at most {maximum}")
    return value


def _number(
    payload: Mapping[str, Any],
    name: str,
    *,
    default: float,
    minimum: float | None = None,
    maximum: float | None = None,
) -> float:
    raw_value = payload.get(name, default)
    try:
        value = float(raw_value)
    except (TypeError, ValueError) as error:
        raise ValueError(f"Project field '{name}' must be a number") from error
    if not math.isfinite(value):
        raise ValueError(f"Project field '{name}' must be finite")
    if minimum is not None and value < minimum:
        raise ValueError(f"Project field '{name}' must be at least {minimum}")
    if maximum is not None and value > maximum:
        raise ValueError(f"Project field '{name}' must be at most {maximum}")
    return value


def _year_or_edition(payload: Mapping[str, Any], name: str) -> int | str:
    raw_value = payload.get(name)
    if isinstance(raw_value, bool) or raw_value is None:
        raise ValueError(f"Project field '{name}' requires a date or edition")
    value = str(raw_value).strip()
    if not value:
        raise ValueError(f"Project field '{name}' requires a date or edition")
    if value.isdigit():
        year = int(value)
        if not 1900 <= year <= 2100:
            raise ValueError(
                f"Project field '{name}' year must be between 1900 and 2100"
            )
        return year
    if len(value) > 100:
        raise ValueError(f"Project field '{name}' edition is too long")
    return value


def _lines(
    payload: Mapping[str, Any],
    name: str,
    defaults: list[str],
) -> list[str]:
    raw_values = payload.get(name)
    if raw_values is None:
        return list(defaults)
    if isinstance(raw_values, str):
        raw_values = raw_values.splitlines()
    if not isinstance(raw_values, list):
        raise ValueError(f"Project field '{name}' must be a list or text lines")
    values = [str(value).strip() for value in raw_values if str(value).strip()]
    return values
