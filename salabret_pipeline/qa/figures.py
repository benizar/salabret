"""Render one georeferenced QA case or final panel."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable
import matplotlib.pyplot as plt
from matplotlib.axes import Axes
from matplotlib.transforms import Bbox
from shapely.ops import unary_union
from ..grading import CONSENSUS_GRADE_COLORS
from ..types import Consensus, Detection, PreparedSample, Segmentation

from .annotations import _place_callout
from .evidence import (
    _case_grid_dimensions,
    _consensus_grade,
    _count_label,
    _detection_color,
    _display_models,
    _priority_prefix,
    _proposal_mask_entries,
    _proposal_mask_panel_title,
    _validation_callout_text,
    _validation_index,
    _validation_panel_config,
    _validation_rule_note,
)
from .map_layers import _base_axis, _context_rgb, _draw_inputs, _draw_scale, _fill, _outline
from .panels import _draw_proposal_mask_results, _draw_summary_parameters
from .style import (
    DEFAULT_CHIP_GUIDE_WIDTH_RATIO,
    DETECTION_LABELS,
    MAX_PANEL_CALLOUTS,
    MODEL_LABELS,
    SUMMARY_COLUMN_WSPACE,
)


def render_case(
    sample: PreparedSample,
    detections: list[Detection],
    consensuses: list[Consensus],
    segmentations: list[Segmentation],
    output_path: Path,
    *,
    dpi: int = 160,
    chip_config: dict[str, Any] | None = None,
    model_names: Iterable[str] | None = None,
    imagery_config: dict[str, Any] | None = None,
    proposal_validation_config: dict[str, Any] | None = None,
    chip_guide_width_ratio: float = DEFAULT_CHIP_GUIDE_WIDTH_RATIO,
    chip_display_offset_m: float = 0.8,
    preview_path: Path | None = None,
) -> None:
    """Render one editable case composition and an optional raster preview."""
    image, bounds = _context_rgb(sample)
    sample_detections = [
        item for item in detections if item.sample_id == sample.sample_id
    ]
    sample_consensus = [
        item for item in consensuses if item.sample_id == sample.sample_id
    ]
    sample_masks = [
        item for item in segmentations if item.sample_id == sample.sample_id
    ]
    display_models = _display_models(sample_detections, model_names)
    map_columns, map_rows = _case_grid_dimensions(len(display_models))
    validation_by_source = _validation_index(sample_detections)
    proposal_by_id = {
        item.detection_id: item
        for item in sample_detections
        if item.appearance.get("validation_source_detection_id") is None
    }
    clear_proposal_score = float(
        (proposal_validation_config or {}).get("clear_proposal_score", 0.70)
    )
    consensus_grades = {
        item.consensus_id: _consensus_grade(
            item,
            validation_by_source,
            proposal_by_id,
            clear_proposal_score,
        )
        for item in sample_consensus
    }
    proposal_mask_entries = _proposal_mask_entries(
        sample_consensus,
        sample_detections,
        sample_masks,
        consensus_grades,
    )
    grade_counts = {
        grade: sum(value == grade for value in consensus_grades.values())
        for grade in CONSENSUS_GRADE_COLORS
    }
    model_panel_density = max(
        (
            sum(item.model == model for item in sample_detections)
            for model in display_models
        ),
        default=0,
    )
    panel_density = max(
        model_panel_density,
        len(sample_consensus),
        len(sample_masks),
    )
    figure_scale = min(1.35, max(1.0, 1.0 + (panel_density - 8) * 0.025))
    summary_width = max(chip_guide_width_ratio, 0.2)
    figure = plt.figure(
        figsize=(
            18
            * (summary_width + map_columns)
            / (summary_width + 2)
            * figure_scale,
            13 * map_rows / 2 * figure_scale,
        ),
        constrained_layout=True,
        facecolor="white",
    )
    grid = figure.add_gridspec(
        map_rows,
        map_columns + 1,
        width_ratios=[summary_width, *([1.0] * map_columns)],
        wspace=SUMMARY_COLUMN_WSPACE,
    )
    header_axis = figure.add_subplot(grid[0, 0])
    input_axis = figure.add_subplot(grid[1, 0])
    if len(display_models) <= 2:
        model_positions = [(0, index) for index in range(len(display_models))]
        unused_positions = [
            (0, index) for index in range(len(display_models), map_columns)
        ]
        agreement_position = (1, 0)
        mask_position = (1, 1)
    else:
        panel_positions = [
            (index // map_columns, index % map_columns)
            for index in range(map_rows * map_columns)
        ]
        model_positions = panel_positions[: len(display_models)]
        agreement_position = panel_positions[len(display_models)]
        mask_position = panel_positions[len(display_models) + 1]
        unused_positions = panel_positions[len(display_models) + 2 :]
    model_axes = [
        figure.add_subplot(grid[row, column + 1])
        for row, column in model_positions
    ]
    agreement_axis = figure.add_subplot(
        grid[agreement_position[0], agreement_position[1] + 1]
    )
    mask_axis = figure.add_subplot(grid[mask_position[0], mask_position[1] + 1])
    for row, column in unused_positions:
        figure.add_subplot(grid[row, column + 1]).axis("off")

    occupied_positions = [*model_positions, agreement_position, mask_position]

    def coordinate_labels(position: tuple[int, int]) -> tuple[bool, bool]:
        row, column = position
        show_northing = column == 0
        show_easting = not any(
            other_column == column and other_row > row
            for other_row, other_column in occupied_positions
        )
        return show_northing, show_easting

    _draw_summary_parameters(
        header_axis,
        sample,
        chip_config=chip_config,
        imagery_config=imagery_config,
    )
    _base_axis(
        input_axis,
        image,
        bounds,
        "Chip index | sampling reference (display offset)",
    )
    input_axis.set_anchor("N")
    model_panels: list[
        tuple[Axes, str, list[Detection], dict[str, Any]]
    ] = []
    for axis, model, position in zip(
        model_axes,
        display_models,
        model_positions,
    ):
        model_detections = [item for item in sample_detections if item.model == model]
        validation_groups = {
            str(item.appearance["validation_group"])
            for item in model_detections
            if "validation_group" in item.appearance
        }
        panel_validation_config = _validation_panel_config(
            model,
            model_detections,
            proposal_validation_config,
        )
        count_label = (
            f"{_count_label(len(model_detections), 'validation', 'validations')} | "
            f"{_count_label(len(validation_groups), 'group', 'groups')}"
            if validation_groups
            else _count_label(len(model_detections), "detection", "detections")
        )
        if len(model_detections) > MAX_PANEL_CALLOUTS:
            count_label += f" | top {MAX_PANEL_CALLOUTS} labels"
        show_northing, show_easting = coordinate_labels(position)
        _base_axis(
            axis,
            image,
            bounds,
            f"{MODEL_LABELS.get(model, model)} | {count_label}",
            show_northing=show_northing,
            show_easting=show_easting,
            note=(
                _validation_rule_note(panel_validation_config)
                if validation_groups
                else None
            ),
        )
        model_panels.append(
            (axis, model, model_detections, panel_validation_config)
        )
    agreement_northing, agreement_easting = coordinate_labels(
        agreement_position
    )
    _base_axis(
        agreement_axis,
        image,
        bounds,
        "Model agreement | "
        f"{grade_counts['green']} green · {grade_counts['orange']} orange · "
        f"{grade_counts['red']} red"
        + (
            f" | top {MAX_PANEL_CALLOUTS} labels"
            if len(sample_consensus) > MAX_PANEL_CALLOUTS
            else ""
        ),
        show_northing=agreement_northing,
        show_easting=agreement_easting,
    )
    mask_northing, mask_easting = coordinate_labels(mask_position)
    _base_axis(
        mask_axis,
        image,
        bounds,
        _proposal_mask_panel_title(proposal_mask_entries),
        show_northing=mask_northing,
        show_easting=mask_easting,
    )
    figure.canvas.draw()

    _draw_inputs(
        input_axis,
        sample,
        display_offset_m=max(chip_display_offset_m, 0.0),
    )
    _draw_scale(input_axis, bounds)
    for axis, _, model_detections, panel_validation_config in model_panels:
        _draw_scale(axis, bounds)
        annotation_detections = sorted(
            model_detections,
            key=lambda item: (item.score, item.detection_id),
            reverse=True,
        )[:MAX_PANEL_CALLOUTS]
        for detection in model_detections:
            detection_color = _detection_color(detection)
            _outline(
                axis,
                detection.geometry,
                color=detection_color,
                linewidth=2.0,
                halo=True,
                zorder=8,
            )
        occupied: list[Bbox] = []
        avoid_geometries = [item.geometry for item in model_detections]
        validation_groups: dict[str, list[Detection]] = {}
        for detection in model_detections:
            group_id = detection.appearance.get("validation_group")
            if group_id is not None:
                validation_groups.setdefault(str(group_id), []).append(detection)
        validation_detection_ids = {
            item.detection_id
            for group in validation_groups.values()
            for item in group
        }
        for index, detection in enumerate(annotation_detections, start=1):
            if detection.detection_id in validation_detection_ids:
                continue
            label = DETECTION_LABELS.get(detection.label, detection.label)
            light_line = (
                "\nbright surface"
                if detection.appearance.get("light_surface_flag")
                else ""
            )
            _place_callout(
                axis,
                detection.geometry,
                f"D{index:02d} · {label}\nscore {detection.score:.2f}{light_line}",
                color=_detection_color(detection),
                occupied=occupied,
                avoid_geometries=avoid_geometries,
            )
        for group_index, group in enumerate(
            list(validation_groups.values())[:MAX_PANEL_CALLOUTS],
            start=1,
        ):
            reference = group[0]
            group_geometry = unary_union([item.geometry for item in group])
            _fill(
                axis,
                group_geometry,
                color=_detection_color(reference),
                alpha=0.18,
                zorder=5,
            )
            _place_callout(
                axis,
                group_geometry,
                _validation_callout_text(
                    group_index,
                    group,
                    panel_validation_config,
                ),
                color=_detection_color(reference),
                occupied=occupied,
                avoid_geometries=avoid_geometries,
            )

    _draw_scale(agreement_axis, bounds)
    consensus_detection_ids = {
        detection_id
        for consensus in sample_consensus
        for detection_id in consensus.detection_ids
    }
    for item in sample_detections:
        if item.detection_id not in consensus_detection_ids:
            continue
        _outline(
            agreement_axis,
            item.geometry,
            color=_detection_color(item),
            linewidth=1.0,
            alpha=0.65,
            zorder=6,
        )
    ordered_consensus = sorted(
        sample_consensus,
        key=lambda item: (
            item.result_rank is None,
            item.result_rank or 0,
            item.consensus_id,
        ),
    )
    for consensus in ordered_consensus:
        grade = consensus_grades[consensus.consensus_id]
        consensus_color = CONSENSUS_GRADE_COLORS[grade]
        _fill(
            agreement_axis,
            consensus.geometry,
            color=consensus_color,
            alpha=0.18,
            zorder=7,
        )
        _outline(
            agreement_axis,
            consensus.geometry,
            color=consensus_color,
            linewidth=3.2 if consensus.is_primary else 2.0,
            halo=True,
            zorder=10,
        )
    occupied_consensus: list[Bbox] = []
    consensus_geometries = [item.geometry for item in ordered_consensus]
    for consensus in ordered_consensus[:MAX_PANEL_CALLOUTS]:
        grade = consensus_grades[consensus.consensus_id]
        consensus_color = CONSENSUS_GRADE_COLORS[grade]
        consensus_number = consensus.consensus_id.rsplit("-", 1)[-1].upper()
        edge_suffix = (
            "\nwarning: prompt at chip edge"
            if consensus.prompt_touches_chip_edge
            else ""
        )
        prompt_label = (
            "specific prompt"
            if consensus.prompt_strategy == "smallest_interior_detection"
            else (
                "specialized proposal"
                if consensus.prompt_strategy == "proposal_detection"
                else f"prompt {consensus.prompt_strategy}"
            )
        )
        priority_prefix = _priority_prefix(
            consensus.result_rank,
            consensus.seed_centroid_distance_m,
        )
        _place_callout(
            agreement_axis,
            consensus.geometry,
            f"{priority_prefix}{consensus_number} · "
            f"{grade.upper()} · {len(consensus.models)}/{len(display_models)} models\n"
            f"IoU {consensus.mean_iou:.2f} · IoM {consensus.max_iom:.2f}\n"
            f"{prompt_label}{edge_suffix}",
            color=consensus_color,
            occupied=occupied_consensus,
            avoid_geometries=consensus_geometries,
        )

    _draw_proposal_mask_results(mask_axis, proposal_mask_entries, bounds)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    figure.savefig(output_path, dpi=dpi, bbox_inches="tight", facecolor="white")
    if preview_path is not None and preview_path != output_path:
        preview_path.parent.mkdir(parents=True, exist_ok=True)
        figure.savefig(
            preview_path,
            dpi=dpi,
            bbox_inches="tight",
            facecolor="white",
        )
    plt.close(figure)


def render_final_panel(
    sample: PreparedSample,
    detections: list[Detection],
    consensuses: list[Consensus],
    segmentations: list[Segmentation],
    output_path: Path,
    *,
    dpi: int = 160,
    proposal_validation_config: dict[str, Any] | None = None,
) -> None:
    """Render graded proposal masks used as the gallery card image."""
    image, bounds = _context_rgb(sample)
    sample_detections = [
        item for item in detections if item.sample_id == sample.sample_id
    ]
    sample_consensus = [
        item for item in consensuses if item.sample_id == sample.sample_id
    ]
    sample_masks = [
        item for item in segmentations if item.sample_id == sample.sample_id
    ]
    validation_by_source = _validation_index(sample_detections)
    proposal_by_id = {
        item.detection_id: item
        for item in sample_detections
        if item.appearance.get("validation_source_detection_id") is None
    }
    clear_proposal_score = float(
        (proposal_validation_config or {}).get("clear_proposal_score", 0.70)
    )
    grades = {
        item.consensus_id: _consensus_grade(
            item,
            validation_by_source,
            proposal_by_id,
            clear_proposal_score,
        )
        for item in sample_consensus
    }
    entries = _proposal_mask_entries(
        sample_consensus,
        sample_detections,
        sample_masks,
        grades,
    )
    figure, axis = plt.subplots(
        figsize=(7.2, 7.2),
        constrained_layout=True,
        facecolor="white",
    )
    _base_axis(axis, image, bounds, _proposal_mask_panel_title(entries))
    figure.canvas.draw()
    _draw_proposal_mask_results(axis, entries, bounds)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    figure.savefig(output_path, dpi=dpi, bbox_inches="tight", facecolor="white")
    plt.close(figure)
