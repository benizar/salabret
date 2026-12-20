"""Render bounded, read-only map previews from approved local imagery."""

from __future__ import annotations

from contextlib import closing
from io import BytesIO
import json
import math
from pathlib import Path
import re
import sqlite3
from typing import Any

import numpy as np
from PIL import Image
import rasterio
from rasterio.enums import ColorInterp, Resampling
from rasterio.transform import from_bounds
from rasterio.warp import reproject, transform_bounds
from rasterio.windows import from_bounds as window_from_bounds


def workspace_metadata(workspace: Path, section: str) -> dict[str, Any]:
    """Read a recorded section from an existing review GeoPackage."""
    try:
        with closing(sqlite3.connect(f"{workspace.as_uri()}?mode=ro", uri=True)) as db:
            row = db.execute(
                "SELECT value_json FROM run_metadata WHERE section = ?", (section,),
            ).fetchone()
        imagery = json.loads(row[0]) if row else None
    except (sqlite3.DatabaseError, TypeError, ValueError):
        return {}
    return imagery if isinstance(imagery, dict) else {}


def preview_bounds(crs: str, bbox: str, width: int, height: int) -> tuple[float, ...]:
    """Validate a small viewport before touching a raster or its dependencies."""
    if not re.fullmatch(r"EPSG:\d{1,6}", crs) or not (
        1 <= width <= 1024 and 1 <= height <= 1024
    ):
        raise ValueError("Format de vista prèvia no admés.")
    bounds = tuple(float(part) for part in bbox.split(","))
    if len(bounds) != 4 or not all(math.isfinite(value) for value in bounds):
        raise ValueError("Rectangle de vista prèvia no vàlid.")
    west, south, east, north = bounds
    if west >= east or south >= north:
        raise ValueError("Rectangle de vista prèvia no vàlid.")
    left, bottom, right, top = transform_bounds(crs, "EPSG:3857", *bounds)
    if not all(math.isfinite(value) for value in (left, bottom, right, top)):
        raise ValueError("Rectangle fora del sistema de coordenades.")
    if max(right - left, top - bottom) > 12_000:
        raise ValueError("Apropa el mapa per veure l’ortofoto local, o tria un WMS.")
    return bounds


def render_raster_preview(
    path: Path, crs: str, bounds: tuple[float, ...], width: int, height: int,
) -> bytes | None:
    """Read and reproject a downsampled window, returning a transparent PNG."""
    driver = "VRT" if path.suffix.lower() == ".vrt" else "GTiff"
    with rasterio.Env(GDAL_PAM_ENABLED="NO", GDAL_VRT_ENABLE_PYTHON="NO"):
        with rasterio.open(path, driver=driver) as source:
            if not source.crs or source.count < 3 or not source.transform.is_rectilinear:
                raise ValueError("Cal una ortofoto RGB georeferenciada.")
            west, south, east, north = transform_bounds(crs, source.crs, *bounds)
            clipped = (
                max(west, source.bounds.left), max(south, source.bounds.bottom),
                min(east, source.bounds.right), min(north, source.bounds.top),
            )
            if clipped[0] >= clipped[2] or clipped[1] >= clipped[3]:
                return None
            window = window_from_bounds(*clipped, transform=source.transform)
            read_width = min(math.ceil(window.width), width * 2)
            read_height = min(math.ceil(window.height), height * 2)
            color = source.colorinterp
            rgb_bands = (ColorInterp.red, ColorInterp.green, ColorInterp.blue)
            bands = tuple(color.index(band) + 1 for band in rgb_bands) if all(
                band in color for band in rgb_bands
            ) else (1, 2, 3)
            rgba = np.empty((4, read_height, read_width), dtype=np.uint8)
            source.read(bands, window=window, out=rgba[:3], resampling=Resampling.nearest)
            rgba[3] = source.dataset_mask(
                window=window, out_shape=(read_height, read_width)
            )
            projected = np.zeros((4, height, width), dtype=np.uint8)
            reproject(
                rgba,
                projected,
                src_transform=from_bounds(*clipped, read_width, read_height),
                src_crs=source.crs,
                dst_transform=from_bounds(*bounds, width, height),
                dst_crs=crs,
                resampling=Resampling.nearest,
            )
    if not projected[3].any():
        return None
    output = BytesIO()
    Image.fromarray(np.moveaxis(projected, 0, -1)).save(output, format="PNG")
    return output.getvalue()
