"""Shared automatic consensus grades for QA and review outputs."""

from __future__ import annotations

from collections.abc import Mapping
from .model_catalog import model_manifest


CONSENSUS_GRADE_COLORS = {
    "green": "#2E7D32",
    "orange": "#E69F00",
    "red": "#C62828",
}


def validation_grade(appearance: Mapping[str, object]) -> str:
    """Return a grade when no source-model confidence is available."""
    accepted = appearance.get("validation_accepted")
    if accepted is True:
        return "green"
    return "orange"


def segmentation_quality_flags(
    *,
    segmenter: str,
    prompt_overlap_fraction: float,
    mask_to_prompt_area_ratio: float,
    minimum_prompt_overlap: float = 0.75,
    maximum_mask_to_prompt_area_ratio: float = 1.25,
) -> tuple[str, ...]:
    """Return conservative geometry warnings for a SAM-derived mask."""
    try:
        adapter = model_manifest(segmenter)["adapter"]
    except (OSError, ValueError):
        return ()
    if adapter != "ultralytics_sam":
        return ()
    flags = []
    if prompt_overlap_fraction < minimum_prompt_overlap:
        flags.append("low_prompt_overlap")
    if mask_to_prompt_area_ratio > maximum_mask_to_prompt_area_ratio:
        flags.append("mask_exceeds_prompt")
    return tuple(flags)


def review_grade(
    consensus_grade: str | None,
    *,
    validator_rejected: bool,
    quality_flags: tuple[str, ...],
) -> str | None:
    """Combine existence evidence and mask quality without upgrading either."""
    if consensus_grade != "green":
        return consensus_grade
    return "orange" if validator_rejected or quality_flags else "green"


def proposal_decision(
    proposal_score: float,
    validation_appearance: Mapping[str, object] | None,
    *,
    clear_proposal_score: float = 0.70,
    nms_kept: bool = True,
) -> tuple[bool, str, str]:
    """Return automatic inclusion, grade, and rule for one proposal."""
    if not nms_kept:
        return False, "orange", "nms_suppressed"
    if (
        validation_appearance is not None
        and validation_appearance.get("validation_accepted") is True
    ):
        return True, "green", "contrastive_validation"
    if proposal_score >= clear_proposal_score:
        return True, "orange", "clear_proposal"
    if (
        validation_appearance is not None
        and validation_appearance.get("validation_accepted") is False
    ):
        positive_value = validation_appearance.get(
            "validation_positive_score",
            0.0,
        )
        minimum_value = validation_appearance.get(
            "validation_minimum_positive_score",
            0.02,
        )
        positive_score = float(
            0.0 if positive_value is None else positive_value
        )
        minimum_positive_score = float(
            0.02 if minimum_value is None else minimum_value
        )
        if positive_score < minimum_positive_score:
            return False, "red", "dual_low_confidence"
        return False, "orange", "model_disagreement"
    return False, "orange", "not_evaluated"
