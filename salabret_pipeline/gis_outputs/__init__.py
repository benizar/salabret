"""Build GIS layers and publish the portable review workspace for one run."""

from collections.abc import Callable
from pathlib import Path
from typing import Any

FeatureLayers = dict[str, list[dict[str, Any]]]
SourceLineage = Callable[[str], dict[str, str]]
SerializePath = Callable[[Path], str]
