"""Tests for projected boxes and cross-model consensus."""

from dataclasses import replace

from affine import Affine
from shapely.geometry import Point, box

from salabret_pipeline.agreement import (
    cluster_detections,
    cluster_proposals,
    detection_touches_chip_edge,
    geometry_to_pixel_box,
    non_maximum_suppression,
    overlap_metrics,
    pixel_box_to_polygon,
    rank_consensuses,
)
from salabret_pipeline.types import Detection


def _detection(identifier: str, model: str, bounds: tuple[float, ...]) -> Detection:
    return Detection(
        detection_id=identifier,
        sample_id="seed-1",
        chip_id="chip-01",
        building_id="building-1",
        model=model,
        label="solar panel",
        score=0.8,
        bbox_px=bounds,
        geometry=box(*bounds),
        image_width=100,
        image_height=100,
    )


def test_pixel_box_to_polygon_uses_all_four_corners() -> None:
    """A north-up pixel box must retain non-zero projected height and area."""
    transform = Affine(0.25, 0, 100, 0, -0.25, 200)
    polygon = pixel_box_to_polygon((0, 0, 4, 8), transform)
    assert polygon.bounds == (100.0, 198.0, 101.0, 200.0)
    assert polygon.area == 2.0


def test_projected_geometry_converts_back_to_pixels() -> None:
    """A projected prompt must be expressible in the selected chip frame."""
    transform = Affine(0.25, 0, 100, 0, -0.25, 200)
    polygon = pixel_box_to_polygon((8, 12, 24, 36), transform)
    assert geometry_to_pixel_box(polygon, transform, 64, 64) == (8.0, 12.0, 24.0, 36.0)


def test_overlap_metrics_handles_containment() -> None:
    """IoM records containment even when IoU is modest."""
    iou, iom = overlap_metrics(box(0, 0, 10, 10), box(2, 2, 4, 4))
    assert iou == 0.04
    assert iom == 1.0


def test_consensus_requires_different_models() -> None:
    """Overlapping duplicates from one detector count as one model vote."""
    detections = [
        _detection("g-1", "groundingdino", (10, 10, 30, 30)),
        _detection("g-2", "groundingdino", (11, 11, 29, 29)),
        _detection("o-1", "owlv2", (12, 12, 31, 31)),
        _detection("y-1", "yoloworld", (70, 70, 80, 80)),
    ]
    clusters = cluster_detections(detections, min_models=2)
    accepted = [cluster for cluster in clusters if cluster.is_consensus]
    assert len(accepted) == 1
    assert accepted[0].models == ("groundingdino", "owlv2")
    assert set(accepted[0].detection_ids) == {"g-1", "g-2", "o-1"}
    assert accepted[0].result_rank is None
    assert accepted[0].seed_centroid_distance_m is None


def test_consensus_matches_detections_from_overlapping_chips() -> None:
    """Model votes remain compatible when each survives from a different chip."""
    first_transform = Affine(1, 0, 0, 0, -1, 100)
    second_transform = Affine(1, 0, 20, 0, -1, 100)
    geometry = box(40, 40, 50, 50)
    detections = [
        Detection(
            "g-1",
            "seed-1",
            "chip-r01-c01",
            "context-grid",
            "groundingdino",
            "solar panel",
            0.8,
            (40, 50, 50, 60),
            geometry,
            80,
            80,
            transform=first_transform,
        ),
        Detection(
            "o-1",
            "seed-1",
            "chip-r01-c02",
            "context-grid",
            "owlv2",
            "solar panel",
            0.8,
            (20, 50, 30, 60),
            geometry,
            80,
            80,
            transform=second_transform,
        ),
    ]

    accepted = [
        item
        for item in cluster_detections(detections, padding_fraction=0)
        if item.is_consensus
    ]

    assert len(accepted) == 1
    assert accepted[0].chip_id == "chip-r01-c01"
    assert accepted[0].bbox_px == (40.0, 50.0, 50.0, 60.0)


def test_iou_agreement_deduplicates_shifted_centroids() -> None:
    """Strong overlap is sufficient even when broad-box centroids differ."""
    detections = [
        _detection("g-broad", "groundingdino", (0, 0, 40, 20)),
        _detection("o-specific", "owlv2", (0, 0, 20, 20)),
    ]

    accepted = [
        item
        for item in cluster_detections(
            detections,
            max_centroid_distance_m=8,
            padding_fraction=0,
        )
        if item.is_consensus
    ]

    assert len(accepted) == 1
    assert accepted[0].mean_iou == 0.5


def test_moderate_overlap_keeps_distant_installation_parts_separate() -> None:
    """Moderately overlapping parts remain separate when centroids are distant."""
    detections = [
        _detection("g-left", "groundingdino", (0, 0, 20, 10)),
        _detection("o-left", "owlv2", (0, 0, 20, 10)),
        _detection("g-right", "groundingdino", (9, 0, 29, 10)),
        _detection("o-right", "owlv2", (9, 0, 29, 10)),
    ]

    accepted = [
        item
        for item in cluster_detections(
            detections,
            max_centroid_distance_m=8,
            padding_fraction=0,
        )
        if item.is_consensus
    ]

    assert len(accepted) == 2


def test_consensus_ranking_marks_nearest_result_as_primary() -> None:
    """Accepted results remain visible but only the nearest one is primary."""
    detections = [
        _detection("g-near", "groundingdino", (1, 1, 3, 3)),
        _detection("o-near", "owlv2", (1, 1, 3, 3)),
        _detection("g-far", "groundingdino", (20, 20, 22, 22)),
        _detection("o-far", "owlv2", (20, 20, 22, 22)),
    ]
    consensuses = cluster_detections(detections, padding_fraction=0)
    ranked = rank_consensuses(consensuses, {"seed-1": Point(0, 0)})
    accepted = sorted(
        (item for item in ranked if item.is_consensus),
        key=lambda item: item.result_rank or 999,
    )
    assert [item.result_rank for item in accepted] == [1, 2]
    assert accepted[0].is_primary
    assert not accepted[1].is_primary
    assert accepted[0].seed_centroid_distance_m < accepted[1].seed_centroid_distance_m


def test_smallest_interior_detection_is_used_as_sam_prompt() -> None:
    """A broad detector vote must not force SAM to segment the whole roof."""
    detections = [
        _detection("g-broad", "groundingdino", (0, 0, 10, 10)),
        _detection("o-specific", "owlv2", (2, 2, 4, 4)),
    ]
    accepted = [
        item
        for item in cluster_detections(
            detections,
            padding_fraction=0,
            prompt_strategy="smallest_interior_detection",
        )
        if item.is_consensus
    ]
    assert len(accepted) == 1
    assert accepted[0].geometry.equals(box(2, 2, 4, 4))
    assert accepted[0].bbox_px == (2.0, 2.0, 4.0, 4.0)
    assert accepted[0].prompt_detection_id == "o-specific"


def test_prompt_prefers_an_interior_detection_over_a_smaller_edge_box() -> None:
    """A clipped detail must not become the SAM prompt when a full view exists."""
    clipped = Detection(
        "o-clipped",
        "seed-1",
        "chip-left",
        "context-grid",
        "owlv2",
        "solar panel",
        0.9,
        (96, 20, 100, 40),
        box(10, 10, 14, 15),
        100,
        100,
    )
    interior = Detection(
        "g-interior",
        "seed-1",
        "chip-right",
        "context-grid",
        "groundingdino",
        "solar panel",
        0.7,
        (20, 20, 30, 30),
        box(9, 9, 16, 16),
        100,
        100,
    )

    accepted = [
        item
        for item in cluster_detections(
            [clipped, interior],
            padding_fraction=0,
            prompt_strategy="smallest_interior_detection",
        )
        if item.is_consensus
    ]

    assert detection_touches_chip_edge(clipped)
    assert accepted[0].prompt_detection_id == "g-interior"
    assert accepted[0].prompt_touches_chip_edge is False


def test_cross_chip_nms_prefers_an_interior_view() -> None:
    """Cross-chip NMS retains a complete lower-score view of the same object."""
    geometry = box(10, 10, 20, 20)
    clipped = Detection(
        "clipped",
        "seed-1",
        "chip-left",
        "context-grid",
        "owlv2",
        "solar panel",
        0.9,
        (90, 20, 100, 40),
        geometry,
        100,
        100,
    )
    interior = Detection(
        "interior",
        "seed-1",
        "chip-right",
        "context-grid",
        "owlv2",
        "solar panel",
        0.7,
        (20, 20, 40, 40),
        geometry,
        100,
        100,
    )

    assert non_maximum_suppression([clipped, interior]) == [interior]


def test_proposal_support_does_not_merge_rows_through_a_broad_box() -> None:
    """One broad support box must not collapse separate PV row proposals."""
    top = _detection("s-top", "solarseg", (10, 10, 30, 14))
    bottom = _detection("s-bottom", "solarseg", (10, 16, 30, 20))
    detections = [top, bottom]
    detections.extend(
        replace(
            _detection(identifier, "owlv2", (10, 10, 30, 20)),
            appearance={
                "validation_source_detection_id": proposal.detection_id,
                "validation_accepted": True,
            },
        )
        for identifier, proposal in (("o-top", top), ("o-bottom", bottom))
    )

    accepted = [
        item
        for item in cluster_proposals(
            detections,
            proposal_models=("solarseg",),
            support_models=("owlv2",),
            padding_fraction=0,
        )
        if item.is_consensus
    ]

    assert len(accepted) == 2
    assert {item.prompt_detection_id for item in accepted} == {
        "s-top",
        "s-bottom",
    }
    assert all(item.models == ("owlv2", "solarseg") for item in accepted)
    assert {item.geometry.bounds for item in accepted} == {
        (10.0, 10.0, 30.0, 14.0),
        (10.0, 16.0, 30.0, 20.0),
    }


def test_specialized_models_support_each_other_without_merging_proposals() -> None:
    """Independent specialized masks are mutual evidence but stay separate."""
    proposals = cluster_proposals(
        [
            _detection("solar-1", "solarseg", (10, 10, 20, 20)),
            _detection("agademer-1", "agademer", (11, 11, 21, 21)),
        ],
        proposal_models=("solarseg", "agademer"),
        support_models=(),
        padding_fraction=0,
    )

    assert len(proposals) == 2
    assert all(item.is_consensus for item in proposals)
    assert all(item.models == ("agademer", "solarseg") for item in proposals)
    assert {item.prompt_detection_id for item in proposals} == {
        "solar-1",
        "agademer-1",
    }


def test_proposal_without_configured_support_is_not_accepted() -> None:
    """Unrelated detectors cannot validate a proposal through configuration."""
    proposals = cluster_proposals(
        [
            _detection("s-1", "solarseg", (10, 10, 20, 20)),
            _detection("g-1", "groundingdino", (10, 10, 20, 20)),
        ],
        proposal_models=("solarseg",),
        support_models=("owlv2",),
        padding_fraction=0,
    )

    assert len(proposals) == 1
    assert proposals[0].models == ("solarseg",)
    assert proposals[0].is_consensus is False


def test_clear_proposal_is_accepted_without_cross_model_support() -> None:
    """The accepted-only policy retains a clear specialized proposal."""
    proposal = replace(
        _detection("s-clear", "solarseg", (10, 10, 20, 20)),
        score=0.8,
    )

    consensuses = cluster_proposals(
        [proposal],
        proposal_models=("solarseg",),
        clear_proposal_score=0.7,
        padding_fraction=0,
    )

    assert not consensuses[0].is_consensus
    assert consensuses[0].accepted_for_segmentation


def test_rejected_validator_never_counts_as_positive_support() -> None:
    """A model-specific negative label cannot vote through a global union."""
    proposal = _detection("s-1", "solarseg", (10, 10, 20, 20))
    rejected = replace(
        _detection("owl-rejected", "owlv2", (10, 10, 20, 20)),
        label="solar panel array",
        appearance={
            "validation_source_detection_id": proposal.detection_id,
            "validation_accepted": False,
        },
    )

    consensuses = cluster_proposals(
        [proposal, rejected],
        proposal_models=("solarseg",),
        support_models=("owlv2",),
        support_labels=("solar panel array",),
        padding_fraction=0,
    )

    assert consensuses[0].models == ("solarseg",)
    assert not consensuses[0].is_consensus


def test_any_accepting_validator_wins_independently_of_input_order() -> None:
    """Multiple validators aggregate acceptance instead of overwriting it."""
    proposal = replace(
        _detection("s-1", "solarseg", (10, 10, 20, 20)),
        score=0.2,
    )
    rejected = replace(
        _detection("owl-rejected", "owlv2", (10, 10, 20, 20)),
        appearance={
            "validation_source_detection_id": proposal.detection_id,
            "validation_accepted": False,
        },
    )
    accepted = replace(
        _detection("grounding-accepted", "groundingdino", (10, 10, 20, 20)),
        appearance={
            "validation_source_detection_id": proposal.detection_id,
            "validation_accepted": True,
        },
    )

    for validations in ([accepted, rejected], [rejected, accepted]):
        consensus = cluster_proposals(
            [proposal, *validations],
            proposal_models=("solarseg",),
            support_models=("owlv2", "groundingdino"),
            clear_proposal_score=0.7,
            padding_fraction=0,
        )[0]
        assert consensus.accepted_for_segmentation
        assert consensus.models == ("groundingdino", "solarseg")


def test_negative_support_label_does_not_validate_a_proposal() -> None:
    """A matched shadow box is evidence against, not support for, PV."""
    shadow = _detection("o-shadow", "owlv2", (10, 10, 20, 20))
    shadow = replace(shadow, label="building shadow")

    proposals = cluster_proposals(
        [
            _detection("s-1", "solarseg", (10, 10, 20, 20)),
            shadow,
        ],
        proposal_models=("solarseg",),
        support_models=("owlv2",),
        support_labels=("regular rows of photovoltaic panels",),
        padding_fraction=0,
    )

    assert proposals[0].models == ("solarseg",)
    assert proposals[0].is_consensus is False


def test_unlinked_zero_shot_detection_never_supports_a_proposal() -> None:
    """Only proposal-linked contrastive evidence may support a proposal."""
    proposal = _detection("s-1", "solarseg", (10, 10, 20, 20))
    validator = replace(
        _detection("owl-validator", "owlv2", (10, 10, 20, 20)),
        appearance={
            "validation_source_detection_id": proposal.detection_id,
            "validation_accepted": True,
        },
    )
    unlinked = _detection("owl-unlinked", "owlv2", (11, 11, 19, 19))

    specialized = cluster_proposals(
        [proposal, validator, unlinked],
        proposal_models=("solarseg",),
        support_models=("owlv2",),
        support_labels=("solar panel",),
        padding_fraction=0,
    )[0]
    assert specialized.detection_ids == ("owl-validator", "s-1")
    assert specialized.models == ("owlv2", "solarseg")
    assert specialized.prompt_detection_id == proposal.detection_id


def test_clear_score_policy_is_applied_to_each_proposal() -> None:
    """One clear proposal cannot raise a lower-score neighbour above policy."""
    clear = replace(
        _detection("s-clear", "solarseg", (10, 10, 20, 20)),
        score=0.71,
    )
    unclear = replace(
        _detection("s-unclear", "solarseg", (30, 10, 40, 20)),
        score=0.69,
    )
    validations = [
        replace(
            _detection(f"owl-{proposal.detection_id}", "owlv2_crop", bounds),
            label="building shadow",
            appearance={
                "validation_source_detection_id": proposal.detection_id,
                "validation_accepted": False,
            },
        )
        for proposal, bounds in (
            (clear, (10, 10, 20, 20)),
            (unclear, (30, 10, 40, 20)),
        )
    ]

    proposals = cluster_proposals(
        [clear, unclear, *validations],
        proposal_models=("solarseg",),
        support_models=("owlv2_crop",),
        support_labels=("solar panel array",),
        clear_proposal_score=0.70,
        padding_fraction=0,
    )
    decisions = {
        item.prompt_detection_id: item.accepted_for_segmentation
        for item in proposals
    }

    assert decisions == {"s-clear": True, "s-unclear": False}
    assert all(not item.is_consensus for item in proposals)
