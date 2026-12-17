"""Tests for detector device fallback classification."""

from pathlib import Path
import sys
from types import SimpleNamespace
from typing import Any, Callable

import numpy as np
import rasterio
from affine import Affine
from PIL import Image
import pytest
from shapely.geometry import Point, box
from shapely.geometry.base import BaseGeometry

from salabret_pipeline.detectors.device import _is_cuda_failure
from salabret_pipeline.detectors.pixels import _native_mask_geometry
from salabret_pipeline.detectors.torchvision import _semantic_mask_detections
from salabret_pipeline.detectors.transformers import _groundingdino_runner
from salabret_pipeline.models import (
    RawDetection,
    appearance_metrics,
    contrastive_validation_scores,
    group_proposals_for_validation,
    resolve_prompts,
    run_detectors,
    validate_proposal_groups,
)
from salabret_pipeline.grading import (
    proposal_decision,
    review_grade,
    segmentation_quality_flags,
)
from salabret_pipeline.types import Chip, Detection, PreparedSample, Seed


def _detection(
    detection_id: str,
    geometry: BaseGeometry,
    *,
    sample_id: str = "seed-000001",
) -> Detection:
    return Detection(
        detection_id=detection_id,
        sample_id=sample_id,
        chip_id="chip-01",
        building_id="context-grid",
        model="solarseg",
        label="solar-panel",
        score=0.9,
        bbox_px=(0, 0, 10, 10),
        geometry=geometry,
        image_width=100,
        image_height=100,
    )


def test_mixed_precision_error_triggers_cpu_fallback() -> None:
    """GroundingDINO attention dtype errors must be treated as CUDA failures."""
    error = RuntimeError("mat1 and mat2 must have the same dtype, but got Float and Half")
    assert _is_cuda_failure(error)


def test_unrelated_model_error_does_not_trigger_cpu_retry() -> None:
    """Configuration failures should not be hidden behind an unnecessary retry."""
    assert not _is_cuda_failure(ValueError("missing model configuration"))


@pytest.mark.parametrize("legacy", [False, True])
def test_groundingdino_uses_project_cache_for_all_pretrained_loads(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, legacy: bool,
) -> None:
    """An imported model cache must override the old machine's global HF_HOME."""
    calls = []
    expected = tmp_path / "hub" if legacy else tmp_path
    (expected / "models--example--model").mkdir(parents=True)

    class Model:
        def to(self, _device: str) -> "Model":
            return self

        def eval(self) -> "Model":
            return self

    def load(_checkpoint: str, **kwargs: Any) -> Any:
        calls.append(kwargs)
        return Model()

    loader = SimpleNamespace(from_pretrained=load)
    monkeypatch.setitem(sys.modules, "transformers", SimpleNamespace(
        AutoConfig=loader, AutoProcessor=loader,
        AutoModelForZeroShotObjectDetection=loader,
    ))
    _groundingdino_runner({
        "model_name": "example/model", "cache_dir": str(tmp_path), "prompts": [],
    }, "cpu")
    assert len(calls) == 3
    assert all(call["cache_dir"] == str(expected) for call in calls)


def test_resolve_prompts_selects_named_profile() -> None:
    """Prompt experiments must select one profile without merging families."""
    config = {
        "prompts": ["solar panel"],
        "prompt_profiles": {
            "appearance": [" dark rectangular solar panels "],
        },
    }
    assert resolve_prompts(config, "appearance") == [
        "dark rectangular solar panels"
    ]
    assert resolve_prompts(config, None) == ["solar panel"]


def test_resolve_prompts_rejects_unknown_profile() -> None:
    """Typos in experiment profiles must fail before loading model weights."""
    with pytest.raises(ValueError, match="Unknown prompt profile"):
        resolve_prompts({"prompt_profiles": {"baseline": ["solar panel"]}}, "missing")


def test_run_detectors_applies_a_project_prompt_profile(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Project-owned prompts override only the selected named profile."""
    captured: dict[str, Any] = {}

    def fake_runner(
        _name: str,
        config: dict[str, Any],
        _device: str,
        _cache: Path,
    ) -> tuple[Callable[[Image.Image], list[RawDetection]], Callable[[], None]]:
        captured.update(config)
        return lambda _image: [], lambda: None

    monkeypatch.setattr("salabret_pipeline.models._runner_for", fake_runner)

    detections, metadata = run_detectors(
        [],
        ["solarseg"],
        model_cache=tmp_path,
        device="cpu",
        prompt_profile="project",
        prompt_profiles={"project": [" aerial photovoltaic rows "]},
    )

    assert detections == []
    assert metadata["solarseg"]["status"] == "ok"
    assert captured["prompts"] == ["aerial photovoltaic rows"]


def test_run_detectors_reads_only_each_models_own_crops(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Sequential model execution must not fall back to a shared crop set."""
    transform = Affine(1, 0, 0, 0, -1, 8)
    chips: dict[str, Chip] = {}
    for model_name, size, value in (
        ("solarseg", 8, 10),
        ("agademer", 4, 20),
    ):
        path = tmp_path / f"{model_name}.tif"
        with rasterio.open(
            path,
            "w",
            driver="GTiff",
            width=size,
            height=size,
            count=3,
            dtype="uint8",
            crs="EPSG:25831",
            transform=transform,
        ) as destination:
            destination.write(
                np.full((3, size, size), value, dtype=np.uint8)
            )
        chips[model_name] = Chip(
            f"{model_name}-r01-c01",
            "seed-1",
            "context-grid",
            path,
            box(0, 0, size, size),
            transform,
            size,
            size,
            model_name,
        )
    sample = PreparedSample(
        Seed("seed-1", 1, Point(1, 1)),
        tmp_path / "context.tif",
        box(0, 0, 8, 8),
        (),
        tuple(chips.values()),
        chips_by_model={name: (chip,) for name, chip in chips.items()},
    )
    observed: dict[str, list[tuple[int, int]]] = {}

    def fake_runner(
        name: str,
        _config: dict[str, Any],
        _device: str,
        _cache: Path,
    ) -> tuple[Callable[[Image.Image], list[RawDetection]], Callable[[], None]]:
        def infer(image: Image.Image) -> list[RawDetection]:
            observed.setdefault(name, []).append(image.size)
            return [
                RawDetection(
                    (1, 1, image.width - 1, image.height - 1),
                    0.8,
                    "solar panel",
                )
            ]

        return infer, lambda: None

    monkeypatch.setattr("salabret_pipeline.models._runner_for", fake_runner)

    detections, metadata = run_detectors(
        [sample],
        ["agademer", "solarseg"],
        model_cache=tmp_path,
        device="cpu",
        pipeline_config={
            "model_settings": {
                "solarseg": {"clear_proposal_score": 0.85},
            }
        },
    )

    assert observed == {"agademer": [(4, 4)], "solarseg": [(8, 8)]}
    assert len(detections) == 2, metadata
    assert {
        detection.model: detection.appearance["clear_proposal_score"]
        for detection in detections
    } == {"agademer": 0.7, "solarseg": 0.85}


def test_run_detectors_rejects_zero_shot_models(tmp_path: Path) -> None:
    """Zero-shot inference cannot bypass proposal-centred crop generation."""
    with pytest.raises(ValueError, match="proposal-centred crops"):
        run_detectors(
            [],
            ["owlv2"],
            model_cache=tmp_path,
            device="cpu",
        )


def test_run_detectors_rejects_missing_owned_crops(tmp_path: Path) -> None:
    """A specialized model cannot silently consume the legacy shared grid."""
    sample = PreparedSample(
        Seed("seed-1", 1, Point(1, 1)),
        tmp_path / "context.tif",
        box(0, 0, 8, 8),
        (),
        (),
    )

    with pytest.raises(ValueError, match="has no owned crops"):
        run_detectors(
            [sample],
            ["solarseg"],
            model_cache=tmp_path,
            device="cpu",
        )


def test_grouped_crop_validation_dispatches_the_configured_zero_shot_model(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GroundingDINO and YOLO-World can occupy the same validator contract."""
    context_path = tmp_path / "context.tif"
    transform = Affine(1, 0, 0, 0, -1, 20)
    with rasterio.open(
        context_path,
        "w",
        driver="GTiff",
        width=20,
        height=20,
        count=3,
        dtype="uint8",
        crs="EPSG:25831",
        transform=transform,
    ) as destination:
        destination.write(np.zeros((3, 20, 20), dtype=np.uint8))
    sample = PreparedSample(
        seed=Seed("seed-000001", 1, Point(3, 16)),
        context_path=context_path,
        context_geometry=box(0, 0, 20, 20),
        buildings=(),
        chips=(),
    )
    proposal = _detection("solarseg-1", box(2, 15, 5, 18))
    captured: dict[str, object] = {}

    def fake_runner(
        name: str,
        _config: dict[str, Any],
        _device: str,
        _cache: Path,
    ) -> tuple[Callable[[Image.Image], list[RawDetection]], Callable[[], None]]:
        captured["name"] = name
        return (
            lambda _image: [
                RawDetection((2, 2, 5, 5), 0.8, "solar panel array"),
                RawDetection((2, 2, 5, 5), 0.7, "solar panel array"),
                RawDetection((10, 10, 14, 14), 0.9, "roof shadow"),
            ],
            lambda: None,
        )

    monkeypatch.setattr("salabret_pipeline.detectors.validation._runner_for", fake_runner)

    samples = [sample]
    validations, metadata = validate_proposal_groups(
        samples,
        [proposal],
        config={
            "proposal_model": "solarseg",
            "model": "groundingdino",
            "output_model": "groundingdino_crop",
            "positive_labels": ["solar panel array"],
            "negative_labels": ["roof shadow"],
            "score_threshold": 0.01,
            "minimum_positive_score": 0.02,
            "minimum_positive_negative_ratio": 0.65,
            "minimum_proposal_iom": 0.25,
            "max_gap_m": 2,
            "crop_padding_px": 0,
        },
        model_cache=tmp_path,
        device="cpu",
    )

    assert captured["name"] == "groundingdino"
    assert metadata["validator_model"] == "groundingdino"
    assert validations[0].model == "groundingdino_crop"
    assert validations[0].appearance["validation_accepted"] is True
    assert validations[0].appearance["crop_strategy"] == "proposal_centered"
    assert validations[0].appearance["crop_bounds"] == [0.0, 0.0, 20.0, 20.0]
    assert len(validations) == 1
    evidence = validations[0]
    assert evidence.appearance["validation_source_detection_id"] == (
        proposal.detection_id
    )
    assert evidence.appearance["validation_positive_score"] == 0.8
    assert evidence.appearance["validation_context_negative_score"] == 0.9
    assert evidence.appearance["validation_context_negative_label"] == (
        "roof shadow"
    )
    assert not any(key.startswith("zero_shot_prompt") for key in metadata)
    assert samples[0].chips == ()
    assert "groundingdino" not in samples[0].chips_by_model


def test_appearance_metrics_flags_a_bright_neutral_surface() -> None:
    """A white candidate brighter than its surroundings should be marked."""
    pixels = np.full((20, 20, 3), 100, dtype=np.uint8)
    pixels[5:15, 5:15] = 240
    metrics = appearance_metrics(
        Image.fromarray(pixels),
        (5, 5, 15, 15),
        {
            "light_luminance_threshold": 80,
            "light_fraction_warning": 0.6,
            "low_saturation_warning": 0.25,
        },
    )
    assert metrics["light_surface_flag"] is True
    assert metrics["light_pixel_fraction"] == 1.0
    assert metrics["local_luminance_contrast"] < 0
    assert sum(metrics["luminance_histogram"]) == pytest.approx(1.0)


def test_appearance_metrics_keeps_a_dark_blue_surface() -> None:
    """A dark saturated candidate must not be rejected as a white surface."""
    pixels = np.full((20, 20, 3), 180, dtype=np.uint8)
    pixels[5:15, 5:15] = (20, 45, 75)
    metrics = appearance_metrics(Image.fromarray(pixels), (5, 5, 15, 15), {})
    assert metrics["light_surface_flag"] is False
    assert metrics["dark_pixel_fraction"] == 1.0
    assert metrics["local_luminance_contrast"] > 0


def test_native_mask_geometry_uses_the_chip_transform() -> None:
    """A native detector mask must preserve source pixels and map coordinates."""
    mask = np.zeros((4, 4), dtype=bool)
    mask[1:3, 1:3] = True

    geometry, normalized = _native_mask_geometry(
        mask,
        transform=Affine(0.25, 0, 100, 0, -0.25, 200),
        width=4,
        height=4,
    )

    assert normalized.shape == (4, 4)
    assert geometry is not None
    assert geometry.bounds == (100.25, 199.25, 100.75, 199.75)
    assert geometry.area == pytest.approx(0.25)


def test_semantic_mask_detections_separate_and_filter_components() -> None:
    """DeepPVMapper masks become bounded native components for review."""
    probability = np.zeros((8, 10), dtype=np.float32)
    probability[1:3, 2:5] = 0.8
    probability[5:7, 7:9] = 0.6
    probability[0, 9] = 0.99

    detections = _semantic_mask_detections(
        probability,
        threshold=0.5,
        minimum_component_pixels=2,
        max_detections=10,
    )

    assert [item.bbox for item in detections] == [
        (2.0, 1.0, 5.0, 3.0),
        (7.0, 5.0, 9.0, 7.0),
    ]
    assert detections[0].score == pytest.approx(0.8)
    assert detections[0].mask is not None
    assert detections[0].mask.sum() == 6


def test_proposal_validation_groups_nearby_parts_transitively() -> None:
    """Adjacent panel rows should be classified as one visual pattern."""
    detections = [
        _detection("d1", box(0, 0, 1, 1)),
        _detection("d2", box(2, 0, 3, 1)),
        _detection("d3", box(4, 0, 5, 1)),
        _detection("d4", box(0, 0, 1, 1), sample_id="seed-000002"),
    ]

    groups = group_proposals_for_validation(detections, max_gap_m=1.0)

    assert [[item.detection_id for item in group] for group in groups] == [
        ["d1", "d2", "d3"],
        ["d4"],
    ]


def test_contrastive_validation_accepts_a_positive_group_with_margin() -> None:
    """A grouped array may pass when its PV score is close to a shadow score."""
    scores = contrastive_validation_scores(
        [
            RawDetection((0, 0, 10, 10), 0.075, "solar panel array"),
            RawDetection((0, 0, 10, 10), 0.108, "building shadow"),
        ],
        positive_labels=("solar panel array",),
        minimum_positive_score=0.02,
        minimum_positive_negative_ratio=0.65,
    )

    assert scores["accepted"] is True
    assert scores["acceptance_rule"] == "contrastive"
    assert scores["positive_negative_ratio"] == pytest.approx(0.075 / 0.108)
    assert scores["positive_label"] == "solar panel array"


def test_contrastive_validation_rejects_a_shadow_without_pv_pattern() -> None:
    """A strong confuser with no PV-pattern response must not support a proposal."""
    scores = contrastive_validation_scores(
        [RawDetection((0, 0, 10, 10), 0.12, "building shadow")],
        positive_labels=("solar panel array",),
        minimum_positive_score=0.02,
        minimum_positive_negative_ratio=0.65,
    )

    assert scores["accepted"] is False
    assert scores["positive_score"] == 0.0
    assert scores["negative_label"] == "building shadow"


def test_clear_proposal_is_orange_when_owlv2_rejects_it() -> None:
    """OWLv2 cannot veto a clear SolarSeg proposal."""
    decision = proposal_decision(
        0.70,
        {"validation_accepted": False},
        clear_proposal_score=0.70,
    )

    assert decision == (True, "orange", "clear_proposal")


def test_owlv2_decides_when_solarseg_is_below_the_clear_threshold() -> None:
    """Only low-confidence output from both models receives a red grade."""
    accepted = proposal_decision(
        0.699,
        {"validation_accepted": True},
        clear_proposal_score=0.70,
    )
    low_confidence = proposal_decision(
        0.699,
        {
            "validation_accepted": False,
            "validation_positive_score": 0.019,
            "validation_minimum_positive_score": 0.02,
        },
        clear_proposal_score=0.70,
    )
    disagreement = proposal_decision(
        0.699,
        {
            "validation_accepted": False,
            "validation_positive_score": 0.08,
            "validation_minimum_positive_score": 0.02,
        },
        clear_proposal_score=0.70,
    )

    assert accepted == (True, "green", "contrastive_validation")
    assert low_confidence == (False, "red", "dual_low_confidence")
    assert disagreement == (False, "orange", "model_disagreement")


def test_review_grade_exposes_validator_and_sam_geometry_disagreement() -> None:
    """Existence consensus must not hide a suspicious review geometry."""
    flags = segmentation_quality_flags(
        segmenter="sam2",
        prompt_overlap_fraction=0.71,
        mask_to_prompt_area_ratio=1.31,
    )

    assert flags == ("low_prompt_overlap", "mask_exceeds_prompt")
    assert review_grade(
        "green",
        validator_rejected=False,
        quality_flags=flags,
    ) == "orange"
    assert review_grade(
        "green",
        validator_rejected=True,
        quality_flags=(),
    ) == "orange"
    assert review_grade(
        "red",
        validator_rejected=False,
        quality_flags=(),
    ) == "red"
    assert segmentation_quality_flags(
        segmenter="solarseg_native",
        prompt_overlap_fraction=0.1,
        mask_to_prompt_area_ratio=2.0,
    ) == ()


def test_contrastive_validation_separates_crop_context_from_the_proposal() -> None:
    """An external crop confuser is reported but cannot veto a PV proposal."""
    scores = contrastive_validation_scores(
        [
            RawDetection((1, 1, 9, 9), 0.08, "solar panel array"),
            RawDetection((20, 20, 30, 30), 0.40, "building shadow"),
        ],
        positive_labels=("solar panel array",),
        minimum_positive_score=0.02,
        minimum_positive_negative_ratio=0.65,
        proposal_boxes=((0, 0, 10, 10),),
        minimum_proposal_iom=0.25,
    )

    assert scores["accepted"] is True
    assert scores["negative_score"] == 0.0
    assert scores["context_negative_score"] == 0.40
    assert scores["context_negative_label"] == "building shadow"


def test_contrastive_validation_keeps_a_covering_confuser_on_proposal() -> None:
    """A broad detection covering the proposal remains part of its contrast."""
    scores = contrastive_validation_scores(
        [
            RawDetection((1, 1, 9, 9), 0.03, "solar panel array"),
            RawDetection((-5, -5, 15, 15), 0.12, "air conditioning equipment"),
        ],
        positive_labels=("solar panel array",),
        minimum_positive_score=0.02,
        minimum_positive_negative_ratio=0.65,
        proposal_boxes=((0, 0, 10, 10),),
        minimum_proposal_iom=0.25,
    )

    assert scores["accepted"] is False
    assert scores["negative_score"] == 0.12
    assert scores["context_negative_score"] == 0.0
