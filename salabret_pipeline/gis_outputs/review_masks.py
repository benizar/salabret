"""Deduplicated review features, per-model contributions and lineage."""

from __future__ import annotations

from collections import defaultdict
from typing import Any
import hashlib
import math

from shapely import make_valid, normalize, set_precision, to_wkb
from shapely.geometry import GeometryCollection, MultiPolygon, Polygon
from shapely.geometry.base import BaseGeometry

from ..grading import review_grade, segmentation_quality_flags
from ..types import Consensus, Detection, Segmentation
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from salabret_masks import DeduplicatedMask, InstallationCandidate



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
    """Expose each consolidated contour and its original mask lineage."""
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
        geometry = deduplicated.geometry
        if not geometry.is_valid:
            geometry = make_valid(geometry)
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
        seam_links = deduplicated.properties.get("chip_seam_links", [])
        seam_proposal_ids = {
            link["proposal_detection_id"] for link in seam_links
            if link.get("method") == "suppressed_native_continuation"
        }
        source_detection_ids = sorted(
            seam_proposal_ids | {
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
        seam_joins = sum(link.get("method") == "complementary" for link in seam_links)
        normalization_method = "deduplicated_representative_explode"
        if seam_joins or seam_proposal_ids:
            normalization_method = "chip_seam_union"
        elif seam_links:
            normalization_method = "chip_edge_duplicate"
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
                    "duplicate_count": len(source_mask_ids) - 1 - seam_joins,
                    **({"chip_seam_links": seam_links} if seam_links else {}),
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
                        | {
                            f"{item.sample_id}:{item.chip_id}" for item in source_detections
                            if item.detection_id in seam_proposal_ids
                        }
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
                    "normalization_method": normalization_method,
                },
            }
        )
    return review_masks
