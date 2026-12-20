"""Model attribution and paired polygon overlap for the review summary."""

from __future__ import annotations

from collections import Counter, defaultdict
from functools import lru_cache
import math
import sqlite3
from typing import Any

from pyproj import CRS, Transformer
from pyproj.exceptions import ProjError
from shapely import from_wkb
from shapely.errors import GEOSException
from shapely.ops import transform

from salabret_masks.processing import DuplicateConfig, overlap_metrics

from .evidence import _distribution
from .values import _finite_number


def recorded_duplicate_policy(metadata: object) -> dict[str, Any] | None:
    """Describe the deduplication used by a run with an explicitly recorded scope."""
    duplicates = metadata.get("duplicates") if isinstance(metadata, dict) else None
    if not isinstance(duplicates, dict) or duplicates.get("scope") not in (
        "global", "proposal_model",
    ):
        return None

    defaults = DuplicateConfig()
    fields = {
        "iou_threshold": defaults.iou_threshold,
        "iom_threshold": defaults.iom_threshold,
        "max_area_ratio": defaults.max_area_ratio,
        "min_intersection_area_m2": defaults.min_intersection_area,
        "min_mask_area_m2": defaults.min_mask_area,
        "max_mask_area_m2": defaults.max_mask_area,
    }
    policy = {"scope": duplicates["scope"]}
    for key, default in fields.items():
        raw = duplicates.get(key, default)
        if raw is None and key == "max_mask_area_m2":
            policy[key] = None
            continue
        value = _finite_number(raw)
        if value is None:
            return None
        policy[key] = value
    return policy


def _models(value: object) -> set[str]:
    values = value.split(",") if isinstance(value, str) else value
    if not isinstance(values, list):
        return set()
    return {
        model for item in values
        if isinstance(item, str)
        if (model := item.strip().lower().removesuffix("_crop"))
    }


def model_review_group(properties: dict[str, Any], provenance: str) -> tuple[str, str]:
    """Attribute a mask once, using its geometry origin rather than supporting models."""
    if provenance == "manual":
        return "manual", ""
    models = _models(properties.get("representative_prompt_model"))
    if not models:
        contributions = properties.get("model_contributions")
        if isinstance(contributions, list):
            models = _models([
                entry.get("model") for entry in contributions
                if isinstance(entry, dict)
                and isinstance(entry.get("roles"), list)
                and "representative_geometry" in entry["roles"]
            ])
    if not models:
        models = _models(properties.get("proposal_models") or properties.get("prompt_models"))
    if len(models) == 1:
        return "model", next(iter(models))
    return "unattributed", ""


def model_review_outcome(decision: str, provenance: str, reason: str | None) -> str:
    """Distinguish alternatives, omissions and other discards without relabelling them."""
    if decision == "accepted" and provenance == "edited":
        return "accepted_edited"
    if decision == "removed":
        reasons = {item.strip() for item in (reason or "").split(";") if item.strip()}
        if reasons == {"model_omitted"}:
            return "omitted"
        if reasons and reasons <= {"duplicate", "valid_alternative"}:
            return "alternative"
    return decision


@lru_cache(maxsize=16)
def _equal_area_transform(crs: str) -> Transformer | None:
    source = CRS.from_user_input(crs)
    if source.is_geographic:
        return Transformer.from_crs(source, "EPSG:6933", always_xy=True)
    return None


def _paired_iou(row: sqlite3.Row) -> float | None:
    try:
        original = from_wkb(row["original_wkb"])
        edited = from_wkb(row["geometry_wkb"])
        projection = _equal_area_transform(row["working_crs"])
        if projection is not None:
            original = transform(projection.transform, original)
            edited = transform(projection.transform, edited)
        if not (original.is_valid and edited.is_valid and original.area > 0 and edited.area > 0):
            return None
        iou, _, _, _ = overlap_metrics(original, edited)
        return min(1.0, iou) if math.isfinite(iou) else None
    except (GEOSException, ProjError, TypeError, ValueError):
        return None


def model_review_statistics(
    connection: sqlite3.Connection,
    columns: dict[str, set[str]],
    counts: dict[tuple[str, str], Counter[str]],
    edited_groups: dict[tuple[str, str], tuple[str, str]],
) -> dict[str, Any]:
    """Summarize decisions and compare accepted edits against each item's initial polygon."""
    overlaps: dict[tuple[str, str], list[float]] = defaultdict(list)
    if (edited_groups and "working_crs" in columns["gr_collections"]
            and all("geometry_wkb" in columns[table] for table in ("gr_items", "gr_item_versions"))):
        for row in connection.execute("""
            SELECT item.collection_id, item.item_id, collection.working_crs,
                   item.geometry_wkb, original.geometry_wkb AS original_wkb
            FROM gr_items AS item
            JOIN gr_collections AS collection USING (collection_id)
            JOIN gr_item_versions AS original USING (collection_id, item_id)
            WHERE collection.purpose = 'mask_output'
              AND item.review_state = 'reviewed' AND item.decision = 'include'
              AND original.version = 1 AND original.action = 'imported'
              AND EXISTS (
                  SELECT 1 FROM gr_item_versions AS edit
                  WHERE edit.collection_id = item.collection_id AND edit.item_id = item.item_id
                    AND edit.action IN ('geometry_edited', 'geometry_proposal_materialized')
              )
        """):
            group = edited_groups.get((row["collection_id"], row["item_id"]))
            if group is not None:
                iou = _paired_iou(row)
                if iou is not None:
                    overlaps[group].append(iou)

    return {"series": [
        {
            "origin": group[0],
            "model": group[1] or None,
            "outcomes": dict(outcomes),
            "edit_iou": _distribution(overlaps[group]),
            "edit_dice": _distribution([2 * iou / (1 + iou) for iou in overlaps[group]]),
        }
        for group, outcomes in sorted(counts.items(), key=lambda entry: (not entry[0][1], entry[0]))
    ]}
