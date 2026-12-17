"""GIS views of detections, accepted and rejected proposals, consensus and mask parts."""

from __future__ import annotations

from collections import defaultdict
from typing import Any
import json

from shapely.geometry import mapping

from ..grading import proposal_decision, validation_grade
from ..types import Consensus, Detection, Segmentation
from . import FeatureLayers, SerializePath, SourceLineage


def _round_optional(value: float | None, digits: int) -> float | None:
    return round(value, digits) if value is not None else None


def model_layers(
    detections: list[Detection], consensuses: list[Consensus], segmentations: list[Segmentation],
    proposal_models: tuple[str, ...], clear_proposal_score: float,
    source_lineage: SourceLineage, relative_path: SerializePath,
) -> tuple[FeatureLayers, dict[str, str], dict[str, Consensus], dict[str, Detection]]:
    """Build model evidence and the indexes needed to preserve review provenance."""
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
    layers = {"detections": detection_features, "proposal_masks": proposal_mask_features,
              "consensus": consensus_features, "masks": mask_features}
    return layers, consensus_grades, consensus_by_id, detection_by_id
