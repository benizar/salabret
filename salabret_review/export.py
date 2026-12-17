"""Review collection exports."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Iterable

import fiona
from pyproj import CRS, Transformer
from shapely import STRtree
from shapely.geometry import mapping
from shapely.ops import transform as transform_geometry

from .models import OverlapReport, ReviewItem, TopologyOverlap


class ExportTopologyError(ValueError):
    """Raised when active export geometries overlap beyond tolerance."""

    def __init__(self, report: OverlapReport) -> None:
        details = ", ".join(
            f"{item.first_item_id}/{item.second_item_id} "
            f"({item.intersection_area:.9g})"
            for item in report.overlaps[:5]
        )
        remaining = len(report.overlaps) - 5
        if remaining > 0:
            details += f", and {remaining} more"
        super().__init__(
            "Active review geometries overlap above area tolerance "
            f"{report.area_tolerance:.9g}: {details}"
        )
        self.report = report


def _transformed_geometry(
    item: ReviewItem,
    transformer: Transformer | None,
):
    if transformer is None:
        return item.geometry
    return transform_geometry(transformer.transform, item.geometry)


def overlap_report(
    items: Iterable[ReviewItem],
    *,
    area_tolerance: float = 0.0,
) -> OverlapReport:
    """Report positive-area overlaps above tolerance in working-CRS units."""
    if not math.isfinite(area_tolerance) or area_tolerance < 0:
        raise ValueError(
            "Overlap area tolerance must be a finite non-negative number"
        )
    ordered = sorted(
        (item for item in items if item.decision == "include"),
        key=lambda item: item.item_id,
    )
    if not ordered:
        return OverlapReport(area_tolerance=area_tolerance, overlaps=())
    tree = STRtree([item.geometry for item in ordered])
    overlaps: list[TopologyOverlap] = []
    for first_index, first in enumerate(ordered):
        for raw_second_index in tree.query(
            first.geometry,
            predicate="intersects",
        ):
            second_index = int(raw_second_index)
            if second_index <= first_index:
                continue
            intersection_area = float(
                first.geometry.intersection(ordered[second_index].geometry).area
            )
            if intersection_area > area_tolerance:
                overlaps.append(
                    TopologyOverlap(
                        first_item_id=first.item_id,
                        second_item_id=ordered[second_index].item_id,
                        intersection_area=intersection_area,
                    )
                )
    return OverlapReport(
        area_tolerance=area_tolerance,
        overlaps=tuple(
            sorted(
                overlaps,
                key=lambda item: (
                    item.first_item_id,
                    item.second_item_id,
                ),
            )
        ),
    )


def validate_export_topology(
    items: Iterable[ReviewItem],
    *,
    area_tolerance: float = 0.0,
) -> OverlapReport:
    """Return a topology report or raise for overlaps above tolerance."""
    report = overlap_report(items, area_tolerance=area_tolerance)
    if not report.is_valid:
        raise ExportTopologyError(report)
    return report


def review_feature_collection(
    items: Iterable[ReviewItem],
    *,
    working_crs: str,
    target_crs: str = "EPSG:4326",
) -> dict[str, Any]:
    """Return review items as an ordered GeoJSON FeatureCollection."""
    source = CRS.from_user_input(working_crs)
    normalized_target = CRS.from_user_input(target_crs).to_string()
    target = CRS.from_user_input(normalized_target)
    transformer = (
        None
        if source.equals(target)
        else Transformer.from_crs(source, target, always_xy=True)
    )
    features = []
    for item in sorted(items, key=lambda value: (value.sort_key, value.item_id)):
        features.append(
            {
                "type": "Feature",
                "id": item.item_id,
                "geometry": mapping(
                    _transformed_geometry(item, transformer)
                ),
                "properties": {
                    **item.properties,
                    "_review_item_id": item.item_id,
                    "_review_source_id": item.source_id,
                    "_review_decision": item.decision,
                    "_review_state": item.review_state,
                    "_review_removal_reason": item.removal_reason,
                    "_review_version": item.version,
                    "_review_geometry_edited": item.geometry_edited,
                    "_review_manually_created": item.manually_created,
                    "_review_last_action": item.last_action,
                    "_review_can_undo": item.can_undo,
                },
            }
        )
    collection = {
        "type": "FeatureCollection",
        "features": features,
    }
    if not CRS.from_user_input(normalized_target).equals(CRS.from_epsg(4326)):
        collection["crs"] = {
            "type": "name",
            "properties": {"name": normalized_target},
        }
    return collection


def write_review_geojson(
    items: Iterable[ReviewItem],
    path: Path,
    *,
    working_crs: str,
    overlap_area_tolerance: float = 0.0,
) -> Path:
    """Validate and write active items as RFC 7946 EPSG:4326 GeoJSON."""
    materialized = list(items)
    validate_export_topology(
        materialized,
        area_tolerance=overlap_area_tolerance,
    )
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    document = review_feature_collection(
        materialized,
        working_crs=working_crs,
    )
    path.write_text(
        json.dumps(document, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    return path


def write_review_geopackage(
    items: Iterable[ReviewItem],
    path: Path,
    *,
    working_crs: str,
    layer: str = "reviewed_installations",
    overlap_area_tolerance: float = 0.0,
    attribution: dict[str, str] | None = None,
) -> Path:
    """Validate and write active geometry to a working-CRS GeoPackage."""
    materialized = sorted(
        items,
        key=lambda value: (value.sort_key, value.item_id),
    )
    validate_export_topology(
        materialized,
        area_tolerance=overlap_area_tolerance,
    )
    normalized_crs = CRS.from_user_input(working_crs).to_string()
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    schema = {
        "geometry": "Unknown",
        "properties": {
            "item_id": "str",
            "source_id": "str",
            "decision": "str",
            "state": "str",
            "version": "int",
            "properties": "str",
        },
    }
    with fiona.open(
        path,
        mode="w",
        driver="GPKG",
        layer=layer,
        crs=normalized_crs,
        schema=schema,
    ) as destination:
        if attribution:
            destination.update_tags(attribution)
        for item in materialized:
            destination.write(
                {
                    "geometry": mapping(item.geometry),
                    "properties": {
                        "item_id": item.item_id,
                        "source_id": item.source_id or "",
                        "decision": item.decision,
                        "state": item.review_state,
                        "version": item.version,
                        "properties": json.dumps(
                            item.properties,
                            sort_keys=True,
                            ensure_ascii=False,
                        ),
                    },
                }
            )
    return path
