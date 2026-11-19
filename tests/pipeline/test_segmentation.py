"""Tests for SAM mask geometry diagnostics."""

import numpy as np
import pytest
from affine import Affine
from shapely.geometry import Point, Polygon, box

from salabret_pipeline.segmentation import (
    eligible_sam_prompt_consensuses,
    group_segmentations,
    mask_quality_metrics,
    readable_sam_prompt_consensuses,
    run_sam2,
    segment_native_masks,
    select_segmentation_prompts,
)
from salabret_pipeline.types import (
    Chip,
    Consensus,
    Detection,
    PreparedSample,
    Seed,
    Segmentation,
)


def test_mask_quality_flags_a_perfect_rectangle() -> None:
    """A box-shaped mask must be exposed as suspicious, not silently accepted."""
    metrics = mask_quality_metrics(box(0, 0, 10, 5), box(0, 0, 10, 5))
    assert metrics["axis_aligned_rectangularity"] == 1.0
    assert metrics["rotated_rectangularity"] == 1.0
    assert metrics["boundary_complexity"] == 1.0
    assert metrics["box_like_flag"] is True


def test_mask_quality_retains_an_irregular_contour() -> None:
    """A U-shaped mask should have lower rectangularity and a complex boundary."""
    geometry = Polygon(
        [(0, 0), (4, 0), (4, 4), (3, 4), (3, 1), (1, 1), (1, 4), (0, 4)]
    )
    metrics = mask_quality_metrics(geometry, box(0, 0, 4, 4))
    assert metrics["rotated_rectangularity"] == pytest.approx(10 / 16)
    assert metrics["boundary_complexity"] > 1.0
    assert metrics["mask_to_prompt_area_ratio"] == pytest.approx(10 / 16)
    assert metrics["box_like_flag"] is False


def test_all_accepted_consensuses_are_selected_for_segmentation() -> None:
    """Separate installations must all reach SAM2 regardless of seed ranking."""
    common = {
        "sample_id": "seed-1",
        "chip_id": "chip-1",
        "building_id": "context-grid",
        "detection_ids": ("g-1", "o-1"),
        "models": ("groundingdino", "owlv2"),
        "bbox_px": (1.0, 1.0, 2.0, 2.0),
        "geometry": box(1, 1, 2, 2),
        "mean_iou": 0.8,
        "max_iom": 1.0,
        "is_consensus": True,
    }
    primary = Consensus(
        consensus_id="primary",
        result_rank=1,
        is_primary=True,
        **common,
    )
    secondary = Consensus(
        consensus_id="secondary",
        result_rank=2,
        **common,
    )
    assert select_segmentation_prompts([primary, secondary]) == [
        primary,
        secondary,
    ]


def test_clear_single_model_proposal_reaches_segmentation() -> None:
    """Automatic SolarSeg policy is independent from cross-model consensus."""
    proposal = Consensus(
        consensus_id="clear-proposal",
        sample_id="seed-1",
        chip_id="chip-1",
        building_id="context-grid",
        detection_ids=("solar-1",),
        models=("solarseg",),
        bbox_px=(1.0, 1.0, 2.0, 2.0),
        geometry=box(1, 1, 2, 2),
        mean_iou=0.0,
        max_iom=0.0,
        is_consensus=False,
        automatic_accepted=True,
    )

    assert select_segmentation_prompts([proposal]) == [proposal]


def test_low_priority_candidate_still_reaches_review_segmentation() -> None:
    """Automatic consensus grades must prioritize candidates, not suppress them."""
    proposal = Consensus(
        consensus_id="low-priority-proposal",
        sample_id="seed-1",
        chip_id="chip-1",
        building_id="context-grid",
        detection_ids=("solar-1",),
        models=("solarseg",),
        bbox_px=(1.0, 1.0, 2.0, 2.0),
        geometry=box(1, 1, 2, 2),
        mean_iou=0.0,
        max_iom=0.0,
        is_consensus=False,
        automatic_accepted=False,
    )

    assert proposal.accepted_for_segmentation is False
    assert select_segmentation_prompts([proposal]) == [proposal]


def test_accepted_only_policy_keeps_rejected_candidates_out_of_masks() -> None:
    """Rejected evidence remains reviewable without becoming a final mask."""
    common = {
        "sample_id": "seed-1",
        "chip_id": "chip-1",
        "building_id": "context-grid",
        "detection_ids": ("solar-1",),
        "models": ("solarseg",),
        "bbox_px": (1.0, 1.0, 2.0, 2.0),
        "geometry": box(1, 1, 2, 2),
        "mean_iou": 0.0,
        "max_iom": 0.0,
        "is_consensus": False,
    }
    accepted = Consensus(
        consensus_id="accepted",
        automatic_accepted=True,
        **common,
    )
    rejected = Consensus(
        consensus_id="rejected",
        automatic_accepted=False,
        **common,
    )

    assert select_segmentation_prompts(
        [accepted, rejected],
        candidate_policy="accepted_only",
    ) == [accepted]


def test_segmentation_candidate_policy_rejects_unknown_values() -> None:
    """A misspelled safety policy must fail instead of silently admitting all."""
    with pytest.raises(ValueError, match="candidate policy"):
        select_segmentation_prompts([], candidate_policy="accepted")


def test_nearby_mask_parts_share_an_installation_group() -> None:
    """Nearby parts are grouped without dropping their individual geometries."""
    masks = [
        Segmentation(
            mask_id=f"mask-{index}",
            consensus_id=f"consensus-{index}",
            sample_id="seed-1",
            chip_id="chip-1",
            building_id="context-grid",
            geometry=geometry,
            area_m2=geometry.area,
        )
        for index, geometry in enumerate(
            (box(0, 0, 2, 2), box(2.5, 0, 4, 2), box(10, 10, 12, 12)),
            start=1,
        )
    ]

    grouped = group_segmentations(masks, max_gap_m=1.0)

    assert len(grouped) == 3
    assert grouped[0].installation_id == grouped[1].installation_id
    assert grouped[2].installation_id != grouped[0].installation_id


def test_native_proposal_mask_bypasses_sam(tmp_path) -> None:
    """A supported native mask must become output without a second segmenter."""
    geometry = box(2, 2, 8, 6)
    detection = Detection(
        detection_id="solar-1",
        sample_id="seed-1",
        chip_id="chip-1",
        building_id="context-grid",
        model="solarseg",
        label="solar-panel",
        score=0.9,
        bbox_px=(1, 1, 9, 7),
        geometry=box(1, 1, 9, 7),
        image_width=10,
        image_height=10,
        native_geometry=geometry,
        native_mask=np.ones((10, 10), dtype=bool),
    )
    consensus = Consensus(
        consensus_id="proposal-1",
        sample_id="seed-1",
        chip_id="chip-1",
        building_id="context-grid",
        detection_ids=("solar-1", "owl-1"),
        models=("owlv2", "solarseg"),
        bbox_px=(1, 1, 9, 7),
        geometry=box(1, 1, 9, 7),
        mean_iou=0.5,
        max_iom=1.0,
        is_consensus=True,
        prompt_detection_id="solar-1",
    )

    masks, unresolved = segment_native_masks(
        [consensus],
        [detection],
        diagnostics_dir=tmp_path,
    )

    assert unresolved == []
    assert len(masks) == 1
    assert masks[0].geometry.equals(geometry)
    assert masks[0].area_m2 == 24
    assert masks[0].mask_id == "proposal-1-native"
    assert masks[0].segmenter == "solarseg_native"
    assert masks[0].proposal_model == "solarseg"
    assert masks[0].raw_mask_path is not None
    assert masks[0].raw_mask_path.exists()


def test_sam2_rejects_validator_evidence_before_loading_a_model(tmp_path) -> None:
    """A zero-shot detection is never a SAM prompt, even with a legacy flag."""
    detection = Detection(
        detection_id="owl-1",
        sample_id="seed-1",
        chip_id="owl-crop-1",
        building_id="context-grid",
        model="owlv2",
        label="solar panel",
        score=0.8,
        bbox_px=(1, 1, 3, 3),
        geometry=box(1, 1, 3, 3),
        image_width=4,
        image_height=4,
        appearance={"zero_shot_prompt": True},
    )
    consensus = Consensus(
        consensus_id="invalid-prompt",
        sample_id="seed-1",
        chip_id="owl-crop-1",
        building_id="context-grid",
        detection_ids=("owl-1",),
        models=("owlv2",),
        bbox_px=(1, 1, 3, 3),
        geometry=detection.geometry,
        mean_iou=0,
        max_iom=0,
        is_consensus=True,
        prompt_detection_id="owl-1",
    )

    masks, metadata = run_sam2(
        [],
        [consensus],
        model_cache=tmp_path,
        detections=[detection],
        prompt_models=("solarseg", "owlv2"),
    )

    assert masks == []
    assert metadata["reason"] == "no allowlisted detector prompts"
    assert metadata["invalid_prompt_count"] == 1


def test_sam_prompt_allowlist_and_crop_lookup_are_both_explicit(
    tmp_path,
) -> None:
    """A specialized prompt needs selection and its exact saved crop."""
    crop_path = tmp_path / "solarseg-crop.tif"
    crop_path.touch()
    transform = Affine(1, 0, 0, 0, -1, 4)
    chip = Chip(
        chip_id="solarseg-crop-1",
        sample_id="seed-1",
        building_id="context-grid",
        path=crop_path,
        geometry=box(0, 0, 4, 4),
        transform=transform,
        width=4,
        height=4,
        model_name="solarseg",
    )
    sample = PreparedSample(
        seed=Seed("seed-1", 1, Point(1, 1)),
        context_path=tmp_path / "context.tif",
        context_geometry=box(0, 0, 4, 4),
        buildings=(),
        chips=(chip,),
        chips_by_model={"solarseg": (chip,)},
    )
    prompt = Detection(
        detection_id="solar-prompt-1",
        sample_id="seed-1",
        chip_id="solarseg-crop-1",
        building_id="context-grid",
        model="solarseg",
        label="solar panel",
        score=0.8,
        bbox_px=(1, 1, 3, 3),
        geometry=box(1, 1, 3, 3),
        image_width=4,
        image_height=4,
        transform=transform,
    )
    consensus = Consensus(
        consensus_id="solar-prompt-1",
        sample_id="seed-1",
        chip_id="solarseg-crop-1",
        building_id="context-grid",
        detection_ids=("solar-prompt-1",),
        models=("solarseg",),
        bbox_px=(1, 1, 3, 3),
        geometry=prompt.geometry,
        mean_iou=0,
        max_iom=0,
        is_consensus=False,
        automatic_accepted=True,
        prompt_detection_id="solar-prompt-1",
    )

    rejected, invalid_count = eligible_sam_prompt_consensuses(
        [consensus],
        [prompt],
        prompt_models=("owlv2",),
    )
    allowed, allowed_invalid_count = eligible_sam_prompt_consensuses(
        [consensus],
        [prompt],
        prompt_models=("solarseg",),
    )
    readable, missing_count = readable_sam_prompt_consensuses(
        [sample],
        allowed,
    )
    missing, missing_crop_count = readable_sam_prompt_consensuses([], allowed)

    assert rejected == []
    assert invalid_count == 1
    assert allowed == [consensus]
    assert allowed_invalid_count == 0
    assert readable == [consensus]
    assert missing_count == 0
    assert missing == []
    assert missing_crop_count == 1
    assert select_segmentation_prompts(
        [consensus],
        candidate_policy="accepted_only",
    ) == [consensus]
