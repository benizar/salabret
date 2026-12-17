"""Select a trusted architecture implementation from a model declaration."""

from __future__ import annotations

from importlib import import_module
from pathlib import Path
from typing import Any, Callable

from PIL import Image

from ..model_adapters import DETECTOR_ADAPTERS
from ..model_catalog import model_definition

from .pixels import RawDetection


def _runner_for(
    model_name: str,
    config: dict[str, Any],
    device_name: str,
    model_cache: Path,
) -> tuple[Callable[[Image.Image], list[RawDetection]], Callable[[], None]]:
    adapter = model_definition(model_name).adapter
    if adapter not in DETECTOR_ADAPTERS:
        raise ValueError(f"Unsupported inference adapter for {model_name}: {adapter}")
    module, factory = DETECTOR_ADAPTERS[adapter]
    runner = getattr(import_module(f'.{module}', __package__), factory)
    return runner(config, device_name, model_cache)
