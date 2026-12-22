"""Ordered tool traces and aggregate usage from the existing review audit."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Sequence
from typing import Any

from .models import AuditEvent

_TOOL = re.compile(r"[a-z][a-z0-9_]*(?::[a-z][a-z0-9_]*)?")


def parse_geometry_tools(value: object) -> tuple[str, ...]:
    """Validate optional tool names without recording input coordinates or parameters."""
    if value is None:
        return ()
    if not isinstance(value, list) or len(value) > 256 or any(
        not isinstance(tool, str) or len(tool) > 80 or not _TOOL.fullmatch(tool)
        for tool in value
    ):
        raise ValueError("El registre d’eines ha de contindre fins a 256 identificadors vàlids.")
    return tuple(value)


def geometry_audit_payload(tools: Sequence[str], operator: str | None) -> dict[str, Any]:
    """Describe the tools in a successful edit and its project operator, if known."""
    return {
        **({"geometry_tools": list(tools)} if tools else {}),
        **({"operator": operator} if operator else {}),
    }


def geometry_usage(events: Iterable[AuditEvent]) -> dict[str, Any]:
    """Count tools and ordered combinations without exposing operators or captures."""
    tools: Counter[str] = Counter()
    sequences: Counter[tuple[str, ...]] = Counter()
    for event in events:
        trace = event.payload.get("geometry_tools")
        if not isinstance(trace, list) or not trace or not all(isinstance(tool, str) for tool in trace):
            continue
        tools.update(trace)
        sequences[tuple(trace)] += 1
    return {
        "recorded_edits": sum(sequences.values()),
        "tools": [
            {"tool": tool, "count": count}
            for tool, count in sorted(tools.items(), key=lambda entry: (-entry[1], entry[0]))
        ],
        "sequences": [
            {"tools": list(sequence), "count": count}
            for sequence, count in sorted(sequences.items(), key=lambda entry: (-entry[1], entry[0]))
        ],
    }
