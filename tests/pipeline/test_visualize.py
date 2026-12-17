"""Structural test for the static visual QA renderer."""

from dataclasses import replace
from pathlib import Path
from typing import Any

import matplotlib.pyplot as plt
import pytest
import rasterio
import yaml
from affine import Affine
from matplotlib.axes import Axes
from matplotlib.collections import PathCollection
from matplotlib.colors import to_hex
from PIL import Image
from shapely.geometry import Point, box

from salabret_pipeline.types import (
    Building,
    Chip,
    Consensus,
    Detection,
    PreparedSample,
    Seed,
    Segmentation,
)
from salabret_pipeline.qa.annotations import _bbox_overlap_area, _display_bbox, _place_callout
from salabret_pipeline.qa.map_layers import _base_axis, _chip_display_geometry, _draw_inputs
from salabret_pipeline.qa.evidence import (
    _consensus_grade,
    _proposal_mask_entries,
    _validation_callout_text,
    _validation_index,
    _validation_rule_note,
)
from salabret_pipeline.visualize import (
    CHIP_COLORS,
    render_case,
    render_final_panel,
    render_gallery,
)


def _fixture(tmp_path: Path):
    import numpy as np

    raster_path = tmp_path / "context.tif"
    transform = Affine(0.25, 0, 100, 0, -0.25, 116)
    data = np.zeros((3, 64, 64), dtype=np.uint8)
    data[0] = np.arange(64, dtype=np.uint8)[None, :] * 3
    data[1] = 90
    data[2] = np.arange(64, dtype=np.uint8)[:, None] * 3
    with rasterio.open(
        raster_path,
        "w",
        driver="GTiff",
        width=64,
        height=64,
        count=3,
        dtype="uint8",
        crs="EPSG:25831",
        transform=transform,
    ) as destination:
        destination.write(data)
    seed = Seed("seed-000001", 1, Point(108, 108))
    building = Building("building-1", box(104, 104, 112, 112), 0.0, True)
    chip = Chip(
        "chip-01",
        seed.sample_id,
        building.building_id,
        raster_path,
        box(102, 102, 114, 114),
        transform,
        64,
        64,
    )
    sample = PreparedSample(seed, raster_path, box(100, 100, 116, 116), (building,), (chip,))
    detection = Detection(
        "groundingdino-seed-000001-chip-01-d001",
        seed.sample_id,
        chip.chip_id,
        building.building_id,
        "groundingdino",
        "solar panel",
        0.87,
        (24, 24, 40, 36),
        box(106, 107, 110, 110),
        64,
        64,
        1.0,
    )
    consensus = Consensus(
        "seed-000001-chip-01-c001",
        seed.sample_id,
        chip.chip_id,
        building.building_id,
        (detection.detection_id, "owlv2-seed-000001-chip-01-d001"),
        ("groundingdino", "owlv2"),
        (23, 23, 41, 37),
        box(105.8, 106.8, 110.2, 110.2),
        0.65,
        0.8,
        True,
    )
    mask = Segmentation(
        f"{consensus.consensus_id}-sam2",
        consensus.consensus_id,
        seed.sample_id,
        chip.chip_id,
        building.building_id,
        box(106.2, 107.2, 109.8, 109.8),
        9.36,
    )
    return sample, [detection], [consensus], [mask]


def test_renderer_creates_editable_svg_preview_and_gallery(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The renderer creates vector cases and a navigable offline gallery."""
    sample, detections, consensuses, masks = _fixture(tmp_path)
    detections.append(
        replace(
            detections[0],
            detection_id="owlv2-seed-000001-chip-01-d001",
            model="owlv2_crop",
            label="solar panel array",
            appearance={
                "validation_accepted": True,
                "validation_positive_label": "solar panel array",
                "validation_negative_label": "building shadow",
                "validation_positive_score": 0.12,
                "validation_negative_score": 0.08,
                "validation_positive_negative_ratio": 1.5,
                "validation_group": "seed-000001-validation-001",
            },
        )
    )
    validation_config = {
        "model": "owlv2",
        "proposal_model": "solarseg",
        "minimum_positive_score": 0.02,
        "minimum_positive_negative_ratio": 0.65,
        "minimum_proposal_iom": 0.25,
        "clear_proposal_score": 0.70,
    }
    scatter_panels: list[str] = []
    original_scatter = Axes.scatter

    def record_scatter(
        axis: Axes,
        *args: Any,
        **kwargs: Any,
    ) -> PathCollection:
        scatter_panels.append(axis.get_title())
        return original_scatter(axis, *args, **kwargs)

    monkeypatch.setattr(Axes, "scatter", record_scatter)
    imagery = {
        "provider": "ICGC",
        "product": "Ortofoto Territorial de Catalunya",
        "year": 2024,
        "layer": "ortofoto_25cm_color_2024",
    }
    svg_path = tmp_path / "single.svg"
    preview_path = tmp_path / "single.png"
    render_case(
        sample,
        detections,
        consensuses,
        masks,
        svg_path,
        preview_path=preview_path,
        imagery_config=imagery,
        model_names=("groundingdino", "owlv2_crop"),
        proposal_validation_config=validation_config,
        dpi=72,
    )
    assert svg_path.exists()
    svg = svg_path.read_text(encoding="utf-8")
    assert "<text" in svg
    assert "ICGC" in svg
    assert "score" in svg
    assert "Territorial Orthophoto" in svg
    assert "Catalonia" in svg
    assert "2024" in svg
    assert "Chip boundaries are offset for display only" in svg
    assert "ANALYSIS SUMMARY" in svg
    assert svg.count("red only when SolarSeg") == 1
    assert "Chip index | sampling reference (display offset)" in svg
    assert "GREEN" in svg
    assert "PASS" not in svg
    assert "FAIL" not in svg
    assert "#f8faf7" in svg.lower()
    assert "#e3f0eb" in svg.lower()
    assert "CONTEXT COVERAGE" in svg
    assert svg.count(">Northing (m)</text>") == 3
    assert svg.count(">Easting (m)</text>") == 3
    assert svg.lower().count("#b47736") == 1  # seed marker only on the source panel
    assert "#005a70" not in svg.lower()
    assert "Entrades del model" not in svg
    assert preview_path.exists()
    with Image.open(preview_path) as image:
        assert image.width > 1000
        assert image.height > 500
        assert image.convert("RGB").getpixel((0, 0)) == (255, 255, 255)

    index = render_gallery(
        tmp_path / "qa",
        [sample],
        detections,
        consensuses,
        masks,
        max_cases=1,
        dpi=72,
        imagery_config=imagery,
        proposal_validation_config=validation_config,
    )
    assert index.exists()
    content = index.read_text(encoding="utf-8")
    assert "seed-000001" in content
    assert "cases/seed-000001/summary.svg" in content
    assert "cases/seed-000001/summary.png" in content
    assert 'src="cases/seed-000001/final.svg"' in content
    assert "data-open-case" in content
    assert "data-case-step" in content
    assert "zoom-in" in content
    assert 'id="zoom-width"' in content
    assert 'id="zoom-fit"' in content
    assert 'class="viewer-stage" id="viewer-stage"' in content
    assert 'aria-label="Fit whole case to viewport"' in content
    assert "viewerImage.style.width" in content
    assert "viewerImage.naturalHeight" in content
    assert "metrics.usableHeight" in content
    assert "@media (max-width: 760px)" in content
    assert '<html lang="en">' in content
    assert "ICGC · Territorial Orthophoto of Catalonia · 2024" in content
    assert "Photovoltaic case gallery" in content
    assert '<details class="card-details">' in content
    assert "<summary><span>Case 01 · FID 1</span><span>Details</span>" in content
    assert content.count('data-open-case="0"') == 1
    assert "Full composition" in content
    assert "1 green · 0 orange · 0 red" in content
    assert "1 proposal mask" in content
    assert "1 installation candidate" in content
    assert "<strong>1</strong><span>case available</span>" in content
    assert "Ortofoto analitzada" not in content
    assert "Ampliar cas" not in content
    assert (tmp_path / "qa" / "cases" / "seed-000001" / "summary.svg").exists()
    assert (tmp_path / "qa" / "cases" / "seed-000001" / "summary.png").exists()
    assert (tmp_path / "qa" / "cases" / "seed-000001" / "final.svg").exists()
    final_svg = (
        tmp_path / "qa" / "cases" / "seed-000001" / "final.svg"
    ).read_text(encoding="utf-8")
    assert "#b47736" not in final_svg.lower()
    assert "#edb353" in final_svg.lower()  # mask interior; confidence remains on outline and label
    assert "#2e7d32" in final_svg.lower()
    metadata = yaml.safe_load(
        (
            tmp_path / "qa" / "cases" / "seed-000001" / "metadata.yaml"
        ).read_text(encoding="utf-8")
    )
    assert metadata["orthophoto"] == imagery
    assert metadata["composition"]["svg"] == "summary.svg"
    assert metadata["composition"]["card_svg"] == "final.svg"
    assert metadata["composition"]["language"] == "en"
    assert metadata["composition"]["layout"] == "3x2"
    assert metadata["composition"]["chip_guide_width_ratio"] == 0.8
    assert metadata["chips"] == [
        {
            "chip_id": "chip-01",
            "width_m": 12.0,
            "height_m": 12.0,
            "width_px": 64,
            "height_px": 64,
        }
    ]
    assert metadata["chip_layout"] == "1 square chip, 12×12 m · 64×64 px"
    assert metadata["consensus_grade_counts"] == {
        "green": 1,
        "orange": 0,
        "red": 0,
    }
    assert "chip-01: 12×12 m · 64×64 px" in content
    assert (
        metadata["composition"]["photointerpreted_point_panel"]
        == "chip_index"
    )
    assert scatter_panels == [
        "Chip index | sampling reference (display offset)",
        "Chip index | sampling reference (display offset)",
    ]


def test_gallery_renders_five_model_panels_with_dynamic_layout(
    tmp_path: Path,
) -> None:
    """Larger model sets use a compact grid and remain complete in metadata."""
    sample, base_detections, consensuses, masks = _fixture(tmp_path)
    models = (
        "solarseg",
        "owlv2_crop",
        "groundingdino_crop",
        "yoloworld_crop",
        "groundingdino",
    )
    detections = [
        replace(
            base_detections[0],
            detection_id=f"{model}-seed-000001-chip-01-d001",
            model=model,
        )
        for model in models
    ]

    render_gallery(
        tmp_path / "qa-five-models",
        [sample],
        detections,
        consensuses,
        masks,
        max_cases=1,
        dpi=36,
        model_names=models,
    )

    case_dir = tmp_path / "qa-five-models" / "cases" / sample.sample_id
    metadata = yaml.safe_load(
        (case_dir / "metadata.yaml").read_text(encoding="utf-8")
    )
    assert metadata["composition"]["layout"] == "4x3"
    assert metadata["composition"]["columns"] == 4
    assert metadata["composition"]["rows"] == 3
    assert metadata["composition"]["map_columns"] == 3
    assert metadata["models_displayed"] == list(models)

    svg = (case_dir / "summary.svg").read_text(encoding="utf-8")
    assert all(
        label in svg
        for label in (
            "SolarSeg | 1 detection",
            "OWLv2 group validation | 1 detection",
            "GroundingDINO group validation | 1 detection",
            "YOLO-World group validation | 1 detection",
            "GroundingDINO | 1 detection",
        )
    )


def test_base_axis_can_hide_northing_labels_but_keep_tick_marks() -> None:
    """Third-column maps retain Y ticks without repeating northing labels."""
    import numpy as np

    figure, axis = plt.subplots()
    _base_axis(
        axis,
        np.zeros((8, 8, 3), dtype=np.uint8),
        (0.0, 0.0, 8.0, 8.0),
        "Tick-only northing",
        show_northing=False,
    )
    figure.canvas.draw()

    assert axis.get_ylabel() == ""
    assert not any(label.get_visible() for label in axis.get_yticklabels())
    assert any(line.get_visible() for line in axis.yaxis.get_ticklines())
    assert axis.spines["left"].get_visible()
    plt.close(figure)


def test_final_panel_shows_green_orange_and_red_native_masks(
    tmp_path: Path,
) -> None:
    """The review panel retains all native proposals regardless of grade."""
    sample, base_detections, _, _ = _fixture(tmp_path)
    proposals = [
        replace(
            base_detections[0],
            detection_id=f"solar-{grade}",
            model="solarseg",
            score=score,
            geometry=geometry,
            native_geometry=geometry.buffer(-0.05),
            appearance={"nms_kept": True},
        )
        for grade, score, geometry in (
            ("green", 0.60, box(103, 103, 105, 105)),
            ("orange", 0.80, box(106, 106, 108, 108)),
            ("red", 0.60, box(110, 110, 112, 112)),
        )
    ]
    validations = [
        replace(
            proposal,
            detection_id=f"owl-{proposal.detection_id}",
            model="owlv2_crop",
            native_geometry=None,
            appearance={
                "validation_source_detection_id": proposal.detection_id,
                "validation_accepted": grade == "green",
            },
        )
        for proposal, grade in zip(proposals, ("green", "orange", "red"))
    ]
    consensuses = [
        Consensus(
            consensus_id=f"proposal-{index:03d}",
            sample_id=sample.seed.sample_id,
            chip_id=proposal.chip_id,
            building_id=proposal.building_id,
            detection_ids=(proposal.detection_id,),
            models=("solarseg",),
            bbox_px=proposal.bbox_px,
            geometry=proposal.geometry,
            mean_iou=0.0,
            max_iom=0.0,
            is_consensus=False,
            automatic_accepted=grade != "red",
            prompt_strategy="proposal_detection",
            prompt_detection_id=proposal.detection_id,
        )
        for index, (proposal, grade) in enumerate(
            zip(proposals, ("green", "orange", "red")),
            start=1,
        )
    ]
    output = tmp_path / "graded-final.svg"
    validation_by_source = {
        str(item.appearance["validation_source_detection_id"]): item
        for item in validations
    }
    proposal_by_id = {item.detection_id: item for item in proposals}
    grades = {
        item.consensus_id: _consensus_grade(
            item,
            validation_by_source,
            proposal_by_id,
            0.70,
        )
        for item in consensuses
    }
    entries = _proposal_mask_entries(
        consensuses,
        [*proposals, *validations],
        [],
        grades,
    )

    assert {
        entry[0].prompt_detection_id: (entry[1], entry[5]) for entry in entries
    } == {
        proposal.detection_id: (proposal.native_geometry, grade)
        for proposal, grade in zip(proposals, ("green", "orange", "red"))
    }

    render_final_panel(
        sample,
        [*proposals, *validations],
        consensuses,
        [],
        output,
        dpi=72,
        proposal_validation_config={"clear_proposal_score": 0.70},
    )

    svg = output.read_text(encoding="utf-8").lower()
    assert "3 proposal masks for review" in svg
    assert "#2e7d32" in svg
    assert "#e69f00" in svg
    assert "#c62828" in svg


def test_validation_index_prefers_any_acceptance_deterministically() -> None:
    """One accepting validator cannot be hidden by another model's rejection."""
    proposal = Detection(
        "solar-1",
        "seed-1",
        "solar-chip",
        "context-grid",
        "solarseg",
        "solar panel",
        0.2,
        (0, 0, 4, 4),
        box(0, 0, 4, 4),
        10,
        10,
    )
    rejected = replace(
        proposal,
        detection_id="owl-rejected",
        model="owlv2",
        appearance={
            "validation_source_detection_id": proposal.detection_id,
            "validation_accepted": False,
        },
    )
    accepted = replace(
        proposal,
        detection_id="grounding-accepted",
        model="groundingdino",
        appearance={
            "validation_source_detection_id": proposal.detection_id,
            "validation_accepted": True,
        },
    )
    specialized_consensus = Consensus(
        "consensus-1",
        "seed-1",
        "solar-chip",
        "context-grid",
        ("solar-1", "agademer-1"),
        ("agademer", "solarseg"),
        (0, 0, 4, 4),
        proposal.geometry,
        1.0,
        1.0,
        True,
        prompt_detection_id="solar-1",
    )

    index = _validation_index([accepted, rejected])

    assert index[proposal.detection_id].detection_id == "grounding-accepted"
    assert (
        _consensus_grade(
            specialized_consensus,
            {},
            {proposal.detection_id: proposal},
            0.7,
        )
        == "green"
    )


def test_dense_callouts_do_not_overlap_or_leave_the_axis() -> None:
    """Dense candidates stay local and avoid labels and detection boxes."""
    figure, axis = plt.subplots(figsize=(6, 6), dpi=100)
    axis.set_xlim(0, 100)
    axis.set_ylim(0, 100)
    geometries = [box(48 + index, 48, 49 + index, 50) for index in range(7)]
    occupied = []

    for index, geometry in enumerate(geometries):
        _place_callout(
            axis,
            geometry,
            f"P{index + 1:03d} · 2/2 models\nIoU 1.00 · IoM 1.00\nproposta especialitzada",
            color="#6F2DBD",
            occupied=occupied,
            avoid_geometries=geometries,
        )

    renderer = figure.canvas.get_renderer()
    axis_box = axis.get_window_extent(renderer)
    assert len(occupied) == len(geometries)
    assert all(axis_box.contains(*bbox.get_points()[0]) for bbox in occupied)
    assert all(axis_box.contains(*bbox.get_points()[1]) for bbox in occupied)
    assert all(
        _bbox_overlap_area(first, second) == 0
        for index, first in enumerate(occupied)
        for second in occupied[index + 1 :]
    )
    detection_boxes = [_display_bbox(axis, geometry) for geometry in geometries]
    assert all(
        _bbox_overlap_area(label, detection_box) == 0
        for label in occupied
        for detection_box in detection_boxes
    )
    plt.close(figure)


def test_chip_display_offsets_separate_boundaries_inside_context() -> None:
    """Guide offsets are unique, small, and never alter source chip geometry."""
    context = box(0, 0, 128, 128)
    chips = (
        box(0, 48, 80, 128),
        box(48, 48, 128, 128),
        box(0, 0, 80, 80),
        box(48, 0, 128, 80),
    )
    displayed = [
        _chip_display_geometry(
            geometry,
            context,
            index=index,
            chip_count=len(chips),
            offset_m=0.8,
        )
        for index, geometry in enumerate(chips)
    ]

    assert all(context.covers(geometry) for geometry in displayed)
    assert len({round(geometry.bounds[0], 3) for geometry in displayed}) == 4
    assert len({round(geometry.bounds[1], 3) for geometry in displayed}) == 4
    assert chips[0].bounds == (0.0, 48.0, 80.0, 128.0)


def test_chip_labels_use_their_outline_colors(tmp_path: Path) -> None:
    """Every chip label uses the same color as its corresponding boundary."""
    sample, _, _, _ = _fixture(tmp_path)
    chip_geometries = (
        box(100, 108, 108, 116),
        box(108, 108, 116, 116),
        box(100, 100, 108, 108),
        box(108, 100, 116, 108),
    )
    chip_ids = (
        "chip-r01-c01",
        "chip-r01-c02",
        "chip-r02-c01",
        "chip-r02-c02",
    )
    chips = tuple(
        replace(sample.chips[0], chip_id=chip_id, geometry=geometry)
        for chip_id, geometry in zip(chip_ids, chip_geometries)
    )
    guide_sample = replace(sample, chips=chips)
    figure, axis = plt.subplots(figsize=(5, 5), dpi=100)
    axis.set_xlim(100, 116)
    axis.set_ylim(100, 116)

    _draw_inputs(axis, guide_sample, display_offset_m=0.2)

    labels = [text for text in axis.texts if text.get_text().startswith("R")]
    assert [text.get_color() for text in labels] == list(CHIP_COLORS)
    assert [
        to_hex(text.get_bbox_patch().get_edgecolor()) for text in labels
    ] == [color.lower() for color in CHIP_COLORS]
    plt.close(figure)


def test_owlv2_callout_compacts_scores_and_separates_the_rule(tmp_path: Path) -> None:
    """Group labels stay short and the shared rule is formatted separately."""
    _, detections, _, _ = _fixture(tmp_path)
    validation = replace(
        detections[0],
        model="owlv2_crop",
        label="solar panel array",
        score=0.0752,
        appearance={
            "validation_accepted": True,
            "validation_positive_label": "solar panel array",
            "validation_negative_label": "skylight",
            "validation_positive_score": 0.0752,
            "validation_negative_score": 0.108,
            "validation_positive_negative_ratio": 0.698,
        },
    )

    label = _validation_callout_text(
        1,
        [validation],
        {
            "minimum_positive_score": 0.02,
            "minimum_positive_negative_ratio": 0.65,
        },
    )

    assert label == "G01 · GREEN · 1 prop\ntarget 0.08 | skylight 0.11 | r 0.70"
    assert "rule" not in label.lower()

    spatial_validation = replace(
        validation,
        appearance={
            **validation.appearance,
            "validation_context_positive_label": None,
            "validation_context_negative_label": "building shadow",
            "validation_context_positive_score": 0.0,
            "validation_context_negative_score": 0.04,
            "validation_minimum_proposal_iom": 0.25,
        },
    )
    assert _validation_callout_text(
        1,
        [spatial_validation],
        {"score_threshold": 0.01},
    ) == (
        "G01 · GREEN · 1 prop\n"
        "on prop: target 0.08 | skylight 0.11 | r 0.70\n"
        "context: target <0.01 | building sh. 0.04"
    )

    note = _validation_rule_note(
        {
            "model": "owlv2",
            "proposal_model": "solarseg",
            "minimum_positive_score": 0.02,
            "minimum_positive_negative_ratio": 0.65,
            "minimum_proposal_iom": 0.25,
            "clear_proposal_score": 0.70,
        }
    )
    assert note == (
        "Policy: green when OWLv2 accepts on proposal (IoM ≥ 0.25, "
        "target ≥ 0.02, target/confuser ≥ 0.65) | red only when SolarSeg < 0.70 "
        "and OWLv2 target < 0.02 | otherwise orange"
    )

    rejected = replace(
        validation,
        label="building shadow",
        score=0.10,
        appearance={
            **validation.appearance,
            "validation_accepted": False,
            "validation_positive_label": None,
            "validation_negative_label": "building shadow",
            "validation_positive_score": 0.0,
            "validation_negative_score": 0.10,
            "validation_positive_negative_ratio": 0.0,
        },
    )
    rejected_label = _validation_callout_text(
        2,
        [rejected],
        {
            "score_threshold": 0.01,
            "minimum_positive_score": 0.02,
            "minimum_positive_negative_ratio": 0.65,
        },
    )
    assert rejected_label == (
        "G02 · ORANGE · 1 prop\ntarget <0.01 | building sh. 0.10 | r 0.00"
    )
