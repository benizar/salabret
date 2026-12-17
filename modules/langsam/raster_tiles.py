"""Clip orthophotos, build overlapping patches and filter projected polygons."""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Optional
import geopandas as gpd
import numpy as np
import rasterio
from affine import Affine
from PIL import Image
from rasterio.features import shapes as rio_shapes
from rasterio.mask import mask as rio_mask
from shapely.geometry import MultiPolygon, box, shape
from shapely.ops import unary_union

from .settings import NMS_IOU_THRESHOLD, SUBTILE_OVERLAP_PX, SUBTILE_SIZE_PX


def clip_ortho_to_geom(
    ortho_path: Path, geom, geom_crs_epsg: int, min_data_fraction: float = 0.05
) -> Optional[Path]:
    """
    Clip ortho_path to geom (in geom_crs_epsg). Returns path to temp GeoTIFF,
    or None if the geometry does not intersect the raster extent, OR if the
    clipped area is almost entirely nodata.
    """
    tmp = tempfile.NamedTemporaryFile(suffix=".tif", delete=False)
    tmp_path = Path(tmp.name)
    tmp.close()

    with rasterio.open(ortho_path) as src:
        gdf = gpd.GeoDataFrame(geometry=[geom], crs=f"EPSG:{geom_crs_epsg}")
        gdf = gdf.to_crs(src.crs)

        raster_box = box(*src.bounds)
        if not gdf.iloc[0].geometry.intersects(raster_box):
            tmp_path.unlink(missing_ok=True)
            return None

        out_image, out_transform = rio_mask(src, gdf.geometry.values, crop=True)
        meta = src.meta.copy()
        meta.update(
            driver="GTiff",
            height=out_image.shape[1],
            width=out_image.shape[2],
            transform=out_transform,
        )

        if out_image.shape[0] >= 4:
            alpha = out_image[3]
            data_fraction = np.count_nonzero(alpha) / alpha.size
            if data_fraction < min_data_fraction:
                tmp_path.unlink(missing_ok=True)
                return None

    with rasterio.open(tmp_path, "w", **meta) as dst:
        dst.write(out_image)

    return tmp_path


def tif_to_pil(tif_path: Path) -> tuple[Image.Image, Affine, str]:
    """
    Read a GeoTIFF and return (PIL RGB image, affine transform, CRS WKT).
    Handles 1-band (grayscale -> RGB) and n-band rasters.
    """
    with rasterio.open(tif_path) as src:
        n = src.count
        if n >= 3:
            data = src.read([1, 2, 3])
        else:
            band = src.read(1)
            data = np.stack([band, band, band])
        transform = src.transform
        crs_wkt = src.crs.to_wkt() if src.crs else ""

    rgb = np.moveaxis(data, 0, -1)
    if rgb.dtype != np.uint8:
        dmax = rgb.max()
        rgb = ((rgb / dmax) * 255).astype(np.uint8) if dmax > 0 else rgb.astype(np.uint8)

    return Image.fromarray(rgb), transform, crs_wkt


# ---------------------------------------------------------------------------
# Sub-tiling: split image into 800x800 patches for GroundingDINO
# ---------------------------------------------------------------------------

def create_patches(
    image: Image.Image,
    patch_size: int = SUBTILE_SIZE_PX,
    overlap: int = SUBTILE_OVERLAP_PX,
) -> list[dict]:
    """
    Split a PIL image into overlapping patches.

    Returns list of dicts:
        {"patch": PIL.Image, "offset_x": int, "offset_y": int,
         "width": int, "height": int}
    """
    w, h = image.size
    stride = patch_size - overlap

    patches = []
    for y in range(0, h, stride):
        for x in range(0, w, stride):
            x2 = min(x + patch_size, w)
            y2 = min(y + patch_size, h)
            x1 = max(0, x2 - patch_size)
            y1 = max(0, y2 - patch_size)

            patch = image.crop((x1, y1, x2, y2))
            patches.append({
                "patch": patch,
                "offset_x": x1,
                "offset_y": y1,
                "width": x2 - x1,
                "height": y2 - y1,
            })

    return patches


def merge_patch_results(
    patch_results: list[dict],
    patch_size: int = SUBTILE_SIZE_PX,
) -> list[dict]:
    """
    Merge detection results from overlapping patches into full-image
    coordinates, applying NMS to deduplicate.

    Each item in patch_results is a dict:
        {"polygon": shapely Polygon, "score": float,
         "offset_x": int, "offset_y": int, "prompt": str}
    """
    if not patch_results:
        return []

    # Convert patch-local polygons to full-image coordinates
    for r in patch_results:
        r["polygon"] = r["polygon"].translate(r["offset_x"], r["offset_y"])

    # Sort by score descending for NMS
    patch_results.sort(key=lambda r: r["score"], reverse=True)

    kept = []
    suppressed = set()

    for i, ri in enumerate(patch_results):
        if i in suppressed:
            continue

        # Check overlap with already-kept detections
        is_duplicate = False
        for j, rj in enumerate(kept):
            if ri["polygon"].intersects(rj["polygon"]):
                inter_area = ri["polygon"].intersection(rj["polygon"]).area
                union_area = ri["polygon"].union(rj["polygon"]).area
                if union_area > 0 and (inter_area / union_area) > NMS_IOU_THRESHOLD:
                    is_duplicate = True
                    break

        if not is_duplicate:
            kept.append(ri)

    return kept


# ---------------------------------------------------------------------------
# Pixel masks -> polygons
# ---------------------------------------------------------------------------

def pixel_masks_to_polygons(masks: np.ndarray, transform: Affine) -> list:
    """
    Union N binary masks (N x H x W) and vectorise pixel blobs to
    georeferenced Shapely polygons using the raster affine transform.
    """
    combined = np.zeros(masks.shape[-2:], dtype=np.uint8)
    for m in masks:
        combined = np.logical_or(combined, m.astype(bool)).astype(np.uint8)

    return [
        shape(geom)
        for geom, val in rio_shapes(combined, transform=transform)
        if val == 1
    ]


# ---------------------------------------------------------------------------
# Geometric filters
# ---------------------------------------------------------------------------

def filter_polygons(polygons: list, min_area: float, max_area: float) -> list:
    """Remove polygons outside the area bounds."""
    return [p for p in polygons if min_area <= p.area <= max_area]


def filter_aspect_ratio(polygons: list, max_ratio: float) -> list:
    """Remove polygons with extreme aspect ratios (e.g. very long thin shapes)."""
    filtered = []
    for p in polygons:
        if not p.is_valid:
            p = p.buffer(0)
        if p.is_empty:
            continue
        bounds = p.bounds  # (minx, miny, maxx, maxy)
        w = bounds[2] - bounds[0]
        h = bounds[3] - bounds[1]
        if w == 0 or h == 0:
            continue
        ratio = max(w, h) / min(w, h)
        if ratio <= max_ratio:
            filtered.append(p)
    return filtered


def filter_tile_occupancy(polygons: list, tile_area_px: int, resolution_m_per_px: float,
                           max_occupancy: float) -> list:
    """Remove polygons that occupy more than max_occupancy fraction of the tile."""
    tile_area_m2 = tile_area_px * (resolution_m_per_px ** 2)
    max_area_m2 = tile_area_m2 * max_occupancy
    return [p for p in polygons if p.area <= max_area_m2]


def nms_polygons(polygons: list, scores: list, iou_threshold: float = NMS_IOU_THRESHOLD) -> tuple[list, list]:
    """Non-maximum suppression on polygons. Returns (kept_polygons, kept_scores)."""
    if not polygons:
        return [], []

    indexed = sorted(range(len(polygons)), key=lambda i: scores[i], reverse=True)
    keep_idx = []
    suppressed = set()

    for i in indexed:
        if i in suppressed:
            continue
        keep_idx.append(i)
        for j in indexed:
            if j <= i or j in suppressed:
                continue
            inter = polygons[i].intersection(polygons[j])
            union = polygons[i].union(polygons[j])
            if union.area > 0 and (inter.area / union.area) > iou_threshold:
                suppressed.add(j)

    return [polygons[i] for i in keep_idx], [scores[i] for i in keep_idx]


def merge_nearby_polygons(polygons: list, distance: float) -> list:
    """Buffer and dissolve polygons that are within `distance` meters."""
    if not polygons or distance <= 0:
        return polygons
    buffered = [p.buffer(distance) for p in polygons]
    merged = unary_union(buffered)
    dissolved = [shape(g) for g in merged.geoms] if isinstance(merged, MultiPolygon) else [merged]
    return dissolved


# ---------------------------------------------------------------------------
# Donut geometry
# ---------------------------------------------------------------------------

def build_donut(tile_geom, overlap_fraction: float = 0.25):
    """Return the overlap ring (donut) around a tile."""
    buffer_m = 1000 * overlap_fraction
    outer = tile_geom.buffer(buffer_m, join_style=2)
    return outer.difference(tile_geom)
