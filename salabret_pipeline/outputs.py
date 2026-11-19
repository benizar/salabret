"""Canonical project outputs for GIS review and reproducibility."""

from __future__ import annotations

import json
import hashlib
import math
import os
import sqlite3
from collections import defaultdict
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import uuid4

import geopandas as gpd
import yaml
from shapely import make_valid, normalize, set_precision, to_wkb
from shapely.geometry import GeometryCollection, MultiPolygon, Polygon, mapping
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from .config import project_relative_path
from .grading import (
    proposal_decision,
    review_grade,
    segmentation_quality_flags,
    validation_grade,
)
from .imagery.wms import redact_url
from .types import Consensus, Detection, PreparedSample, Segmentation

if TYPE_CHECKING:
    from salabret_masks import DeduplicatedMask, InstallationCandidate

    from .project import ProjectContext


def _round_optional(value: float | None, digits: int) -> float | None:
    return round(value, digits) if value is not None else None


def _feature_collection(features: list[dict[str, Any]], crs: str) -> dict[str, Any]:
    return {
        "type": "FeatureCollection",
        "crs": {"type": "name", "properties": {"name": crs}},
        "features": features,
    }


def _write_geojson(path: Path, features: list[dict[str, Any]], crs: str) -> None:
    path.write_text(
        json.dumps(_feature_collection(features, crs), indent=2, ensure_ascii=False),
        encoding="utf-8",
    )


def _review_wms_descriptor(
    review_config: dict[str, Any],
    imagery_config: dict[str, Any],
) -> dict[str, Any]:
    """Combine review WMS settings with canonical imagery provenance."""
    configured = review_config.get("wms", {})
    if not isinstance(configured, dict):
        return {}
    descriptor = dict(configured)
    if descriptor.get("url") is not None:
        descriptor["url"] = redact_url(str(descriptor["url"]))
    for key in (
        "provider",
        "product",
        "year",
        "attribution",
        "license",
        "published_at",
        "terms_url",
    ):
        if imagery_config.get(key) is not None:
            descriptor.setdefault(key, imagery_config[key])
    if descriptor.get("url") and descriptor.get("layers"):
        descriptor.setdefault("format", "image/jpeg")
        descriptor.setdefault("transparent", False)
    return json.loads(json.dumps(descriptor, default=str))


def _polygon_parts(geometry: BaseGeometry) -> list[Polygon]:
    """Extract positive-area polygons from a repaired mixed geometry."""
    if isinstance(geometry, Polygon):
        return [geometry] if geometry.area > 0 else []
    if isinstance(geometry, (MultiPolygon, GeometryCollection)):
        return [
            polygon
            for part in geometry.geoms
            for polygon in _polygon_parts(part)
        ]
    return []


def _model_contributions(
    sources: list[Segmentation],
    representative: Segmentation,
    *,
    consensus_by_id: dict[str, Consensus],
    detection_by_id: dict[str, Detection],
    validation_detections: list[Detection],
) -> list[dict[str, Any]]:
    """Keep model-specific detections and masks associated after deduplication."""
    contributions: dict[str, dict[str, Any]] = {}

    def contribution(model: str) -> dict[str, Any]:
        return contributions.setdefault(
            model,
            {
                "model": model,
                "roles": set(),
                "detection_ids": set(),
                "labels": set(),
                "scores": set(),
                "mask_ids": set(),
                "consensus_ids": set(),
                "segmenters": set(),
                "accepted_consensus_ids": set(),
                "rejected_consensus_ids": set(),
                "accepted_validation_ids": set(),
                "rejected_validation_ids": set(),
                "validation_positive_labels": set(),
                "validation_negative_labels": set(),
            },
        )

    for source in sources:
        consensus = consensus_by_id.get(source.consensus_id)
        prompt = (
            detection_by_id.get(consensus.prompt_detection_id or "")
            if consensus is not None
            else None
        )
        proposal_model = source.proposal_model or (
            prompt.model if prompt is not None else None
        )
        if proposal_model is not None:
            values = contribution(proposal_model)
            values["roles"].add("proposal")
            values["mask_ids"].add(source.mask_id)
            values["consensus_ids"].add(source.consensus_id)
            values["segmenters"].add(source.segmenter)
            if source.mask_id == representative.mask_id:
                values["roles"].add("representative_geometry")
            if consensus is not None:
                target = (
                    "accepted_consensus_ids"
                    if consensus.accepted_for_segmentation
                    else "rejected_consensus_ids"
                )
                values[target].add(consensus.consensus_id)
        if consensus is None:
            continue
        for model in consensus.models:
            values = contribution(model)
            if model != proposal_model:
                values["roles"].add("consensus_support")
            values["consensus_ids"].add(consensus.consensus_id)
        for detection_id in consensus.detection_ids:
            detection = detection_by_id.get(detection_id)
            if detection is None:
                continue
            values = contribution(detection.model)
            values["detection_ids"].add(detection.detection_id)
            values["labels"].add(detection.label)
            values["scores"].add(round(detection.score, 6))
            if detection.detection_id != consensus.prompt_detection_id:
                values["roles"].add("consensus_support")

    for detection in validation_detections:
        values = contribution(detection.model)
        values["roles"].add("validator")
        values["detection_ids"].add(detection.detection_id)
        values["labels"].add(detection.label)
        values["scores"].add(round(detection.score, 6))
        accepted = detection.appearance.get("validation_accepted")
        if accepted is True:
            values["accepted_validation_ids"].add(detection.detection_id)
        elif accepted is False:
            values["rejected_validation_ids"].add(detection.detection_id)
        positive_label = detection.appearance.get("validation_positive_label")
        negative_label = detection.appearance.get("validation_negative_label")
        if positive_label:
            values["validation_positive_labels"].add(str(positive_label))
        if negative_label:
            values["validation_negative_labels"].add(str(negative_label))

    role_order = {
        "representative_geometry": 0,
        "proposal": 1,
        "consensus_support": 2,
        "validator": 3,
    }
    return [
        {
            "model": model,
            "roles": sorted(values["roles"], key=role_order.get),
            "detection_ids": sorted(values["detection_ids"]),
            "labels": sorted(values["labels"]),
            "scores": sorted(values["scores"], reverse=True),
            "maximum_score": (
                max(values["scores"]) if values["scores"] else None
            ),
            "mask_ids": sorted(values["mask_ids"]),
            "consensus_ids": sorted(values["consensus_ids"]),
            "segmenters": sorted(values["segmenters"]),
            "accepted_consensus_count": len(
                values["accepted_consensus_ids"]
            ),
            "rejected_consensus_count": len(
                values["rejected_consensus_ids"]
            ),
            "validator_accepted_count": len(
                values["accepted_validation_ids"]
            ),
            "validator_rejected_count": len(
                values["rejected_validation_ids"]
            ),
            "validator_positive_labels": sorted(
                values["validation_positive_labels"]
            ),
            "validator_negative_labels": sorted(
                values["validation_negative_labels"]
            ),
        }
        for model, values in sorted(contributions.items())
    ]


def _normalized_review_masks(
    segmentations: list[Segmentation],
    deduplicated_masks: list[DeduplicatedMask],
    installations: list[InstallationCandidate],
    *,
    precision_m: float | None,
    consensus_grades: dict[str, str],
    consensus_by_id: dict[str, Consensus],
    detection_by_id: dict[str, Detection],
    segmentation_quality: dict[str, Any],
    source_seed_ids_by_sample: dict[str, tuple[str, ...]],
    source_fids_by_sample: dict[str, tuple[int, ...]],
) -> list[dict[str, Any]]:
    """Expose each deduplicated representative without fusing nearby masks."""
    if not deduplicated_masks:
        return []
    if precision_m is not None and (
        not math.isfinite(precision_m) or precision_m <= 0
    ):
        raise ValueError("Review mask precision must be a finite positive number")

    segmentation_by_id = {item.mask_id: item for item in segmentations}
    normalized_representatives: list[
        tuple[DeduplicatedMask, Segmentation, Polygon]
    ] = []
    for deduplicated in deduplicated_masks:
        representative_id = deduplicated.representative.record_id
        representative = segmentation_by_id.get(representative_id)
        if representative is None:
            raise ValueError(
                "Deduplicated representative is missing from segmentations: "
                f"{representative_id}"
            )
        geometry = (
            make_valid(representative.geometry)
            if not representative.geometry.is_valid
            else representative.geometry
        )
        if precision_m is not None:
            geometry = set_precision(geometry, precision_m, mode="valid_output")
        polygons = _polygon_parts(geometry)
        if not polygons:
            raise ValueError(
                "Segmentation mask collapsed during review normalization: "
                f"{representative_id}"
            )
        for component in polygons:
            normalized_representatives.append(
                (deduplicated, representative, component)
            )
    normalized_representatives.sort(
        key=lambda item: (
            item[2].bounds,
            item[0].mask_id,
            to_wkb(normalize(item[2]), hex=True),
        )
    )

    installation_ids_by_mask: dict[str, set[str]] = defaultdict(set)
    for installation in installations:
        for part_id in installation.part_ids:
            installation_ids_by_mask[part_id].add(
                installation.installation_id
            )

    review_masks: list[dict[str, Any]] = []
    for deduplicated, representative, component in normalized_representatives:
        sources = [
            segmentation_by_id[mask_id]
            for mask_id in deduplicated.member_ids
            if mask_id in segmentation_by_id
        ]
        source_consensuses = [
            consensus_by_id[item.consensus_id]
            for item in sources
            if item.consensus_id in consensus_by_id
        ]
        source_detection_ids = sorted(
            {
                detection_id
                for consensus in source_consensuses
                for detection_id in consensus.detection_ids
            }
        )
        source_detections = [
            detection_by_id[detection_id]
            for detection_id in source_detection_ids
            if detection_id in detection_by_id
        ]
        prompt_detections = [
            detection_by_id[consensus.prompt_detection_id]
            for consensus in source_consensuses
            if consensus.prompt_detection_id in detection_by_id
        ]
        validation_detections_by_id = {
            item.detection_id: item
            for item in source_detections
            if "validation_accepted" in item.appearance
        }
        validation_detections_by_id.update(
            {
                item.detection_id: item
                for consensus in source_consensuses
                for item in detection_by_id.values()
                if item.appearance.get("validation_source_detection_id")
                == consensus.prompt_detection_id
            }
        )
        validation_detections = list(validation_detections_by_id.values())
        representative_consensus = consensus_by_id.get(
            representative.consensus_id
        )
        representative_prompt = (
            detection_by_id.get(
                representative_consensus.prompt_detection_id or ""
            )
            if representative_consensus is not None
            else None
        )
        representative_proposal_model = representative.proposal_model or (
            representative_prompt.model
            if representative_prompt is not None
            else None
        )
        proposal_models = sorted(
            {
                item.proposal_model
                or (
                    detection_by_id[
                        consensus_by_id[item.consensus_id].prompt_detection_id
                    ].model
                    if item.consensus_id in consensus_by_id
                    and consensus_by_id[item.consensus_id].prompt_detection_id
                    in detection_by_id
                    else None
                )
                for item in sources
            }
            - {None}
        )
        quality_flags = segmentation_quality_flags(
            segmenter=representative.segmenter,
            prompt_overlap_fraction=representative.prompt_overlap_fraction,
            mask_to_prompt_area_ratio=(
                representative.mask_to_prompt_area_ratio
            ),
            minimum_prompt_overlap=float(
                segmentation_quality.get("minimum_prompt_overlap", 0.75)
            ),
            maximum_mask_to_prompt_area_ratio=float(
                segmentation_quality.get(
                    "maximum_mask_to_prompt_area_ratio",
                    1.25,
                )
            ),
        )
        validator_accepted_count = sum(
            item.appearance.get("validation_accepted") is True
            for item in validation_detections
        )
        validator_rejected_count = sum(
            item.appearance.get("validation_accepted") is False
            for item in validation_detections
        )
        source_mask_ids = list(deduplicated.member_ids)
        source_grades = sorted(
            {
                consensus_grades[item.consensus_id]
                for item in sources
                if item.consensus_id in consensus_grades
            }
        )
        automatic_grade = (
            "red"
            if "red" in source_grades
            else "orange"
            if "orange" in source_grades
            else "green"
            if "green" in source_grades
            else None
        )
        automatic_review_grade = review_grade(
            automatic_grade,
            validator_rejected=validator_rejected_count > 0,
            quality_flags=quality_flags,
        )
        digest = hashlib.sha256(
            deduplicated.mask_id.encode("utf-8")
            + to_wkb(normalize(component))
        ).hexdigest()[:16]
        review_masks.append(
            {
                "item_id": f"review-mask-{digest}",
                "geometry": component,
                "properties": {
                    "area_m2": float(component.area),
                    "source_mask_ids": source_mask_ids,
                    "source_mask_count": len(source_mask_ids),
                    "deduplicated_mask_id": deduplicated.mask_id,
                    "representative_mask_id": representative.mask_id,
                    "representative_consensus_id": representative.consensus_id,
                    "representative_prompt_detection_id": (
                        representative_consensus.prompt_detection_id
                        if representative_consensus is not None
                        else None
                    ),
                    "representative_prompt_model": (
                        representative_proposal_model
                    ),
                    "representative_prompt_label": (
                        representative_prompt.label
                        if representative_prompt is not None
                        else None
                    ),
                    "representative_prompt_score": (
                        round(representative_prompt.score, 6)
                        if representative_prompt is not None
                        else None
                    ),
                    "representative_segmenter": representative.segmenter,
                    "representative_prompt_overlap_fraction": round(
                        representative.prompt_overlap_fraction,
                        6,
                    ),
                    "representative_mask_to_prompt_area_ratio": round(
                        representative.mask_to_prompt_area_ratio,
                        6,
                    ),
                    "segmentation_quality_flags": list(quality_flags),
                    "automatic_segmentation_quality_grade": (
                        "orange" if quality_flags else "green"
                    ),
                    "duplicate_count": len(source_mask_ids) - 1,
                    "sample_installation_ids": sorted(
                        {
                            item.installation_id
                            for item in sources
                            if item.installation_id is not None
                        }
                    ),
                    "installation_candidate_ids": sorted(
                        {
                            installation_id
                            for mask_id in (deduplicated.mask_id,)
                            for installation_id in installation_ids_by_mask[mask_id]
                        }
                    ),
                    "source_sample_ids": sorted(
                        {item.sample_id for item in sources}
                    ),
                    "source_seed_ids": sorted(
                        {
                            seed_id
                            for item in sources
                            for seed_id in source_seed_ids_by_sample.get(
                                item.sample_id, ()
                            )
                        }
                    ),
                    "source_fids": sorted(
                        {
                            source_fid
                            for item in sources
                            for source_fid in source_fids_by_sample.get(
                                item.sample_id, ()
                            )
                        }
                    ),
                    "source_chip_refs": sorted(
                        {f"{item.sample_id}:{item.chip_id}" for item in sources}
                    ),
                    "consensus_ids": sorted(
                        {item.consensus_id for item in sources}
                    ),
                    "source_detection_ids": source_detection_ids,
                    "source_models": sorted(
                        {
                            model
                            for consensus in source_consensuses
                            for model in consensus.models
                        }
                    ),
                    "source_labels": sorted(
                        {item.label for item in source_detections}
                    ),
                    "prompt_models": sorted(
                        {item.model for item in prompt_detections}
                    ),
                    "proposal_models": proposal_models,
                    "prompt_labels": sorted(
                        {item.label for item in prompt_detections}
                    ),
                    "validator_accepted_count": validator_accepted_count,
                    "validator_rejected_count": validator_rejected_count,
                    "validator_positive_labels": sorted(
                        {
                            str(item.appearance["validation_positive_label"])
                            for item in validation_detections
                            if item.appearance.get("validation_positive_label")
                        }
                    ),
                    "validator_negative_labels": sorted(
                        {
                            str(item.appearance["validation_negative_label"])
                            for item in validation_detections
                            if item.appearance.get("validation_negative_label")
                        }
                    ),
                    "validator_models": sorted(
                        {item.model for item in validation_detections}
                    ),
                    "accepted_source_count": sum(
                        item.accepted_for_segmentation
                        for item in source_consensuses
                    ),
                    "rejected_source_count": sum(
                        not item.accepted_for_segmentation
                        for item in source_consensuses
                    ),
                    "source_consensus_grades": source_grades,
                    "automatic_consensus_grade": automatic_grade,
                    "automatic_review_grade": automatic_review_grade,
                    "segmenters": sorted({item.segmenter for item in sources}),
                    "model_contributions": _model_contributions(
                        sources,
                        representative,
                        consensus_by_id=consensus_by_id,
                        detection_by_id=detection_by_id,
                        validation_detections=validation_detections,
                    ),
                    "normalization_precision_m": precision_m,
                    "normalization_method": (
                        "deduplicated_representative_explode"
                    ),
                },
            }
        )
    return review_masks


def write_run_metadata(
    gpkg_path: Path,
    manifest_path: Path,
    manifest: dict[str, Any],
) -> None:
    """Synchronize run metadata in the GeoPackage and YAML manifest."""
    temporary_path = manifest_path.with_name(
        f".{manifest_path.name}.{uuid4().hex}.tmp"
    )
    try:
        with temporary_path.open("x", encoding="utf-8") as stream:
            yaml.safe_dump(manifest, stream, sort_keys=False, allow_unicode=True)
            stream.flush()
            os.fsync(stream.fileno())
        with sqlite3.connect(gpkg_path) as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS run_metadata (
                    section TEXT PRIMARY KEY,
                    value_json TEXT NOT NULL
                )
                """
            )
            connection.execute("DELETE FROM run_metadata")
            connection.executemany(
                "INSERT INTO run_metadata (section, value_json) VALUES (?, ?)",
                [
                    (
                        str(section),
                        json.dumps(
                            value,
                            sort_keys=True,
                            ensure_ascii=False,
                            default=str,
                        ),
                    )
                    for section, value in manifest.items()
                ],
            )
            connection.execute(
                """
                INSERT OR REPLACE INTO gpkg_contents (
                    table_name, data_type, identifier, description,
                    last_change, srs_id
                ) VALUES (
                    'run_metadata', 'attributes', 'run_metadata',
                    'Pipeline configuration, model revisions, parameters, and counts',
                    strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), NULL
                )
                """
            )
        temporary_path.replace(manifest_path)
    finally:
        temporary_path.unlink(missing_ok=True)


def write_project_outputs(
    output_dir: Path,
    *,
    crs: str,
    samples: list[PreparedSample],
    detections: list[Detection],
    consensuses: list[Consensus],
    segmentations: list[Segmentation],
    deduplicated_masks: list[DeduplicatedMask],
    installations: list[InstallationCandidate] | None = None,
    manifest: dict[str, Any],
    proposal_models: tuple[str, ...],
    context: ProjectContext | None = None,
) -> Path:
    """Write canonical GIS outputs and a directly usable review workspace."""
    relative_path = (
        context.relative_path if context is not None else project_relative_path
    )
    proposal_validation_config = manifest.get("proposal_validation", {})
    clear_proposal_score = float(
        proposal_validation_config.get("clear_proposal_score", 0.70)
    )
    output_dir.mkdir(parents=True, exist_ok=True)
    source_seed_ids_by_sample = {
        sample.sample_id: sample.source_seed_ids for sample in samples
    }
    source_fids_by_sample = {
        sample.sample_id: tuple(
            seed.source_fid for seed in sample.source_seeds
        )
        for sample in samples
    }

    def source_lineage(sample_id: str) -> dict[str, str]:
        return {
            "source_seed_ids": ",".join(
                source_seed_ids_by_sample.get(sample_id, ())
            ),
            "source_fids": ",".join(
                str(value) for value in source_fids_by_sample.get(sample_id, ())
            ),
        }

    origin_features = [
        {
            "type": "Feature",
            "geometry": mapping(seed.point),
            "properties": {
                "sample_id": sample.sample_id,
                "source_seed_id": seed.sample_id,
                "source_fid": seed.source_fid,
                "role": "search_seed_not_ground_truth",
                **(
                    {
                        "priority_reliability": (
                            seed.priority_reliability
                        )
                    }
                    if seed.priority_reliability is not None
                    else {}
                ),
            },
        }
        for sample in samples
        for seed in sample.source_seeds
    ]
    parcel_features = [
        {
            "type": "Feature",
            "geometry": mapping(parcel.geometry),
            "properties": {
                "sample_id": sample.sample_id,
                "parcel_id": parcel.parcel_id,
                "contains_seed": parcel.contains_seed,
                "area_m2": round(float(parcel.geometry.area), 3),
                **source_lineage(sample.sample_id),
                **parcel.properties,
            },
        }
        for sample in samples
        for parcel in sample.context_parcels
    ]
    building_features = [
        {
            "type": "Feature",
            "geometry": mapping(building.geometry),
            "properties": {
                "sample_id": sample.sample_id,
                "building_id": building.building_id,
                "distance_m": round(building.distance_m, 3),
                "contains_seed": building.contains_seed,
                **source_lineage(sample.sample_id),
            },
        }
        for sample in samples
        for building in sample.buildings
    ]
    context_features = [
        {
            "type": "Feature",
            "geometry": mapping(context_feature.geometry),
            "properties": {
                **context_feature.properties,
                "sample_id": sample.sample_id,
                "context_id": context_feature.context_id,
                "source_name": context_feature.source_name,
                "spatial_predicate": context_feature.spatial_predicate,
                "matching_seed_ids": list(context_feature.matching_seed_ids),
                **source_lineage(sample.sample_id),
            },
        }
        for sample in samples
        for context_feature in sample.spatial_context
    ]
    chip_features = [
        {
            "type": "Feature",
            "geometry": mapping(chip.geometry),
            "properties": {
                "sample_id": chip.sample_id,
                "chip_id": chip.chip_id,
                "model": chip.model_name,
                "building_id": chip.building_id,
                "path": relative_path(chip.path),
                "width": chip.width,
                "height": chip.height,
                "width_m": round(
                    chip.geometry.bounds[2] - chip.geometry.bounds[0],
                    3,
                ),
                "height_m": round(
                    chip.geometry.bounds[3] - chip.geometry.bounds[1],
                    3,
                ),
                **source_lineage(chip.sample_id),
            },
        }
        for sample in samples
        for chip in sample.chips
    ]
    detection_by_id = {item.detection_id: item for item in detections}
    consensus_by_id = {item.consensus_id: item for item in consensuses}
    validations_by_source: dict[str, list[Detection]] = defaultdict(list)
    for item in detections:
        source_id = item.appearance.get("validation_source_detection_id")
        if source_id is not None:
            validations_by_source[str(source_id)].append(item)
    for values in validations_by_source.values():
        values.sort(key=lambda item: (item.model, item.detection_id))
    validation_by_source = {
        source_id: next(
            (
                item
                for item in values
                if item.appearance.get("validation_accepted") is True
            ),
            values[0],
        )
        for source_id, values in validations_by_source.items()
    }
    proposal_model_set = set(proposal_models)

    def detection_kind(item: Detection) -> str:
        if item.appearance.get("validation_source_detection_id") is not None:
            return "validator_evidence"
        if item.model in proposal_model_set:
            return "specialized_proposal"
        return "detection"

    specialized_support_ids = {
        item.prompt_detection_id
        for item in consensuses
        if item.is_consensus
        and item.prompt_detection_id is not None
        and item.prompt_detection_id in detection_by_id
        and any(
            model in proposal_model_set
            and model
            != detection_by_id[item.prompt_detection_id].model
            for model in item.models
        )
    }

    def automatic_proposal_decision(
        item: Detection,
    ) -> tuple[bool, str, str]:
        validation = validation_by_source.get(item.detection_id)
        item_clear_score = float(
            item.appearance.get("clear_proposal_score", clear_proposal_score)
        )
        accepted, grade, rule = proposal_decision(
            item.score,
            validation.appearance if validation is not None else None,
            clear_proposal_score=item_clear_score,
            nms_kept=bool(item.appearance.get("nms_kept", True)),
        )
        if (
            not accepted
            and item.detection_id in specialized_support_ids
            and bool(item.appearance.get("nms_kept", True))
        ):
            return True, "green", "specialized_model_support"
        return accepted, grade, rule

    def automatic_grade(item: Detection) -> str | None:
        if item.appearance.get("validation_source_detection_id") is not None:
            source = detection_by_id.get(
                str(item.appearance["validation_source_detection_id"])
            )
            if source is not None and source.model in proposal_model_set:
                return automatic_proposal_decision(source)[1]
            return validation_grade(item.appearance)
        if item.model in proposal_model_set:
            return automatic_proposal_decision(item)[1]
        return None

    detection_features = [
        {
            "type": "Feature",
            "geometry": mapping(item.geometry),
            "properties": {
                "detection_id": item.detection_id,
                "sample_id": item.sample_id,
                "chip_id": item.chip_id,
                "building_id": item.building_id,
                "model": item.model,
                "detection_kind": detection_kind(item),
                "label": item.label,
                "score": round(item.score, 6),
                "building_overlap": round(item.building_overlap, 6),
                "native_mask_available": item.native_geometry is not None,
                "automatic_consensus_grade": automatic_grade(item),
                **source_lineage(item.sample_id),
                **{
                    f"appearance_{key}": value
                    for key, value in item.appearance.items()
                    if value is None or isinstance(value, (bool, int, float, str))
                },
                **{
                    f"appearance_{key}": json.dumps(
                        value,
                        ensure_ascii=False,
                        sort_keys=True,
                    )
                    for key, value in item.appearance.items()
                    if isinstance(value, (dict, list, tuple))
                },
            },
        }
        for item in detections
    ]
    consensus_by_detection: dict[str, list[str]] = defaultdict(list)
    for item in consensuses:
        for detection_id in item.detection_ids:
            consensus_by_detection[detection_id].append(item.consensus_id)
    proposal_mask_features = []
    for item in detections:
        if item.model not in proposal_model_set:
            continue
        validations = validations_by_source.get(item.detection_id, [])
        validation = validation_by_source.get(item.detection_id)
        validation_values = validation.appearance if validation is not None else {}
        accepted_values = [
            candidate.appearance.get("validation_accepted")
            for candidate in validations
        ]
        accepted = (
            True
            if True in accepted_values
            else False
            if validations and all(value is False for value in accepted_values)
            else None
        )
        automatically_accepted, grade, automatic_rule = (
            automatic_proposal_decision(item)
        )
        proposal_mask_features.append(
            {
                "type": "Feature",
                "geometry": mapping(
                    item.native_geometry
                    if item.native_geometry is not None
                    else item.geometry
                ),
                "properties": {
                    "detection_id": item.detection_id,
                    "sample_id": item.sample_id,
                    "chip_id": item.chip_id,
                    "building_id": item.building_id,
                    "model": item.model,
                    "candidate_kind": detection_kind(item),
                    "label": item.label,
                    "score": round(item.score, 6),
                    **source_lineage(item.sample_id),
                    "review_geometry_source": (
                        "native_mask"
                        if item.native_geometry is not None
                        else "detection_bbox"
                    ),
                    "automatic_consensus_grade": grade,
                    "automatic_accepted": automatically_accepted,
                    "automatic_acceptance_rule": automatic_rule,
                    "nms_kept": bool(item.appearance.get("nms_kept", True)),
                    "validation_status": (
                        "accepted"
                        if accepted is True
                        else "rejected"
                        if accepted is False
                        else "not_evaluated"
                    ),
                    "validation_detection_id": (
                        validation.detection_id if validation is not None else None
                    ),
                    "validation_detection_ids": ",".join(
                        candidate.detection_id for candidate in validations
                    ),
                    "validation_models": ",".join(
                        candidate.model for candidate in validations
                    ),
                    "validation_results": json.dumps(
                        [
                            {
                                "detection_id": candidate.detection_id,
                                "model": candidate.model,
                                "accepted": candidate.appearance.get(
                                    "validation_accepted"
                                ),
                                "positive_score": candidate.appearance.get(
                                    "validation_positive_score"
                                ),
                                "negative_score": candidate.appearance.get(
                                    "validation_negative_score"
                                ),
                                "crop_bounds": candidate.appearance.get(
                                    "crop_bounds"
                                ),
                            }
                            for candidate in validations
                        ],
                        ensure_ascii=False,
                        sort_keys=True,
                    ),
                    "validation_acceptance_rule": validation_values.get(
                        "validation_acceptance_rule"
                    ),
                    "validation_positive_score": validation_values.get(
                        "validation_positive_score"
                    ),
                    "validation_minimum_positive_score": validation_values.get(
                        "validation_minimum_positive_score"
                    ),
                    "validation_positive_label": validation_values.get(
                        "validation_positive_label"
                    ),
                    "validation_negative_score": validation_values.get(
                        "validation_negative_score"
                    ),
                    "validation_negative_label": validation_values.get(
                        "validation_negative_label"
                    ),
                    "validation_positive_negative_ratio": validation_values.get(
                        "validation_positive_negative_ratio"
                    ),
                    "validation_context_positive_score": validation_values.get(
                        "validation_context_positive_score"
                    ),
                    "validation_context_positive_label": validation_values.get(
                        "validation_context_positive_label"
                    ),
                    "validation_context_negative_score": validation_values.get(
                        "validation_context_negative_score"
                    ),
                    "validation_context_negative_label": validation_values.get(
                        "validation_context_negative_label"
                    ),
                    "validation_minimum_proposal_iom": validation_values.get(
                        "validation_minimum_proposal_iom"
                    ),
                    "validation_group": validation_values.get(
                        "validation_group"
                    ),
                    "source_proposal_detection_ids": ",".join(
                        str(value)
                        for value in item.appearance.get(
                            "source_proposal_detection_ids", ()
                        )
                    ),
                    "source_proposal_models": ",".join(
                        str(value)
                        for value in item.appearance.get(
                            "source_proposal_models", ()
                        )
                    ),
                    "consensus_ids": ",".join(
                        sorted(consensus_by_detection[item.detection_id])
                    ),
                },
            }
        )
    def consensus_grade(item: Consensus) -> str:
        proposal = detection_by_id.get(item.prompt_detection_id or "")
        if proposal is not None and proposal.model in proposal_model_set:
            return automatic_proposal_decision(proposal)[1]
        validation = validation_by_source.get(item.prompt_detection_id or "")
        if validation is not None:
            return validation_grade(validation.appearance)
        linked_validations = [
            detection_by_id[detection_id]
            for detection_id in item.detection_ids
            if detection_id in detection_by_id
            and "validation_accepted" in detection_by_id[detection_id].appearance
        ]
        if linked_validations:
            return validation_grade(linked_validations[0].appearance)
        return "green" if item.accepted_for_segmentation else "orange"

    consensus_grades = {
        item.consensus_id: consensus_grade(item) for item in consensuses
    }

    def segmentation_lineage(item: Segmentation) -> dict[str, Any]:
        consensus = consensus_by_id.get(item.consensus_id)
        if consensus is None:
            return {}
        linked_detections = [
            detection_by_id[detection_id]
            for detection_id in consensus.detection_ids
            if detection_id in detection_by_id
        ]
        validation_detections = [
            detection
            for detection in linked_detections
            if "validation_accepted" in detection.appearance
        ]
        for validation in validations_by_source.get(
            consensus.prompt_detection_id or "", []
        ):
            if validation not in validation_detections:
                validation_detections.append(validation)
        prompt = detection_by_id.get(consensus.prompt_detection_id or "")
        return {
            "source_detection_ids": ",".join(consensus.detection_ids),
            "source_models": ",".join(consensus.models),
            "source_labels": ",".join(
                sorted({detection.label for detection in linked_detections})
            ),
            "prompt_model": prompt.model if prompt is not None else None,
            "prompt_kind": (
                detection_kind(prompt) if prompt is not None else None
            ),
            "proposal_model": item.proposal_model or (
                prompt.model if prompt is not None else None
            ),
            "prompt_label": prompt.label if prompt is not None else None,
            "prompt_score": (
                round(prompt.score, 6) if prompt is not None else None
            ),
            "validator_accepted": any(
                detection.appearance.get("validation_accepted") is True
                for detection in validation_detections
            ),
            "validator_rejected": any(
                detection.appearance.get("validation_accepted") is False
                for detection in validation_detections
            ),
            "validator_positive_labels": ",".join(
                sorted(
                    {
                        str(detection.appearance["validation_positive_label"])
                        for detection in validation_detections
                        if detection.appearance.get("validation_positive_label")
                    }
                )
            ),
            "validator_negative_labels": ",".join(
                sorted(
                    {
                        str(detection.appearance["validation_negative_label"])
                        for detection in validation_detections
                        if detection.appearance.get("validation_negative_label")
                    }
                )
            ),
            "automatic_accepted": consensus.accepted_for_segmentation,
        }

    consensus_features = [
        {
            "type": "Feature",
            "geometry": mapping(item.geometry),
            "properties": {
                "consensus_id": item.consensus_id,
                "sample_id": item.sample_id,
                "chip_id": item.chip_id,
                "building_id": item.building_id,
                "models": ",".join(item.models),
                "model_count": len(item.models),
                "detection_ids": ",".join(item.detection_ids),
                "mean_iou": round(item.mean_iou, 6),
                "max_iom": round(item.max_iom, 6),
                "accepted": item.accepted_for_segmentation,
                "cross_model_consensus": item.is_consensus,
                "automatic_consensus_grade": consensus_grades[item.consensus_id],
                **(
                    {
                        "seed_priority_distance_m": _round_optional(
                            item.seed_centroid_distance_m,
                            3,
                        ),
                        "seed_priority_rank": item.result_rank,
                        "seed_priority_first": item.is_primary,
                    }
                    if item.seed_centroid_distance_m is not None
                    else {}
                ),
                "prompt_strategy": item.prompt_strategy,
                "prompt_detection_id": item.prompt_detection_id,
                "prompt_kind": (
                    detection_kind(
                        detection_by_id[item.prompt_detection_id]
                    )
                    if item.prompt_detection_id in detection_by_id
                    else None
                ),
                "prompt_touches_chip_edge": item.prompt_touches_chip_edge,
                **source_lineage(item.sample_id),
            },
        }
        for item in consensuses
    ]
    mask_features = [
        {
            "type": "Feature",
            "geometry": mapping(item.geometry),
            "properties": {
                "mask_id": item.mask_id,
                "consensus_id": item.consensus_id,
                "installation_id": item.installation_id,
                "sample_id": item.sample_id,
                "chip_id": item.chip_id,
                "building_id": item.building_id,
                "area_m2": round(item.area_m2, 3),
                "prompt_area_m2": round(item.prompt_area_m2, 3),
                "axis_aligned_rectangularity": round(
                    item.axis_aligned_rectangularity,
                    6,
                ),
                "rotated_rectangularity": round(item.rotated_rectangularity, 6),
                "boundary_complexity": round(item.boundary_complexity, 6),
                "mask_to_prompt_area_ratio": round(
                    item.mask_to_prompt_area_ratio,
                    6,
                ),
                "prompt_overlap_fraction": round(
                    item.prompt_overlap_fraction,
                    6,
                ),
                "box_like_flag": item.box_like_flag,
                "automatic_consensus_grade": consensus_grades.get(
                    item.consensus_id
                ),
                **segmentation_lineage(item),
                **(
                    {
                        "seed_priority_distance_m": _round_optional(
                            item.seed_centroid_distance_m,
                            3,
                        ),
                        "seed_priority_rank": item.result_rank,
                        "seed_priority_first": item.is_primary,
                    }
                    if item.seed_centroid_distance_m is not None
                    else {}
                ),
                "raw_mask_path": (
                    relative_path(item.raw_mask_path)
                    if item.raw_mask_path is not None
                    else None
                ),
                "segmenter": item.segmenter,
                **source_lineage(item.sample_id),
            },
        }
        for item in segmentations
    ]
    grouped_masks: dict[str, list[Segmentation]] = defaultdict(list)
    for item in segmentations:
        grouped_masks[item.installation_id or item.mask_id].append(item)
    sample_installation_features = [
        {
            "type": "Feature",
            "geometry": mapping(
                unary_union([item.geometry for item in group])
            ),
            "properties": {
                "installation_id": installation_id,
                "sample_id": group[0].sample_id,
                **source_lineage(group[0].sample_id),
                "review_status": "unreviewed_candidate",
                "part_count": len(group),
                "mask_ids": ",".join(
                    sorted(item.mask_id for item in group)
                ),
                "area_m2": round(
                    unary_union([item.geometry for item in group]).area,
                    3,
                ),
            },
        }
        for installation_id, group in sorted(grouped_masks.items())
    ]
    global_installation_features = [
        {
            "type": "Feature",
            "geometry": mapping(item.geometry),
            "properties": {
                "installation_id": item.installation_id,
                "review_decision": "include",
                "review_state": "pending",
                "part_count": len(item.part_ids),
                "part_ids": ",".join(item.part_ids),
                "source_mask_ids": ",".join(
                    sorted(entry.record_id for entry in item.lineage)
                ),
                "source_samples": ",".join(
                    sorted(
                        {
                            entry.seed_id
                            for entry in item.lineage
                            if entry.seed_id is not None
                        }
                    )
                ),
                "source_seed_ids": ",".join(
                    sorted(
                        {
                            source_seed_id
                            for entry in item.lineage
                            if entry.seed_id is not None
                            for source_seed_id in source_seed_ids_by_sample.get(
                                entry.seed_id, (entry.seed_id,)
                            )
                        }
                    )
                ),
                "source_fids": ",".join(
                    str(source_fid)
                    for source_fid in sorted(
                        {
                            source_fid
                            for entry in item.lineage
                            if entry.seed_id is not None
                            for source_fid in source_fids_by_sample.get(
                                entry.seed_id, ()
                            )
                        }
                    )
                ),
                "consensus_ids": ",".join(
                    sorted(
                        {
                            str(entry.properties["consensus_id"])
                            for entry in item.lineage
                            if entry.properties.get("consensus_id") is not None
                        }
                    )
                ),
                "segmenters": ",".join(
                    sorted(
                        {
                            str(entry.properties["segmenter"])
                            for entry in item.lineage
                            if entry.properties.get("segmenter") is not None
                        }
                    )
                ),
                "area_m2": round(float(item.geometry.area), 3),
            },
        }
        for item in (installations or [])
    ]
    imagery_config = (
        context.pipeline_config.get("imagery", {}) if context is not None else {}
    )
    precision_value = imagery_config.get("resolution_m")
    review_precision_m = (
        float(precision_value) if precision_value is not None else None
    )
    normalized_review_masks = _normalized_review_masks(
        segmentations,
        deduplicated_masks,
        list(installations or []),
        precision_m=review_precision_m,
        consensus_grades=consensus_grades,
        consensus_by_id=consensus_by_id,
        detection_by_id=detection_by_id,
        segmentation_quality=dict(
            manifest.get("segmentation", {}).get("quality", {})
        ),
        source_seed_ids_by_sample=source_seed_ids_by_sample,
        source_fids_by_sample=source_fids_by_sample,
    )

    _write_geojson(output_dir / "origins.geojson", origin_features, crs)
    _write_geojson(output_dir / "parcels.geojson", parcel_features, crs)
    _write_geojson(output_dir / "buildings.geojson", building_features, crs)
    _write_geojson(output_dir / "context.geojson", context_features, crs)
    _write_geojson(output_dir / "chips.geojson", chip_features, crs)
    _write_geojson(output_dir / "detections.geojson", detection_features, crs)
    _write_geojson(
        output_dir / "proposal_masks.geojson",
        proposal_mask_features,
        crs,
    )
    _write_geojson(output_dir / "consensus.geojson", consensus_features, crs)
    _write_geojson(output_dir / "masks.geojson", mask_features, crs)
    _write_geojson(
        output_dir / "sample_installations.geojson",
        sample_installation_features,
        crs,
    )
    _write_geojson(
        output_dir / "installations.geojson",
        global_installation_features,
        crs,
    )

    gpkg_path = output_dir / "review.gpkg"
    gpkg_path.unlink(missing_ok=True)
    layers = {
        "origins": origin_features,
        "cadastral_parcels": parcel_features,
        "candidate_buildings": building_features,
        "spatial_context": context_features,
        "chip_bounds": chip_features,
        "detections": detection_features,
        "proposal_masks": proposal_mask_features,
        "consensus": consensus_features,
        "masks": mask_features,
        "sample_installations": sample_installation_features,
        "installations": global_installation_features,
    }
    for layer_name, features in layers.items():
        if not features:
            continue
        frame = gpd.GeoDataFrame.from_features(features, crs=crs)
        frame.to_file(gpkg_path, layer=layer_name, driver="GPKG")

    manifest["outputs"] = {
        "directory": relative_path(output_dir),
        "geopackage": relative_path(gpkg_path),
        "crs": crs,
        "counts": {
            "samples": len(samples),
            "source_seeds": sum(
                len(sample.source_seeds) for sample in samples
            ),
            "cadastral_parcels": len(parcel_features),
            "buildings": len(building_features),
            "spatial_context": len(context_features),
            "chips": len(chip_features),
            "detections": len(detections),
            "proposal_masks": len(proposal_mask_features),
            "consensus_candidates": len(consensuses),
            "accepted_consensus": sum(
                item.accepted_for_segmentation for item in consensuses
            ),
            "masks": len(segmentations),
            "deduplicated_masks": len(deduplicated_masks),
            "sample_installation_candidates": len(
                sample_installation_features
            ),
            "installation_candidates": len(global_installation_features),
            "review_masks": len(normalized_review_masks),
            "review_proposals": len(proposal_mask_features),
        },
    }
    write_run_metadata(gpkg_path, output_dir / "run.yaml", manifest)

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
    return gpkg_path
