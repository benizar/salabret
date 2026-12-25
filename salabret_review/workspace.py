"""Creation of review GeoPackages from pipeline or external evidence."""

from __future__ import annotations

from contextlib import closing
import json
import math
import shutil
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import fiona
from pyproj import CRS, Transformer
from pyproj.exceptions import CRSError
from shapely.geometry import Polygon, box, mapping, shape
from shapely.ops import transform as transform_geometry

from salabret_masks import MaskRecord, load_masks


EVIDENCE_LAYERS = (
    "origins",
    "cadastral_parcels",
    "candidate_buildings",
    "spatial_context",
    "roi_bounds",
    "chip_bounds",
    "roi_retry_seeds",
    "roi_retry_fragments",
    "detections",
    "proposal_masks",
    "consensus",
    "masks",
    "sample_installations",
    "installations",
)


def workspace_metadata(workspace: Path, section: str) -> dict[str, Any]:
    """Read one recorded section without opening the GeoPackage for writes."""
    try:
        with closing(sqlite3.connect(f"{workspace.as_uri()}?mode=ro", uri=True)) as db:
            row = db.execute(
                "SELECT value_json FROM run_metadata WHERE section = ?", (section,),
            ).fetchone()
        value = json.loads(row[0]) if row else None
    except (sqlite3.DatabaseError, TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def workspace_pixel_size(workspace: Path) -> float | None:
    """Return the recorded inference pixel size in metres, when known."""
    value = workspace_metadata(workspace, "imagery").get("resolution_m")
    if type(value) in {int, float} and math.isfinite(value) and value > 0:
        return float(value)
    return None


def prepare_review_workspace(
    input_path: Path,
    workspace_path: Path,
    *,
    working_crs: str,
    source_crs: str | None = None,
    layer: str = "installations",
    id_property: str = "installation_id",
) -> list[MaskRecord]:
    """Copy complete pipeline evidence or package an external candidate layer."""
    input_path = Path(input_path)
    workspace_path = Path(workspace_path)
    if workspace_path.suffix.lower() != ".gpkg":
        raise ValueError("Review workspace must use a .gpkg file")
    if workspace_path.exists():
        raise FileExistsError(f"Review workspace already exists: {workspace_path}")
    if input_path.resolve() == workspace_path.resolve():
        raise ValueError("Review input and workspace must be different files")
    workspace_path.parent.mkdir(parents=True, exist_ok=True)

    if input_path.suffix.lower() == ".gpkg":
        if layer not in fiona.listlayers(input_path):
            raise ValueError(
                f"Review layer {layer!r} is not present in {input_path}"
            )
        shutil.copy2(input_path, workspace_path)
        return load_masks(
            workspace_path,
            target_crs=working_crs,
            layer=layer,
            id_property=id_property,
            source_name=input_path.stem,
        )

    records = load_masks(
        input_path,
        source_crs=source_crs,
        target_crs=working_crs,
        layer=layer if input_path.suffix.lower() == ".gpkg" else None,
        id_property=id_property,
        source_name=input_path.stem,
    )
    schema = {
        "geometry": "Unknown",
        "properties": {
            "record_id": "str",
            "source_id": "str",
            "properties": "str",
        },
    }
    with fiona.open(
        workspace_path,
        mode="w",
        driver="GPKG",
        layer=layer,
        crs=working_crs,
        schema=schema,
    ) as destination:
        for record in records:
            destination.write(
                {
                    "geometry": mapping(record.geometry),
                    "properties": {
                        "record_id": record.record_id,
                        "source_id": record.source_feature_id,
                        "properties": json.dumps(
                            record.properties,
                            sort_keys=True,
                            ensure_ascii=False,
                        ),
                    },
                }
            )
    return records


def list_evidence_layers(workspace_path: Path) -> list[str]:
    """List immutable pipeline evidence layers present in a workspace."""
    available = set(fiona.listlayers(workspace_path))
    return [name for name in EVIDENCE_LAYERS if name in available]


def evidence_feature_collection(
    workspace_path: Path,
    layer: str,
    *,
    bbox_wgs84: tuple[float, float, float, float] | None = None,
    sample_ids: set[str] | None = None,
    limit: int | None = None,
) -> dict[str, object]:
    """Read immutable evidence filtered by bounds and optional sample IDs."""
    if layer not in list_evidence_layers(workspace_path):
        if layer == "roi_bounds":
            features = []
            truncated = False
            viewport = box(*bbox_wgs84) if bbox_wgs84 is not None else None
            for sample_id, polygon in _recorded_rois(workspace_path, sample_ids):
                if viewport is not None and not viewport.intersects(polygon):
                    continue
                if limit is not None and len(features) == limit:
                    truncated = True
                    break
                features.append({
                    "type": "Feature", "id": sample_id, "geometry": mapping(polygon),
                    "properties": {"sample_id": sample_id},
                })
            result: dict[str, object] = {"type": "FeatureCollection", "features": features}
            if limit is not None:
                result["truncated"] = truncated
            return result
        raise ValueError(f"Evidence layer is not available: {layer}")
    return _vector_view(
        workspace_path, layer, bbox_wgs84, sample_ids=sample_ids, limit=limit,
    )


def source_seed_view(
    path: Path, layer: str, bounds: tuple[float, float, float, float],
) -> dict[str, object]:
    """Return original search points without exposing the source's other attributes."""
    return _vector_view(path, layer, bounds, seed_only=True, limit=25_000)


def evidence_coverage(
    workspace_path: Path, *, allowed_layers: set[str] | None = None,
) -> dict[str, object]:
    """Describe prepared seeds, regions of interest, and chips with or without masks."""
    layers = list_evidence_layers(workspace_path)
    if allowed_layers is not None:
        layers = [layer for layer in layers if layer in allowed_layers]
    extents = []
    counts = {}
    for layer in ("origins", "roi_bounds", "chip_bounds"):
        if layer not in layers:
            continue
        with fiona.open(workspace_path, layer=layer) as source:
            counts[layer] = len(source)
            if counts[layer]:
                transformer = Transformer.from_crs(
                    source.crs_wkt or source.crs, "EPSG:4326", always_xy=True,
                )
                extents.append(transformer.transform_bounds(*source.bounds))
    if "roi_bounds" not in layers and (allowed_layers is None or "roi_bounds" in allowed_layers):
        recorded = [polygon.bounds for _, polygon in _recorded_rois(workspace_path)]
        if recorded:
            layers.append("roi_bounds")
            counts["roi_bounds"] = len(recorded)
            extents.extend(recorded)
    bounds = None
    if extents:
        west, south, east, north = zip(*extents)
        bounds = [min(west), min(south), max(east), max(north)]
    return {"layers": layers, "counts": counts, "bounds": bounds}


def _recorded_rois(
    workspace: Path, sample_ids: set[str] | None = None,
) -> Iterator[tuple[str, Polygon]]:
    """Reconstruct legacy ROIs from their recorded windows, without altering the file."""
    try:
        with closing(sqlite3.connect(
            f"{workspace.resolve().as_uri()}?mode=ro", uri=True,
        )) as db:
            sections = {
                key: json.loads(value)
                for key, value in db.execute(
                    "SELECT section, value_json FROM run_metadata "
                    "WHERE section IN ('samples', 'outputs')",
                )
            }
    except (sqlite3.Error, ValueError):
        return
    outputs, samples = sections.get("outputs"), sections.get("samples")
    if not isinstance(outputs, dict) or not isinstance(samples, list):
        return
    crs = outputs.get("crs")
    if not isinstance(crs, str) or not crs:
        return
    try:
        to_wgs84 = Transformer.from_crs(crs, "EPSG:4326", always_xy=True)
    except CRSError:
        return
    for sample in samples:
        if not isinstance(sample, dict):
            continue
        sample_id, bounds = sample.get("sample_id"), sample.get("context_bounds")
        if not isinstance(sample_id, str) or (sample_ids and sample_id not in sample_ids):
            continue
        if not isinstance(bounds, list) or len(bounds) != 4 or not all(
            isinstance(value, (int, float)) and math.isfinite(value) for value in bounds
        ):
            continue
        west, south, east, north = bounds
        if not (west < east and south < north):
            continue
        polygon = transform_geometry(to_wgs84.transform, box(*bounds))
        if all(math.isfinite(value) for value in polygon.bounds):
            yield sample_id, polygon


def _vector_view(
    path: Path,
    layer: str,
    bounds: tuple[float, float, float, float] | None,
    *,
    sample_ids: set[str] | None = None,
    limit: int | None = None,
    seed_only: bool = False,
) -> dict[str, object]:
    features = []
    truncated = False
    with fiona.open(path, layer=layer) as source:
        source_crs = CRS.from_user_input(source.crs_wkt or source.crs)
        wgs84 = CRS.from_epsg(4326)
        source_bbox = bounds
        if bounds is not None and not source_crs.equals(wgs84):
            to_source = Transformer.from_crs(
                wgs84,
                source_crs,
                always_xy=True,
            )
            source_bbox = to_source.transform_bounds(*bounds)
        selected = source.filter(bbox=source_bbox) if source_bbox else source
        to_wgs84 = (
            None
            if source_crs.equals(wgs84)
            else Transformer.from_crs(source_crs, wgs84, always_xy=True)
        )
        for feature in selected:
            if feature.geometry is None:
                continue
            if seed_only and feature.geometry.type not in ("Point", "MultiPoint"):
                continue
            properties = {"source_fid": str(feature.id)} if seed_only else dict(feature.properties)
            if sample_ids and str(properties.get("sample_id")) not in sample_ids:
                continue
            if limit is not None and len(features) == limit:
                truncated = True
                break
            geometry = shape(feature.geometry)
            if to_wgs84 is not None:
                geometry = transform_geometry(to_wgs84.transform, geometry)
            features.append(
                {
                    "type": "Feature",
                    "id": str(feature.id),
                    "geometry": mapping(geometry),
                    "properties": properties,
                }
            )
    result: dict[str, object] = {"type": "FeatureCollection", "features": features}
    if limit is not None:
        result["truncated"] = truncated
    return result
