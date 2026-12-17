"""Raw detections, image preparation, appearance measurements and native mask projection."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any
import math

from PIL import Image
from affine import Affine
from rasterio.features import shapes as raster_shapes
from shapely.geometry import shape
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union
import numpy as np
import rasterio

from ..types import Chip


@dataclass(frozen=True)
class RawDetection:
    """Detector output before geospatial conversion."""

    bbox: tuple[float, float, float, float]
    score: float
    label: str
    mask: np.ndarray | None = None


def _raster_image(path: Path) -> Image.Image:
    with rasterio.open(path) as dataset:
        data = dataset.read([1, 2, 3]).transpose(1, 2, 0)
    if data.dtype != np.uint8:
        finite = data[np.isfinite(data)]
        maximum = float(finite.max()) if finite.size else 0.0
        if maximum > 0:
            data = np.clip(data / maximum * 255, 0, 255).astype(np.uint8)
        else:
            data = np.zeros(data.shape, dtype=np.uint8)
    return Image.fromarray(data, mode="RGB")


def _chip_image(chip: Chip) -> Image.Image:
    return _raster_image(chip.path)


def _clip_box(
    values: list[float] | tuple[float, ...], width: int, height: int
) -> tuple[float, float, float, float] | None:
    x1, y1, x2, y2 = (float(value) for value in values)
    x1 = min(max(x1, 0.0), float(width))
    x2 = min(max(x2, 0.0), float(width))
    y1 = min(max(y1, 0.0), float(height))
    y2 = min(max(y2, 0.0), float(height))
    if x2 <= x1 or y2 <= y1:
        return None
    return x1, y1, x2, y2


def _native_mask_geometry(
    mask: np.ndarray,
    *,
    transform: Affine,
    width: int,
    height: int,
) -> tuple[BaseGeometry | None, np.ndarray]:
    """Convert one detector mask to source pixels and projected geometry."""
    normalized = np.asarray(mask, dtype=bool)
    if normalized.shape != (height, width):
        resized = Image.fromarray(normalized.astype(np.uint8) * 255).resize(
            (width, height), Image.Resampling.NEAREST
        )
        normalized = np.asarray(resized) > 0
    polygons = [
        shape(geometry)
        for geometry, value in raster_shapes(
            normalized.astype(np.uint8),
            mask=normalized,
            transform=transform,
        )
        if value == 1
    ]
    if not polygons:
        return None, normalized
    geometry = unary_union(polygons)
    if not geometry.is_valid:
        geometry = geometry.buffer(0)
    return (geometry if not geometry.is_empty else None), normalized


def appearance_metrics(
    image: Image.Image,
    bbox: tuple[float, float, float, float],
    config: dict[str, Any],
) -> dict[str, object]:
    """Summarize color, brightness, local contrast, and edges inside a box."""
    rgb = np.asarray(image.convert("RGB"), dtype=np.float32) / 255.0
    height, width = rgb.shape[:2]
    x1 = max(0, min(width, math.floor(bbox[0])))
    y1 = max(0, min(height, math.floor(bbox[1])))
    x2 = max(0, min(width, math.ceil(bbox[2])))
    y2 = max(0, min(height, math.ceil(bbox[3])))
    if x2 <= x1 or y2 <= y1:
        return {"pixel_count": 0, "light_surface_flag": False}

    maximum = rgb.max(axis=2)
    minimum = rgb.min(axis=2)
    saturation = np.divide(
        maximum - minimum,
        maximum,
        out=np.zeros_like(maximum),
        where=maximum > 0,
    )
    luminance = (
        0.2126 * rgb[:, :, 0]
        + 0.7152 * rgb[:, :, 1]
        + 0.0722 * rgb[:, :, 2]
    ) * 100.0
    inside_luminance = luminance[y1:y2, x1:x2]
    inside_saturation = saturation[y1:y2, x1:x2]

    light_threshold = float(config.get("light_luminance_threshold", 80))
    dark_threshold = float(config.get("dark_luminance_threshold", 35))
    light_fraction = float(np.mean(inside_luminance >= light_threshold))
    dark_fraction = float(np.mean(inside_luminance <= dark_threshold))
    median_luminance = float(np.median(inside_luminance))
    median_saturation = float(np.median(inside_saturation))

    if min(inside_luminance.shape) >= 2:
        gradient_y, gradient_x = np.gradient(inside_luminance)
        edge_density = float(
            np.mean(
                np.hypot(gradient_x, gradient_y)
                >= float(config.get("edge_gradient_threshold", 12))
            )
        )
    else:
        edge_density = 0.0

    margin = max(
        2,
        round(
            max(x2 - x1, y2 - y1)
            * float(config.get("ring_fraction", 0.20))
        ),
    )
    ring_x1 = max(0, x1 - margin)
    ring_y1 = max(0, y1 - margin)
    ring_x2 = min(width, x2 + margin)
    ring_y2 = min(height, y2 + margin)
    ring_values = luminance[ring_y1:ring_y2, ring_x1:ring_x2]
    ring_mask = np.ones(ring_values.shape, dtype=bool)
    ring_mask[
        y1 - ring_y1 : y2 - ring_y1,
        x1 - ring_x1 : x2 - ring_x1,
    ] = False
    surrounding = ring_values[ring_mask]
    local_contrast = (
        float(np.median(surrounding) - median_luminance)
        if surrounding.size
        else 0.0
    )

    luminance_histogram = np.histogram(
        inside_luminance,
        bins=int(config.get("luminance_bins", 10)),
        range=(0, 100),
    )[0]
    saturation_histogram = np.histogram(
        inside_saturation,
        bins=int(config.get("saturation_bins", 10)),
        range=(0, 1),
    )[0]
    pixel_count = int(inside_luminance.size)
    light_surface_flag = (
        light_fraction >= float(config.get("light_fraction_warning", 0.60))
        and median_saturation
        <= float(config.get("low_saturation_warning", 0.25))
        and local_contrast <= 0
    )
    return {
        "pixel_count": pixel_count,
        "median_luminance": round(median_luminance, 3),
        "light_pixel_fraction": round(light_fraction, 4),
        "dark_pixel_fraction": round(dark_fraction, 4),
        "median_saturation": round(median_saturation, 4),
        "local_luminance_contrast": round(local_contrast, 3),
        "edge_density": round(edge_density, 4),
        "light_surface_flag": light_surface_flag,
        "luminance_histogram": [
            round(float(value) / pixel_count, 4) for value in luminance_histogram
        ],
        "saturation_histogram": [
            round(float(value) / pixel_count, 4) for value in saturation_histogram
        ],
    }
