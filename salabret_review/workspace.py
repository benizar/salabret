"""Creation of review GeoPackages from pipeline or external evidence."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import fiona
from pyproj import CRS, Transformer
from shapely.geometry import mapping, shape
from shapely.ops import transform as transform_geometry

from salabret_masks import MaskRecord, load_masks


EVIDENCE_LAYERS = (
    "origins",
    "cadastral_parcels",
    "candidate_buildings",
    "spatial_context",
    "chip_bounds",
    "detections",
    "proposal_masks",
    "consensus",
    "masks",
    "sample_installations",
    "installations",
)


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
) -> dict[str, object]:
    """Read immutable evidence filtered by bounds and optional sample IDs."""
    if layer not in list_evidence_layers(workspace_path):
        raise ValueError(f"Evidence layer is not available: {layer}")
    features = []
    with fiona.open(workspace_path, layer=layer) as source:
        source_crs = CRS.from_user_input(source.crs_wkt or source.crs)
        wgs84 = CRS.from_epsg(4326)
        source_bbox = bbox_wgs84
        if bbox_wgs84 is not None and not source_crs.equals(wgs84):
            to_source = Transformer.from_crs(
                wgs84,
                source_crs,
                always_xy=True,
            )
            source_bbox = to_source.transform_bounds(*bbox_wgs84)
        selected = source.filter(bbox=source_bbox) if source_bbox else source
        to_wgs84 = (
            None
            if source_crs.equals(wgs84)
            else Transformer.from_crs(source_crs, wgs84, always_xy=True)
        )
        for feature in selected:
            if feature.geometry is None:
                continue
            properties = dict(feature.properties)
            if sample_ids and str(properties.get("sample_id")) not in sample_ids:
                continue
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
    return {"type": "FeatureCollection", "features": features}
