"""Initialize mask and proposal collections after publishing GIS evidence layers."""

from __future__ import annotations


from pathlib import Path
from typing import Any

from ..project import ProjectContext
from ..types import Detection
from .metadata import _review_wms_descriptor


def create_review_collections(
    gpkg_path: Path, crs: str, context: ProjectContext | None, imagery_config: dict[str, Any],
    normalized_review_masks: list[dict[str, Any]], proposal_mask_features: list[dict[str, Any]],
    detections: list[Detection],
) -> None:
    """Import the final masks and proposal triage into independently reviewable collections."""
    from salabret_review import (
        GeoPackageReviewRepository,
        ImportItem,
        ReviewService,
    )

    review_config = context.config.get("review", {}) if context is not None else {}
    wms = _review_wms_descriptor(
        review_config if isinstance(review_config, dict) else {},
        imagery_config if isinstance(imagery_config, dict) else {},
    )
    project_name = (
        str(context.config["project"].get("name", context.project_slug))
        if context is not None
        else "salabret"
    )
    review_service = ReviewService(GeoPackageReviewRepository(gpkg_path))
    review_service.create_collection(
        f"{project_name} masks",
        collection_id="masks",
        working_crs=crs,
        wms=wms,
        purpose="mask_output",
    )
    review_service.import_items(
        "masks",
        [
            ImportItem(
                item_id=str(item["item_id"]),
                geometry=item["geometry"],
                properties=dict(item["properties"]),
                source_id=str(item["item_id"]),
            )
            for item in normalized_review_masks
        ],
        source_crs=crs,
    )
    review_service.create_collection(
        f"{project_name} proposals",
        collection_id="proposals",
        working_crs=crs,
        wms=wms,
        purpose="proposal_triage",
    )
    proposal_feature_by_id = {
        str(feature["properties"]["detection_id"]): feature
        for feature in proposal_mask_features
    }
    review_service.import_items(
        "proposals",
        [
            ImportItem(
                item_id=item.detection_id,
                geometry=(
                    item.native_geometry
                    if item.native_geometry is not None
                    else item.geometry
                ),
                properties=dict(
                    proposal_feature_by_id[item.detection_id]["properties"]
                ),
                source_id=item.detection_id,
            )
            for item in detections
            if item.detection_id in proposal_feature_by_id
        ],
        source_crs=crs,
    )
