"""Shared command configuration and run-result formatting."""

from __future__ import annotations

from pathlib import Path
from typing import Any
import sys

import click
import yaml


PROJECT_ROOT = Path(__file__).resolve().parents[2]
CONFIG_PATH = PROJECT_ROOT / "config.yaml"


def load_config() -> dict:
    """Load global configuration."""
    if not CONFIG_PATH.exists():
        click.echo(f"ERROR: Config file not found: {CONFIG_PATH}")
        sys.exit(1)
    with CONFIG_PATH.open(encoding='utf-8') as stream:
        return yaml.safe_load(stream)


def get_modules_dir() -> Path:
    """Get modules directory path."""
    return PROJECT_ROOT / "modules"


def list_modules() -> list[str]:
    """List available modules."""
    modules_dir = get_modules_dir()
    if not modules_dir.exists():
        return []
    return [
        d.name
        for d in modules_dir.iterdir()
        if d.is_dir() and (d / "__init__.py").exists()
    ]


def load_module_config(module_name: str) -> dict:
    """Load module-specific configuration."""
    module_config_path = get_modules_dir() / module_name / "config.yaml"
    if module_config_path.exists():
        with module_config_path.open(encoding='utf-8') as stream:
            return yaml.safe_load(stream)
    return {}


def _show_project_result(result: dict[str, Any]) -> None:
    """Print the stable summary shared by project runs and tests."""
    click.echo(f"  Samples:    {result['sample_count']}")
    click.echo(f"  Detections: {result['detection_count']}")
    click.echo(f"  Consensus:  {result['consensus_count']}")
    click.echo(f"  Masks:      {result['mask_count']}")
    click.echo(f"  Installations: {result['installation_count']}")
    click.echo(f"  Output:     {result['output_dir']}")


def _source_filters(values: tuple[str, ...]) -> dict[str, object]:
    """Parse repeated ATTRIBUTE=VALUE filters using YAML scalar values."""
    filters: dict[str, object] = {}
    for raw_value in values:
        if "=" not in raw_value:
            raise click.BadParameter(
                "source filters must use ATTRIBUTE=VALUE",
                param_hint="--source-filter",
            )
        name, serialized = raw_value.split("=", 1)
        name = name.strip()
        value = yaml.safe_load(serialized)
        if not name or isinstance(value, (dict, list)):
            raise click.BadParameter(
                "source filters require a non-empty attribute and scalar value",
                param_hint="--source-filter",
            )
        filters[name] = value
    return filters
