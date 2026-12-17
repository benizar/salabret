"""Standalone consolidation of external mask datasets."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import click


@click.group("masks")
def masks_group() -> None:
    """Normalize and consolidate mask datasets."""


@masks_group.command("consolidate")
@click.argument(
    "inputs",
    nargs=-1,
    required=True,
    type=click.Path(exists=True, path_type=Path),
)
@click.option("--target-crs", required=True, help="Metric working CRS.")
@click.option("--source-crs", default=None, help="Override input GeoJSON CRS.")
@click.option("--layer", default=None, help="GeoPackage input layer.")
@click.option("--id-property", default="mask_id", show_default=True)
@click.option("--seed-property", default="sample_id", show_default=True)
@click.option("--score-property", default=None)
@click.option("--iou-threshold", type=float, default=0.50, show_default=True)
@click.option("--iom-threshold", type=float, default=0.80, show_default=True)
@click.option("--max-area-ratio", type=float, default=4.0, show_default=True)
@click.option("--max-gap", type=float, default=2.0, show_default=True)
@click.option(
    "--output-dir",
    required=True,
    type=click.Path(path_type=Path),
)
def consolidate_masks(
    inputs: tuple[Path, ...],
    target_crs: str,
    source_crs: str | None,
    layer: str | None,
    id_property: str,
    seed_property: str,
    score_property: str | None,
    iou_threshold: float,
    iom_threshold: float,
    max_area_ratio: float,
    max_gap: float,
    output_dir: Path,
) -> None:
    """Deduplicate masks globally and group installation candidates."""
    from salabret_masks import (
        DuplicateConfig,
        deduplicate_masks,
        group_installations,
        load_many_masks,
        write_geojson,
        write_geopackage,
    )

    configured_inputs = []
    for index, path in enumerate(inputs, start=1):
        options: dict[str, Any] = {
            "source_name": f"{path.stem}-{index}",
            "id_property": id_property,
            "seed_property": seed_property,
            "score_property": score_property,
        }
        if source_crs is not None:
            options["source_crs"] = source_crs
        if layer is not None:
            options["layer"] = layer
        configured_inputs.append((path, options))
    try:
        records = load_many_masks(configured_inputs, target_crs=target_crs)
        deduplicated = deduplicate_masks(
            records,
            config=DuplicateConfig(
                iou_threshold=iou_threshold,
                iom_threshold=iom_threshold,
                max_area_ratio=max_area_ratio,
            ),
        )
        installations = group_installations(deduplicated, max_gap=max_gap)
        output_dir.mkdir(parents=True, exist_ok=True)
        write_geojson(
            installations,
            output_dir / "installations.geojson",
        )
        if installations:
            write_geopackage(
                installations,
                output_dir / "installations.gpkg",
                layer="installations",
            )
    except (OSError, ValueError) as error:
        raise click.ClickException(str(error)) from error
    click.echo(f"Input masks:          {len(records)}")
    click.echo(f"Deduplicated masks:   {len(deduplicated)}")
    click.echo(f"Installations:        {len(installations)}")
    click.echo(f"Output:               {output_dir}")
