#!/usr/bin/env python3
"""Salabret command entry point. Register independently testable Click groups."""

import sys
from pathlib import Path

import click

if __name__ == '__main__' and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.commands.legacy import analyze, config, fetch, modules, run
from scripts.commands.masks import masks_group
from scripts.commands.models import models_group
from scripts.commands.projects import project_group
from scripts.commands.trials import test_group
from scripts.commands.web_review import review_group, web_group


@click.group()
@click.version_option(version="0.1.0")
def cli() -> None:
    """Salabret — seed-guided geospatial segmentation."""


for command in (run, modules, config, analyze, fetch, project_group, test_group, models_group, masks_group, web_group, review_group):
    cli.add_command(command)


if __name__ == "__main__":
    cli()
