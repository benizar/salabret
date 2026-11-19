"""GeoJSON and GeoPackage exports for normalized masks."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterable

import fiona
from pyproj import CRS, Transformer
from shapely.geometry import mapping
from shapely.ops import transform as transform_geometry

from .models import (
    DeduplicatedMask,
    InstallationCandidate,
    LineageEntry,
    MaskRecord,
)

Exportable = MaskRecord | DeduplicatedMask | InstallationCandidate


def _lineage_json(lineage: tuple[LineageEntry, ...]) -> list[dict[str, Any]]:
    return [
        {
            "record_id": entry.record_id,
            "source": entry.source,
            "source_feature_id": entry.source_feature_id,
            "seed_id": entry.seed_id,
            "properties": entry.properties,
        }
        for entry in lineage
    ]


def _item_values(
    item: Exportable,
) -> tuple[str, str, dict[str, Any], list[dict[str, Any]]]:
    if isinstance(item, MaskRecord):
        properties = {
            **item.properties,
            "source": item.source,
            "source_feature_id": item.source_feature_id,
            "seed_id": item.seed_id,
            "score": item.score,
        }
        return (
            item.record_id,
            "mask",
            properties,
            _lineage_json(item.complete_lineage()),
        )
    if isinstance(item, DeduplicatedMask):
        properties = {
            **item.properties,
            "representative_id": item.representative.record_id,
            "member_ids": list(item.member_ids),
            "member_count": len(item.member_ids),
            "duplicate_links": [
                {
                    "first_id": link.first_id,
                    "second_id": link.second_id,
                    "iou": link.iou,
                    "iom": link.iom,
                    "intersection_area": link.intersection_area,
                    "area_ratio": link.area_ratio,
                }
                for link in item.duplicate_links
            ],
        }
        return (
            item.mask_id,
            "deduplicated_mask",
            properties,
            _lineage_json(item.lineage),
        )
    return (
        item.installation_id,
        "installation",
        {**item.properties, "part_ids": list(item.part_ids)},
        _lineage_json(item.lineage),
    )


def _transform(item: Exportable, target_crs: str):
    source_crs = CRS.from_user_input(item.crs)
    destination_crs = CRS.from_user_input(target_crs)
    if source_crs.equals(destination_crs):
        return item.geometry
    transformer = Transformer.from_crs(source_crs, destination_crs, always_xy=True)
    return transform_geometry(transformer.transform, item.geometry)


def to_feature_collection(
    items: Iterable[Exportable],
    *,
    target_crs: str = "EPSG:4326",
) -> dict[str, Any]:
    """Convert masks or installations to a deterministic FeatureCollection."""
    normalized_crs = CRS.from_user_input(target_crs).to_string()
    features = []
    sortable: list[tuple[str, Exportable]] = []
    for item in items:
        identifier, _, _, _ = _item_values(item)
        sortable.append((identifier, item))
    for identifier, item in sorted(sortable, key=lambda value: value[0]):
        _, kind, properties, lineage = _item_values(item)
        features.append(
            {
                "type": "Feature",
                "id": identifier,
                "geometry": mapping(_transform(item, normalized_crs)),
                "properties": {
                    "id": identifier,
                    "kind": kind,
                    **properties,
                    "lineage": lineage,
                },
            }
        )
    collection = {
        "type": "FeatureCollection",
        "features": features,
    }
    if not CRS.from_user_input(normalized_crs).equals(
        CRS.from_epsg(4326)
    ):
        collection["crs"] = {
            "type": "name",
            "properties": {"name": normalized_crs},
        }
    return collection


def write_geojson(
    items: Iterable[Exportable],
    path: Path,
    *,
    target_crs: str = "EPSG:4326",
) -> Path:
    """Write a UTF-8 GeoJSON FeatureCollection in the requested CRS."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    document = to_feature_collection(items, target_crs=target_crs)
    path.write_text(
        json.dumps(document, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    return path


def write_geopackage(
    items: Iterable[Exportable],
    path: Path,
    *,
    layer: str = "masks",
    target_crs: str | None = None,
) -> Path:
    """Write masks to one GeoPackage layer using Fiona."""
    materialized = list(items)
    if not materialized:
        raise ValueError("Cannot write an empty GeoPackage layer")
    output_crs = CRS.from_user_input(target_crs or materialized[0].crs).to_string()
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    schema = {
        "geometry": "Unknown",
        "properties": {
            "item_id": "str",
            "kind": "str",
            "properties": "str",
            "lineage": "str",
        },
    }
    with fiona.open(
        path,
        mode="w",
        driver="GPKG",
        layer=layer,
        crs=output_crs,
        schema=schema,
    ) as destination:
        sortable = [(_item_values(item)[0], item) for item in materialized]
        for identifier, item in sorted(sortable, key=lambda value: value[0]):
            _, kind, properties, lineage = _item_values(item)
            destination.write(
                {
                    "geometry": mapping(_transform(item, output_crs)),
                    "properties": {
                        "item_id": identifier,
                        "kind": kind,
                        "properties": json.dumps(
                            properties,
                            sort_keys=True,
                            ensure_ascii=False,
                        ),
                        "lineage": json.dumps(
                            lineage,
                            sort_keys=True,
                            ensure_ascii=False,
                        ),
                    },
                }
            )
    return path
