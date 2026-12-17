"""Materialize ortho contexts and tile regular model chips on the native grid."""

from __future__ import annotations

from pathlib import Path
from typing import Any
import numpy as np
import rasterio
import yaml
from rasterio.transform import array_bounds
from rasterio.windows import Window
from shapely.geometry import box
from ..config import project_path
from ..imagery import (
    ImagerySource,
    RasterGrid,
    build_imagery_source,
    materialize_context,
    normalize_imagery_config,
)
from ..imagery.wms import redact_url
from ..types import Chip, Seed

from .windows import aligned_context_bounds


def fetch_context_ortho(
    seed: Seed,
    imagery_config: dict[str, Any],
    sample_dir: Path,
    *,
    overwrite: bool = False,
    base_dir: Path | None = None,
    source: ImagerySource | None = None,
    normalized_config: dict[str, Any] | None = None,
    refresh_source: bool = True,
    bounds: tuple[float, float, float, float] | None = None,
) -> tuple[Path, dict[str, Any]]:
    """Materialize one native-resolution context from configured imagery."""
    sample_dir.mkdir(parents=True, exist_ok=True)
    output_path = sample_dir / "context.tif"
    metadata_path = sample_dir / "context.yaml"
    normalized = normalized_config or normalize_imagery_config(imagery_config)
    minimum_coverage = float(normalized["minimum_coverage"])
    resolution = float(normalized["resolution_m"])
    target_bounds = bounds or aligned_context_bounds(
        seed.point, float(normalized["context_size_m"]), resolution
    )
    grid = RasterGrid.from_bounds(
        target_bounds,
        crs=normalized["crs"],
        resolution=resolution,
    )
    legacy_expected = {
        "service_url": (
            redact_url(str(normalized["service_url"]))
            if normalized.get("service_url") is not None
            else None
        ),
        "layer": normalized.get("layer"),
        "crs": grid.crs.to_string(),
        "resolution_m": resolution,
        "bounds": list(grid.bounds),
        "width": grid.width,
        "height": grid.height,
    }
    if (
        "sources" not in imagery_config
        and output_path.exists()
        and metadata_path.exists()
        and not overwrite
    ):
        with metadata_path.open(encoding="utf-8") as stream:
            stored = yaml.safe_load(stream) or {}
        if all(
            stored.get(key) == value
            for key, value in legacy_expected.items()
        ):
            _validate_context(output_path, legacy_expected)
            coverage_fraction = _context_coverage(output_path)
            if coverage_fraction < minimum_coverage:
                raise RuntimeError(
                    "Insufficient imagery coverage: "
                    f"{coverage_fraction:.6f} is below the configured minimum "
                    f"of {minimum_coverage:.6f}"
                )
            return output_path, stored

    imagery_source = source
    if imagery_source is None:
        imagery_source = build_imagery_source(
            normalized,
            base_dir=base_dir or project_path("."),
        )
        refresh_source = False
    provenance = {
        key: normalized[key]
        for key in (
            "provider",
            "product",
            "year",
            "attribution",
            "license",
            "published_at",
            "terms_url",
        )
        if key in normalized
    }
    if "sources" not in imagery_config:
        provenance.update(
            {
                "service_url": redact_url(str(normalized["service_url"])),
                "layer": normalized["layer"],
            }
        )
    return materialize_context(
        imagery_source,
        grid,
        output_path,
        metadata_path,
        overwrite=overwrite,
        metadata=provenance,
        minimum_coverage=minimum_coverage,
        refresh_source=refresh_source,
    )


def _validate_context(path: Path, expected: dict[str, Any]) -> None:
    with rasterio.open(path) as dataset:
        if dataset.width != expected["width"] or dataset.height != expected["height"]:
            raise ValueError(f"Unexpected raster dimensions in {path}")
        if dataset.count < 3:
            raise ValueError(f"Expected RGB imagery in {path}")
        if dataset.crs is None or dataset.crs.to_string() != expected["crs"]:
            raise ValueError(f"Unexpected or missing CRS in {path}: {dataset.crs}")
        if not np.isclose(abs(dataset.transform.a), expected["resolution_m"]):
            raise ValueError(f"Unexpected raster resolution in {path}")


def _context_coverage(path: Path) -> float:
    with rasterio.open(path) as dataset:
        valid_pixels = int(np.count_nonzero(dataset.dataset_mask()))
        return valid_pixels / (dataset.width * dataset.height)


def _grid_offsets(total_px: int, tile_px: int, overlap_px: int) -> list[int]:
    """Return edge-anchored offsets whose windows cover an entire dimension."""
    tile_px = min(tile_px, total_px)
    if tile_px == total_px:
        return [0]
    stride = tile_px - overlap_px
    if stride <= 0:
        raise ValueError("Chip overlap must be smaller than chip size")
    final_offset = total_px - tile_px
    offsets = list(range(0, final_offset + 1, stride))
    if offsets[-1] != final_offset:
        offsets.append(final_offset)
    return offsets


def chip_axis(total_px: int, resolution: float, size_m: float, overlap_m: float) -> tuple[int, list[int]]:
    """Plan one axis of the edge-anchored, native-resolution model grid."""
    tile = min(total_px, max(1, round(size_m / resolution)))
    return tile, _grid_offsets(total_px, tile, round(overlap_m / resolution))


def create_context_chips(
    sample: Seed,
    context_path: Path,
    chip_config: dict[str, Any],
    sample_dir: Path,
    *,
    sample_id: str | None = None,
    model_name: str | None = None,
    overwrite: bool = False,
) -> list[Chip]:
    """Tile the complete context with overlapping native-resolution chips."""
    if chip_config.get("strategy", "regular_grid") != "regular_grid":
        raise ValueError(f"Unsupported chip strategy: {chip_config['strategy']}")
    size_m = float(chip_config["size_m"])
    overlap_m = float(chip_config.get("overlap_m", 0))
    if size_m <= 0 or overlap_m < 0 or overlap_m >= size_m:
        raise ValueError("Chip size must be positive and overlap must be in [0, size)")

    chips_dir = (
        sample_dir / "crops" / model_name
        if model_name is not None
        else sample_dir / "chips"
    )
    chips_dir.mkdir(parents=True, exist_ok=True)
    chips: list[Chip] = []
    with rasterio.open(context_path) as source:
        resolution_x = abs(float(source.transform.a))
        resolution_y = abs(float(source.transform.e))
        tile_width, column_offsets = chip_axis(source.width, resolution_x, size_m, overlap_m)
        tile_height, row_offsets = chip_axis(source.height, resolution_y, size_m, overlap_m)

        for row_index, row_offset in enumerate(row_offsets, start=1):
            for column_index, column_offset in enumerate(column_offsets, start=1):
                chip_id = (
                    f"{model_name}-r{row_index:02d}-c{column_index:02d}"
                    if model_name is not None
                    else f"chip-r{row_index:02d}-c{column_index:02d}"
                )
                output_path = chips_dir / f"{chip_id}.tif"
                window = Window(
                    column_offset,
                    row_offset,
                    tile_width,
                    tile_height,
                )
                transform = source.window_transform(window)
                needs_write = overwrite or not output_path.exists()
                if not needs_write:
                    with rasterio.open(output_path) as existing:
                        needs_write = (
                            existing.width != tile_width
                            or existing.height != tile_height
                            or existing.transform != transform
                            or existing.crs != source.crs
                            or not np.array_equal(existing.read(), source.read(window=window))
                        )
                if needs_write:
                    data = source.read(window=window)
                    profile = source.profile.copy()
                    profile.update(
                        width=tile_width,
                        height=tile_height,
                        transform=transform,
                        compress="deflate",
                        predictor=2,
                    )
                    with rasterio.open(output_path, "w", **profile) as destination:
                        destination.write(data)
                west, south, east, north = array_bounds(
                    tile_height,
                    tile_width,
                    transform,
                )
                chips.append(
                    Chip(
                        chip_id=chip_id,
                        sample_id=sample_id or sample.sample_id,
                        building_id="context-grid",
                        path=output_path,
                        geometry=box(west, south, east, north),
                        transform=transform,
                        width=tile_width,
                        height=tile_height,
                        model_name=model_name,
                    )
                )
    return chips
