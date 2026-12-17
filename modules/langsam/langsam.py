#!/usr/bin/env python3
"""
langsam.py — Automated PV segmentation using Language Segment-Anything

Workflow
--------
  1. Read a large ortho mosaic (GeoTIFF / GPKG) from sandbox/data/ortho/.
  2. Load a grid of UTM 1km quadricules (GeoJSON / GPKG) from res/data/shp/.
  3. For each quadricule that spatially intersects the ortho:
       a. Clip the ortho to the quadricule bbox  -> core tile
       b. Tile the clip into 800x800 sub-tiles with 128px overlap
       c. Run LangSAM with each PV text prompt per sub-tile
       d. Merge overlapping detections across sub-tiles (NMS + dedup)
       e. Apply geometric filters (area, aspect ratio, occupancy)
       f. Convert pixel masks -> georeferenced polygons (EPSG:25831)
       g. Write  dist/masks/langsam/<TILE_ID>_core.geojson
                 dist/masks/langsam/<TILE_ID>_donut.geojson  (if --process-donut)
  4. Print a summary table (tile, detections, skipped).

RESUME SUPPORT
--------------
Before processing a tile, the script checks whether the expected output
file(s) already exist in dist/masks/langsam/. If so, the tile is skipped
(status "ALREADY DONE") unless --overwrite is passed.

Usage
-----
  python -m modules.langsam.langsam --ortho sandbox/data/ortho/ortofoto.tif --grid res/data/tiles/test_grid.geojson
  python -m modules.langsam.langsam --ortho ... --tile-id 31TCF4157 --overwrite

Dependencies
------------
  torch torchvision (install separately with CUDA support)
  lang-sam (pip install git+https://github.com/luca-medeiros/lang-segment-anything.git)
  rasterio, geopandas, shapely, numpy, Pillow, click, pyyaml, tqdm, affine
"""

from __future__ import annotations

import json
import logging
import sys
import time
from pathlib import Path
from typing import Optional

import click
import geopandas as gpd
import numpy as np
import rasterio
import yaml
from affine import Affine
from PIL import Image
from shapely.geometry import MultiPolygon, box, mapping, shape
from shapely.ops import unary_union
from tqdm import tqdm

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger(__name__)

if not __package__:  # Direct script or legacy import with this directory on sys.path.
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    __package__ = "modules.langsam"

from .settings import (
    DEFAULT_GRID,
    DEFAULT_ORTHO,
    MAX_ASPECT_RATIO,
    MAX_POLYGON_AREA_M2,
    MAX_TILE_OCCUPANCY,
    MERGE_DISTANCE_M,
    MIN_POLYGON_AREA_M2,
    NMS_IOU_THRESHOLD,
    PV_PROMPTS,
    RAW_DIR,
    SUBTILE_OVERLAP_PX,
    SUBTILE_SIZE_PX,
    config,
    module_config,
)
from .raster_tiles import (
    build_donut,
    clip_ortho_to_geom,
    create_patches,
    filter_aspect_ratio,
    filter_polygons,
    filter_tile_occupancy,
    merge_nearby_polygons,
    merge_patch_results,
    nms_polygons,
    pixel_masks_to_polygons,
    tif_to_pil,
)
from .inference import (
    clear_gpu_cache,
    get_model,
    run_langsam,
    run_langsam_on_image,
)

RAW_DIR.mkdir(parents=True, exist_ok=True)
# ---------------------------------------------------------------------------
# Model version tracking
# ---------------------------------------------------------------------------

def get_model_versions() -> dict:
    """Collect version info for GroundingDINO, SAM2, and lang-sam."""
    versions = {}

    # lang-sam
    try:
        import lang_sam
        versions["lang_sam"] = getattr(lang_sam, "__version__", "unknown")
    except Exception:
        versions["lang_sam"] = "unknown"

    # SAM2
    try:
        import sam2
        versions["sam2"] = getattr(sam2, "__version__", "unknown")
    except Exception:
        versions["sam2"] = "unknown"

    # GroundingDINO
    try:
        import groundingdino
        versions["grounding_dino"] = getattr(groundingdino, "__version__", "unknown")
    except Exception:
        try:
            from groundingdino import __version__ as gd_version
            versions["grounding_dino"] = gd_version
        except Exception:
            versions["grounding_dino"] = "unknown"

    # Torch
    try:
        import torch
        versions["torch"] = torch.__version__
        versions["cuda_available"] = torch.cuda.is_available()
        if torch.cuda.is_available():
            versions["cuda_device"] = torch.cuda.get_device_name(0)
    except Exception:
        versions["torch"] = "unknown"

    # Transformers
    try:
        import transformers
        versions["transformers"] = transformers.__version__
    except Exception:
        versions["transformers"] = "unknown"

    # PIL / Pillow
    try:
        import PIL
        versions["pillow"] = PIL.__version__
    except Exception:
        versions["pillow"] = "unknown"

    return versions


# ---------------------------------------------------------------------------
# Raster helpers
# ---------------------------------------------------------------------------

def to_geojson(results: list, tile_id: str, region: str, metadata: dict = None) -> dict:
    """Build a GeoJSON FeatureCollection with detection metadata."""
    fc = {
        "type": "FeatureCollection",
        "crs": {"type": "name", "properties": {"name": "urn:ogc:def:crs:EPSG::25831"}},
        "features": [],
    }

    if metadata:
        fc["metadata"] = metadata

    if not results:
        return fc

    for i, r in enumerate(results):
        g = r["polygon"] if isinstance(r, dict) else r
        if g.is_empty:
            continue
        props = {
            "tile_id": tile_id,
            "region": region,
            "detection_id": i,
            "crs": "EPSG:25831",
            "area_m2": round(g.area, 2),
        }
        if isinstance(r, dict):
            props["score"] = round(r.get("score", 0.0), 3)
            props["prompt"] = r.get("prompt", "")

        fc["features"].append({
            "type": "Feature",
            "geometry": mapping(g),
            "properties": props,
        })

    return fc


def save_geojson(data: dict, path: Path) -> None:
    with open(path, "w") as f:
        json.dump(data, f, indent=2)


def expected_outputs(tile_id: str, process_donut: bool) -> list[Path]:
    paths = [RAW_DIR / f"{tile_id}_core.geojson"]
    if process_donut:
        paths.append(RAW_DIR / f"{tile_id}_donut.geojson")
    return paths


def tile_already_done(tile_id: str, process_donut: bool) -> bool:
    return all(p.exists() for p in expected_outputs(tile_id, process_donut))


# ---------------------------------------------------------------------------
# Per-tile processor
# ---------------------------------------------------------------------------

def process_tile(
    tile_id: str,
    tile_geom,
    crs_epsg: int,
    ortho_path: Path,
    process_donut: bool,
    overlap_fraction: float,
    box_threshold: float,
    text_threshold: float,
    overwrite: bool,
    pipeline_config: dict,
) -> dict:
    """Run the full pipeline for one tile. Returns a summary dict."""
    summary = {"tile_id": tile_id, "core": 0, "donut": 0, "skipped": False, "already_done": False}

    if not overwrite and tile_already_done(tile_id, process_donut):
        summary["already_done"] = True
        return summary

    t0 = time.time()
    log.info(f"Processing tile {tile_id}...")

    model_versions = get_model_versions()

    # --- Core tile ---
    tmp = clip_ortho_to_geom(ortho_path, tile_geom, crs_epsg)
    if tmp is None:
        summary["skipped"] = True
        log.warning(f"Tile {tile_id}: no intersection with ortho, skipped.")
        return summary

    try:
        pil_img, transform, crs_wkt = tif_to_pil(tmp)
        img_w, img_h = pil_img.size

        log.info(f"Tile {tile_id}: image {img_w}x{img_h} px")

        results = run_langsam(
            pil_img, transform,
            box_threshold=box_threshold,
            text_threshold=text_threshold,
            use_tiling=True,
        )

        # Extract polygons and scores
        polygons = [r["polygon"] for r in results]
        scores = [r["score"] for r in results]

        # --- Geometric filters ---
        tile_area_px = img_w * img_h
        resolution_m_per_px = 0.25  # ICGC 25cm ortho

        polygons = filter_polygons(polygons, MIN_POLYGON_AREA_M2, MAX_POLYGON_AREA_M2)
        log.info(f"  After area filter: {len(polygons)}")

        polygons = filter_aspect_ratio(polygons, MAX_ASPECT_RATIO)
        log.info(f"  After aspect ratio filter: {len(polygons)}")

        polygons = filter_tile_occupancy(polygons, tile_area_px, resolution_m_per_px, MAX_TILE_OCCUPANCY)
        log.info(f"  After occupancy filter: {len(polygons)}")

        # NMS again after geometric filters
        if polygons:
            polygons, scores = nms_polygons(polygons, scores, NMS_IOU_THRESHOLD)
            log.info(f"  After final NMS: {len(polygons)}")

        # Merge nearby
        polygons = merge_nearby_polygons(polygons, MERGE_DISTANCE_M)

        # Rebuild results with scores
        results_filtered = [{"polygon": p, "score": 1.0, "prompt": "merged"} for p in polygons]

        summary["core"] = len(results_filtered)

        # Metadata for output
        metadata = {
            "tile_id": tile_id,
            "model_versions": model_versions,
            "parameters": {
                "box_threshold": box_threshold,
                "text_threshold": text_threshold,
                "subtile_size_px": SUBTILE_SIZE_PX,
                "subtile_overlap_px": SUBTILE_OVERLAP_PX,
                "nms_iou_threshold": NMS_IOU_THRESHOLD,
                "min_polygon_area_m2": MIN_POLYGON_AREA_M2,
                "max_polygon_area_m2": MAX_POLYGON_AREA_M2,
                "max_tile_occupancy": MAX_TILE_OCCUPANCY,
                "max_aspect_ratio": MAX_ASPECT_RATIO,
                "merge_distance_m": MERGE_DISTANCE_M,
                "prompts": PV_PROMPTS,
            },
            "tile_info": {
                "image_size_px": [img_w, img_h],
                "resolution_cm": 25,
                "crs": crs_wkt,
            },
            "detection_stats": {
                "total_raw": len(results),
                "after_area_filter": len(filter_polygons([r["polygon"] for r in results], MIN_POLYGON_AREA_M2, MAX_POLYGON_AREA_M2)),
                "final": len(results_filtered),
            },
        }

        save_geojson(
            to_geojson(results_filtered, tile_id, "core", metadata),
            RAW_DIR / f"{tile_id}_core.geojson",
        )
    finally:
        tmp.unlink(missing_ok=True)
        clear_gpu_cache()

    # --- Donut (25% overlap ring) ---
    if process_donut:
        donut_geom = build_donut(tile_geom, overlap_fraction)
        tmp_d = clip_ortho_to_geom(ortho_path, donut_geom, crs_epsg)
        if tmp_d is not None:
            try:
                pil_d, transform_d, _ = tif_to_pil(tmp_d)
                results_d = run_langsam(
                    pil_d, transform_d,
                    box_threshold=box_threshold,
                    text_threshold=text_threshold,
                    use_tiling=True,
                )

                polygons_d = [r["polygon"] for r in results_d]
                scores_d = [r["score"] for r in results_d]

                polygons_d = filter_polygons(polygons_d, MIN_POLYGON_AREA_M2, MAX_POLYGON_AREA_M2)
                polygons_d = filter_aspect_ratio(polygons_d, MAX_ASPECT_RATIO)

                img_d_w, img_d_h = pil_d.size
                polygons_d = filter_tile_occupancy(
                    polygons_d, img_d_w * img_d_h, 0.25, MAX_TILE_OCCUPANCY
                )

                if polygons_d:
                    polygons_d, scores_d = nms_polygons(polygons_d, scores_d, NMS_IOU_THRESHOLD)

                polygons_d = merge_nearby_polygons(polygons_d, MERGE_DISTANCE_M)

                results_d_filtered = [{"polygon": p, "score": 1.0, "prompt": "merged"} for p in polygons_d]

                summary["donut"] = len(results_d_filtered)
                save_geojson(
                    to_geojson(results_d_filtered, tile_id, "donut"),
                    RAW_DIR / f"{tile_id}_donut.geojson",
                )
            finally:
                tmp_d.unlink(missing_ok=True)

    elapsed = time.time() - t0
    log.info(f"Tile {tile_id} done: core={summary['core']} polys, donut={summary['donut']} polys, {elapsed:.1f}s")
    return summary


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

@click.command()
@click.option(
    "--ortho", "ortho_path", default=str(DEFAULT_ORTHO), show_default=True,
    type=click.Path(exists=True),
    help="Path to ortho mosaic GeoTIFF.",
)
@click.option(
    "--grid", "grid_path", default=str(DEFAULT_GRID), show_default=True,
    type=click.Path(exists=True),
    help="GeoJSON or GPKG/SHP with UTM 1km quadricule polygons.",
)
@click.option(
    "--tile-id", default=None,
    help="Process only this tile ID.",
)
@click.option(
    "--process-donut", is_flag=True, default=False,
    help="Also run LangSAM on the 25% overlap donut ring.",
)
@click.option(
    "--overlap-fraction", default=None, type=float,
    help="Overlap fraction for donut.",
)
@click.option(
    "--box-threshold", default=0.40, type=float, show_default=True,
    help="GroundingDINO box confidence threshold.",
)
@click.option(
    "--text-threshold", default=0.30, type=float, show_default=True,
    help="GroundingDINO text confidence threshold.",
)
@click.option(
    "--subtile-size", default=SUBTILE_SIZE_PX, type=int, show_default=True,
    help="Sub-tile size in pixels for GroundingDINO input.",
)
@click.option(
    "--subtile-overlap", default=SUBTILE_OVERLAP_PX, type=int, show_default=True,
    help="Sub-tile overlap in pixels.",
)
@click.option(
    "--no-tiling", is_flag=True, default=False,
    help="Disable sub-tiling (run on full image).",
)
@click.option(
    "--overwrite", is_flag=True, default=False,
    help="Reprocess tiles even if output exists.",
)
def main(ortho_path, grid_path, tile_id, process_donut, overlap_fraction,
         box_threshold, text_threshold, subtile_size, subtile_overlap,
         no_tiling, overwrite):
    """
    Automated PV detection on ortho tiles using LangSAM with sub-tiling.

    Clips the ortho to each UTM 1km tile, splits into 800x800 sub-tiles
    for optimal GroundingDINO detection, applies geometric filters and NMS,
    and saves georeferenced GeoJSON masks.
    """
    ortho = Path(ortho_path)
    grid = Path(grid_path)
    overlap = overlap_fraction or config.get("overlap_fraction", 0.25)

    pipeline_config = {
        "subtile_size_px": subtile_size,
        "subtile_overlap_px": subtile_overlap,
        "use_tiling": not no_tiling,
    }

    gdf = gpd.read_file(grid)
    crs_epsg = gdf.crs.to_epsg()
    tile_id_col = "COORD_1K"

    if tile_id_col not in gdf.columns:
        click.echo(f"ERROR: column '{tile_id_col}' not found in grid. "
                   f"Available columns: {gdf.columns.tolist()}")
        sys.exit(1)

    if tile_id:
        gdf = gdf[gdf[tile_id_col] == tile_id]
        if gdf.empty:
            click.echo(f"ERROR: tile '{tile_id}' not found in grid.")
            sys.exit(1)

    model_versions = get_model_versions()

    click.echo(f"\nOrtho       : {ortho}")
    click.echo(f"Grid        : {grid}  ({len(gdf)} tile(s))")
    click.echo(f"Output dir  : {RAW_DIR}")
    click.echo(f"Prompts     : {len(PV_PROMPTS)} — {PV_PROMPTS}")
    click.echo(f"Donut       : {'yes' if process_donut else 'no'}")
    click.echo(f"Overlap     : {overlap*100:.0f}%")
    click.echo(f"Box thresh  : {box_threshold}")
    click.echo(f"Text thresh : {text_threshold}")
    click.echo(f"Subtile     : {subtile_size}px, overlap {subtile_overlap}px")
    click.echo(f"Tiling      : {'disabled' if no_tiling else 'enabled'}")
    click.echo(f"NMS IoU     : {NMS_IOU_THRESHOLD}")
    click.echo(f"Max occ.    : {MAX_TILE_OCCUPANCY*100:.0f}%")
    click.echo(f"Max aspect  : {MAX_ASPECT_RATIO}")
    click.echo(f"Overwrite   : {'yes' if overwrite else 'no (resume mode)'}")
    click.echo(f"Models      : {json.dumps(model_versions, indent=2)}\n")

    summaries = []
    all_features = []
    for _, row in tqdm(gdf.iterrows(), total=len(gdf), desc="Tiles"):
        t_id = row[tile_id_col]
        t_geom = row.geometry

        if not overwrite and tile_already_done(t_id, process_donut):
            summaries.append({"tile_id": t_id, "core": 0, "donut": 0,
                               "skipped": False, "already_done": True})
            continue

        click.echo(f"\n--- {t_id} ---")
        s = process_tile(
            t_id, t_geom, crs_epsg, ortho, process_donut, overlap,
            box_threshold, text_threshold, overwrite, pipeline_config,
        )
        summaries.append(s)

        core_file = RAW_DIR / f"{t_id}_core.geojson"
        if core_file.exists():
            with open(core_file) as f:
                core_geojson = json.load(f)
            all_features.extend(core_geojson["features"])

        if process_donut:
            donut_file = RAW_DIR / f"{t_id}_donut.geojson"
            if donut_file.exists():
                with open(donut_file) as f:
                    donut_geojson = json.load(f)
                all_features.extend(donut_geojson["features"])

        if s["already_done"]:
            status = "ALREADY DONE (skipped)"
        elif s["skipped"]:
            status = "SKIPPED (no intersection)"
        else:
            status = f"core={s['core']} polys  donut={s['donut']} polys"
        click.echo(f"    {status}")

    # Summary table
    click.echo("\n" + "=" * 60)
    click.echo(f"{'TILE':<20} {'CORE':>6} {'DONUT':>6} {'STATUS':>15}")
    click.echo("-" * 60)
    for s in summaries:
        if s["already_done"]:
            status = "ALREADY DONE"
        elif s["skipped"]:
            status = "SKIPPED"
        else:
            status = "OK"
        click.echo(f"{s['tile_id']:<20} {s['core']:>6} {s['donut']:>6} {status:>15}")
    click.echo("=" * 60)
    n_done = sum(1 for s in summaries if not s["already_done"] and not s["skipped"])
    n_already = sum(1 for s in summaries if s["already_done"])
    n_skipped = sum(1 for s in summaries if s["skipped"])
    click.echo(f"Processed this run: {n_done}  |  Already done (skipped): {n_already}  |  No intersection: {n_skipped}")

    # Merged output
    merged_geojson = {
        "type": "FeatureCollection",
        "crs": {"type": "name", "properties": {"name": "urn:ogc:def:crs:EPSG::25831"}},
        "metadata": {
            "model_versions": model_versions,
            "parameters": {
                "box_threshold": box_threshold,
                "text_threshold": text_threshold,
                "subtile_size_px": subtile_size,
                "subtile_overlap_px": subtile_overlap,
                "nms_iou_threshold": NMS_IOU_THRESHOLD,
            },
        },
        "features": all_features,
    }

    merged_path = RAW_DIR / "langsam_merged.geojson"
    with open(merged_path, "w") as f:
        json.dump(merged_geojson, f, indent=2)

    click.echo(f"\nMerged GeoJSON: {merged_path}")
    click.echo(f"Output: {RAW_DIR}\n")


# ---------------------------------------------------------------------------
# File-based wrapper (unified interface with owlv2, clipseg modules)
# ---------------------------------------------------------------------------

def run_langsam_file(
    tif_path: Path,
    output_dir: Optional[Path] = None,
    building_id: str = "building",
    log_metadata: dict | None = None,
) -> dict:
    t0 = time.time()
    output_dir = output_dir or RAW_DIR
    output_dir.mkdir(parents=True, exist_ok=True)

    log.info("LangSAM: reading %s", tif_path)
    with rasterio.open(tif_path) as src:
        img_np = src.read([1, 2, 3]).transpose(1, 2, 0)
        transform = src.transform

    pil_img = Image.fromarray(img_np)

    get_model()
    box_th = module_config.get("box_threshold", 0.55)
    text_th = module_config.get("text_threshold", 0.45)
    tile_size = module_config.get("subtile_size_px", 512)
    overlap = module_config.get("subtile_overlap_px", 64)

    results = run_langsam(
        pil_img, transform,
        box_threshold=box_th,
        text_threshold=text_th,
        use_tiling=True,
        subtile_size=tile_size,
        subtile_overlap=overlap,
    )

    raw_count = len(results)
    log.info("LangSAM: %d raw detections", raw_count)

    polys = [r["polygon"] for r in results]
    scores = [r["score"] for r in results]

    min_area = module_config.get("min_polygon_area_m2", MIN_POLYGON_AREA_M2)
    max_area = module_config.get("max_polygon_area_m2", MAX_POLYGON_AREA_M2)
    max_aspect = module_config.get("max_aspect_ratio", MAX_ASPECT_RATIO)
    merge_dist = module_config.get("merge_distance_m", MERGE_DISTANCE_M)

    # area filter
    keep = [(p, s) for p, s in zip(polys, scores) if min_area <= p.area <= max_area]
    if not keep:
        polys, scores = [], []
    else:
        polys, scores = zip(*keep)
        polys = list(polys)
        scores = list(scores)
        # aspect ratio filter
        keep2 = []
        for p, s in zip(polys, scores):
            if not p.is_valid:
                p = p.buffer(0)
            if p.is_empty:
                continue
            bounds = p.bounds
            w = bounds[2] - bounds[0]
            h = bounds[3] - bounds[1]
            if w == 0 or h == 0:
                continue
            if max(w, h) / min(w, h) <= max_aspect:
                keep2.append((p, s))
        if keep2:
            polys, scores = zip(*keep2)
            polys = list(polys)
            scores = list(scores)
        else:
            polys, scores = [], []
        # merge nearby
        if polys and merge_dist > 0:
            from shapely.ops import unary_union
            from shapely.geometry import MultiPolygon
            merged = unary_union([p.buffer(merge_dist / 2) for p in polys])
            if merged.geom_type == "MultiPolygon":
                kept = [p for p in merged.geoms if p.area >= min_area]
                polys = kept if kept else []
            elif merged.geom_type == "Polygon":
                polys = [merged] if merged.area >= min_area else []
            else:
                polys = []

    meta = {
        "model": "langsam",
        "building_id": building_id,
        "detections": len(polys),
        "raw_detections": raw_count,
        "box_threshold": box_th,
        "text_threshold": text_th,
        "subtile_size_px": tile_size,
        "subtile_overlap_px": overlap,
        "time_s": round(time.time() - t0, 2),
    }

    geo_out = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": mapping(p),
                "properties": {"id": f"{building_id}_{i:04d}", "score": round(float(s), 3)},
            }
            for i, (p, s) in enumerate(zip(polys, scores))
        ],
    }
    geojson_path = output_dir / f"{building_id}.geojson"
    with open(geojson_path, "w") as f:
        json.dump(geo_out, f, indent=2)

    yaml_path = output_dir / f"{building_id}_meta.yaml"
    with open(yaml_path, "w") as f:
        yaml.dump(meta, f)

    log.info("LangSAM: %s (%d features)", geojson_path, len(polys))
    return meta


if __name__ == "__main__":
    main()
