"""Single-source context raster materialization."""

from __future__ import annotations

import fcntl
import hashlib
import json
import math
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator
from uuid import uuid4

import numpy as np
import rasterio
import yaml
from numpy.typing import NDArray

from .base import ImagerySource
from .grid import RasterGrid


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def pixel_digest(grid: RasterGrid, rgb: NDArray, valid: NDArray) -> str:
    """Version 1: exact grid, little-endian band-major RGB and packed validity bits."""
    dtype = rgb.dtype.newbyteorder('<')
    header = json.dumps([1,grid.to_dict(),dtype.str], sort_keys=True, separators=(',', ':')).encode()
    digest = hashlib.sha256(header + b'\0')
    digest.update(np.ascontiguousarray(rgb, dtype=dtype))
    digest.update(np.packbits(valid, axis=None))
    return digest.hexdigest()


def validate_materialized_raster(path: Path, grid: RasterGrid) -> None:
    """Validate that a materialized raster exactly matches its target grid."""
    with rasterio.open(path) as dataset:
        if dataset.width != grid.width or dataset.height != grid.height:
            raise ValueError(f"Unexpected raster dimensions in {path}")
        if dataset.count != 3:
            raise ValueError(f"Expected RGB imagery in {path}")
        if dataset.crs != grid.crs:
            raise ValueError(f"Unexpected or missing CRS in {path}: {dataset.crs}")
        if dataset.transform != grid.transform:
            raise ValueError(f"Unexpected raster transform in {path}")
        if dataset.dataset_mask().shape != (grid.height, grid.width):
            raise ValueError(f"Unexpected raster mask in {path}")


@contextmanager
def _exclusive_lock(path: Path) -> Iterator[None]:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as stream:
        fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def materialize_context(
    source: ImagerySource,
    grid: RasterGrid,
    output_path: Path,
    metadata_path: Path,
    *,
    overwrite: bool = False,
    metadata: dict[str, Any] | None = None,
    minimum_coverage: float = 0.0,
    refresh_source: bool = True,
) -> tuple[Path, dict[str, Any]]:
    """Materialize one explicitly selected source and its YAML sidecar."""
    lock_path = output_path.with_suffix(output_path.suffix + ".lock")
    with _exclusive_lock(lock_path):
        return _materialize_context_unlocked(
            source,
            grid,
            output_path,
            metadata_path,
            overwrite=overwrite,
            metadata=metadata,
            minimum_coverage=minimum_coverage,
            refresh_source=refresh_source,
        )


def _materialize_context_unlocked(
    source: ImagerySource,
    grid: RasterGrid,
    output_path: Path,
    metadata_path: Path,
    *,
    overwrite: bool,
    metadata: dict[str, Any] | None,
    minimum_coverage: float,
    refresh_source: bool,
) -> tuple[Path, dict[str, Any]]:
    """Materialize one context while the caller owns its publication lock."""
    if isinstance(minimum_coverage, bool):
        raise ValueError("minimum_coverage must be between 0 and 1")
    try:
        required_coverage = float(minimum_coverage)
    except (TypeError, ValueError) as error:
        raise ValueError("minimum_coverage must be between 0 and 1") from error
    if not math.isfinite(required_coverage) or not 0 <= required_coverage <= 1:
        raise ValueError("minimum_coverage must be between 0 and 1")
    if refresh_source:
        source.refresh()
    source_state = source.state(grid)
    cache_metadata = {
        key: value
        for key, value in (metadata or {}).items()
        if key in {"provider", "product", "year"}
    }
    cache_key = {
        "materialization_schema": 2,
        "grid": grid.to_dict(),
        "source_state": source_state,
        "metadata": cache_metadata,
        "minimum_coverage": required_coverage,
    }
    if output_path.exists() and metadata_path.exists() and not overwrite:
        with metadata_path.open(encoding="utf-8") as stream:
            stored = yaml.safe_load(stream) or {}
        if stored.get("cache_key") == cache_key:
            validate_materialized_raster(output_path, grid)
            stored_sha256 = stored.get("sha256")
            if (
                isinstance(stored_sha256, str)
                and _sha256_file(output_path) == stored_sha256
            ):
                updated_metadata = {
                    **stored,
                    **(metadata or {}),
                    "cache_key": cache_key,
                }
                if updated_metadata != stored:
                    temporary_metadata_path = metadata_path.with_name(
                        f"{metadata_path.name}.{uuid4().hex}.part"
                    )
                    with temporary_metadata_path.open(
                        "w", encoding="utf-8"
                    ) as stream:
                        yaml.safe_dump(updated_metadata, stream, sort_keys=False)
                    temporary_metadata_path.replace(metadata_path)
                stored = updated_metadata
                return output_path, stored

    result = source.read(grid)
    result.validate(grid)
    output_data: NDArray[np.generic] = result.data
    output_valid = result.valid_mask
    contributors: list[dict[str, Any]] = []
    for source_index, contributor in enumerate(result.contributors):
        contributed = output_valid & (result.contributor_index == source_index)
        pixel_count = int(np.count_nonzero(contributed))
        if pixel_count == 0:
            continue
        contributors.append(
            {
                **contributor,
                "pixel_count": pixel_count,
                "coverage_fraction": round(pixel_count / grid.pixel_count, 8),
            }
        )

    if not np.any(output_valid):
        raise RuntimeError("Selected imagery source does not cover the target grid")
    coverage_pixels = int(np.count_nonzero(output_valid))
    coverage_fraction = coverage_pixels / grid.pixel_count
    if coverage_fraction < required_coverage:
        raise RuntimeError(
            "Insufficient imagery coverage: "
            f"{coverage_fraction:.6f} is below the configured minimum "
            f"of {required_coverage:.6f}"
        )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = output_path.with_name(
        f"{output_path.name}.{uuid4().hex}.part"
    )
    profile: dict[str, Any] = {
        "driver": "GTiff",
        "width": grid.width,
        "height": grid.height,
        "count": 3,
        "dtype": output_data.dtype,
        "crs": grid.crs,
        "transform": grid.transform,
        "compress": "deflate",
        "tiled": True,
    }
    if np.issubdtype(output_data.dtype, np.integer):
        profile["predictor"] = 2
    try:
        with rasterio.Env(GDAL_TIFF_INTERNAL_MASK=True):
            with rasterio.open(temporary_path, "w", **profile) as destination:
                destination.write(output_data)
                destination.write_mask(output_valid.astype(np.uint8) * 255)
        Path(f"{output_path}.msk").unlink(missing_ok=True)
        temporary_path.replace(output_path)
    finally:
        temporary_path.unlink(missing_ok=True)

    result_metadata: dict[str, Any] = {
        **(metadata or {}),
        "crs": grid.crs.to_string(),
        "resolution_m": abs(float(grid.transform.a)),
        "bounds": list(grid.bounds),
        "width": grid.width,
        "height": grid.height,
        "grid": grid.to_dict(),
        "source": source.describe(),
        "contributors": contributors,
        "coverage": {
            "valid_pixels": coverage_pixels,
            "total_pixels": grid.pixel_count,
            "fraction": round(coverage_fraction, 8),
            "minimum_fraction": required_coverage,
        },
        "cache_key": cache_key,
        "sha256": _sha256_file(output_path),
        "pixels_sha256_v1": pixel_digest(grid, output_data, output_valid),
    }
    if result.metadata.get("request_url") is not None:
        result_metadata["request_url"] = str(result.metadata["request_url"])
    temporary_metadata_path = metadata_path.with_name(
        f"{metadata_path.name}.{uuid4().hex}.part"
    )
    try:
        with temporary_metadata_path.open("w", encoding="utf-8") as stream:
            yaml.safe_dump(result_metadata, stream, sort_keys=False)
        temporary_metadata_path.replace(metadata_path)
    finally:
        temporary_metadata_path.unlink(missing_ok=True)
    return output_path, result_metadata
