"""Static visual QA compositions and an offline HTML gallery."""

from __future__ import annotations

from collections import defaultdict
import html
import json
import textwrap
from pathlib import Path
from typing import Any, Callable, Iterable

import matplotlib

matplotlib.use("Agg")
matplotlib.rcParams["svg.fonttype"] = "none"

import matplotlib.patheffects as path_effects
import matplotlib.pyplot as plt
import numpy as np
import rasterio
import yaml
from matplotlib.axes import Axes
from matplotlib.patches import FancyBboxPatch
from matplotlib.patches import Polygon as PolygonPatch
from matplotlib.transforms import Bbox
from shapely.affinity import translate
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from .config import project_relative_path
from .grading import CONSENSUS_GRADE_COLORS, proposal_decision, validation_grade
from .imagery.wms import redact_url
from .model_catalog import model_definition
from .types import Consensus, Detection, PreparedSample, Segmentation


MODEL_ORDER = (
    "solarseg",
    "agademer",
    "deeppvmapper",
    "owlv2_crop",
    "groundingdino_crop",
    "yoloworld_crop",
    "owlv2",
    "groundingdino",
    "yoloworld",
    "omdet",
)
MODEL_LABELS = {
    "solarseg": "SolarSeg",
    "agademer": "Agademer YOLOv8l",
    "deeppvmapper": "DeepPVMapper",
    "groundingdino": "GroundingDINO",
    "owlv2": "OWLv2",
    "owlv2_crop": "OWLv2 group validation",
    "groundingdino_crop": "GroundingDINO group validation",
    "yoloworld_crop": "YOLO-World group validation",
    "yoloworld": "YOLO-World",
    "omdet": "OmDet-Turbo",
}
DETECTION_COLOR = "#E6194B"
VALIDATION_ACCEPTED_COLOR = CONSENSUS_GRADE_COLORS["green"]
VALIDATION_REJECTED_COLOR = CONSENSUS_GRADE_COLORS["red"]
CHIP_COLORS = ("#0072B2", "#E69F00", "#009E73", "#CC79A7")
ORIGIN_COLOR = "#FFD400"
DEFAULT_CHIP_GUIDE_WIDTH_RATIO = 0.8
SUMMARY_COLUMN_WSPACE = 0.02
MAX_PANEL_CALLOUTS = 24
VALIDATION_LABELS = {
    "building shadow": "building sh.",
    "roof shadow": "roof shadow",
    "uniform dark roof": "dark roof",
    "skylight": "skylight",
    "air conditioning equipment": "A/C",
    "parking lot": "parking",
}
DETECTION_LABELS = {
    "solar-panel": "solar panel",
    "solar panel": "solar panel",
}
FIGURE_PRODUCT_LABELS = {
    "Ortofoto Territorial de Catalunya": "Territorial Orthophoto of Catalonia",
}


def _context_rgb(sample: PreparedSample) -> tuple[np.ndarray, tuple[float, ...]]:
    with rasterio.open(sample.context_path) as dataset:
        data = dataset.read([1, 2, 3]).transpose(1, 2, 0).astype(np.float32)
        bounds = tuple(dataset.bounds)
    valid = data[np.isfinite(data)]
    if valid.size:
        low, high = np.percentile(valid, [2, 98])
        if high > low:
            data = np.clip((data - low) / (high - low), 0, 1)
        else:
            data = np.clip(data / 255.0, 0, 1)
    return data, bounds


def _polygon_parts(geometry: BaseGeometry) -> Iterable[BaseGeometry]:
    if geometry.geom_type == "Polygon":
        yield geometry
    elif hasattr(geometry, "geoms"):
        for part in geometry.geoms:
            yield from _polygon_parts(part)


def _outline(
    axis,
    geometry: BaseGeometry,
    *,
    color: str,
    linewidth: float,
    linestyle: str = "-",
    halo: bool = False,
    alpha: float = 1.0,
    zorder: int = 5,
) -> None:
    for polygon in _polygon_parts(geometry):
        x, y = polygon.exterior.xy
        lines = axis.plot(
            x,
            y,
            color=color,
            linewidth=linewidth,
            linestyle=linestyle,
            alpha=alpha,
            zorder=zorder,
        )
        if halo:
            for line in lines:
                line.set_path_effects(
                    [
                        path_effects.Stroke(
                            linewidth=linewidth + 1.5,
                            foreground="white",
                        ),
                        path_effects.Normal(),
                    ]
                )


def _fill(axis, geometry: BaseGeometry, *, color: str, alpha: float, zorder: int) -> None:
    for polygon in _polygon_parts(geometry):
        axis.add_patch(
            PolygonPatch(
                np.asarray(polygon.exterior.coords),
                closed=True,
            facecolor=color,
            edgecolor=color,
                linewidth=1.8,
                alpha=alpha,
                zorder=zorder,
            )
        )


def _base_axis(
    axis: Axes,
    image: np.ndarray,
    bounds: tuple[float, ...],
    title: str,
    *,
    show_northing: bool = True,
    show_easting: bool = True,
    note: str | None = None,
) -> None:
    axis.imshow(
        image,
        extent=(bounds[0], bounds[2], bounds[1], bounds[3]),
        origin="upper",
        zorder=0,
    )
    axis.set_xlim(bounds[0], bounds[2])
    axis.set_ylim(bounds[1], bounds[3])
    axis.set_aspect("equal")
    axis.ticklabel_format(style="plain", useOffset=False)
    axis.tick_params(labelsize=7, colors="#202124")
    if show_easting:
        axis.set_xlabel("Easting (m)", fontsize=7, color="#202124")
    else:
        axis.set_xlabel("")
        axis.tick_params(axis="x", bottom=False, labelbottom=False)
    if show_northing:
        axis.set_ylabel("Northing (m)", fontsize=7, color="#202124")
    else:
        axis.set_ylabel("")
        axis.tick_params(axis="y", left=True, labelleft=False)
    axis.set_facecolor("white")
    for spine in axis.spines.values():
        spine.set_color("#5F6368")
    axis.set_title(
        title,
        fontsize=11,
        fontweight="bold",
        color="#202124",
        pad=22 if note else 6,
    )
    if note:
        axis.text(
            0.5,
            1.012,
            note,
            transform=axis.transAxes,
            ha="center",
            va="bottom",
            fontsize=6.8,
            color="#3C4043",
            clip_on=False,
        )


def _draw_origin(axis, sample: PreparedSample) -> None:
    axis.scatter(
        [seed.point.x for seed in sample.source_seeds],
        [seed.point.y for seed in sample.source_seeds],
        marker="*",
        s=130,
        c=ORIGIN_COLOR,
        edgecolors="black",
        linewidths=0.9,
        zorder=20,
    )


def _draw_inputs(
    axis: Axes,
    sample: PreparedSample,
    *,
    display_offset_m: float,
) -> None:
    """Draw a compact chip guide with small display-only line offsets."""
    ordered_chips = sorted(sample.chips, key=lambda item: item.chip_id)
    chip_count = max(len(ordered_chips), 1)
    for index, chip in enumerate(ordered_chips):
        color = CHIP_COLORS[index % len(CHIP_COLORS)]
        display_geometry = _chip_display_geometry(
            chip.geometry,
            sample.context_geometry,
            index=index,
            chip_count=chip_count,
            offset_m=display_offset_m,
        )
        for polygon in _polygon_parts(display_geometry):
            axis.add_patch(
                PolygonPatch(
                    np.asarray(polygon.exterior.coords),
                    closed=True,
                    facecolor=color,
                    edgecolor="none",
                    alpha=0.14,
                    zorder=2,
                )
            )
        _outline(
            axis,
            display_geometry,
            color=color,
            linewidth=1.8,
            linestyle="--",
            halo=True,
            alpha=0.95,
            zorder=3,
        )
        chip_label = chip.chip_id.removeprefix("chip-").upper().replace("-", " ")
        label_point = display_geometry.centroid
        axis.text(
            label_point.x,
            label_point.y,
            chip_label,
            ha="center",
            va="center",
            fontsize=8.4,
            fontweight="bold",
            color=color,
            bbox={
                "facecolor": "white",
                "edgecolor": color,
                "alpha": 0.9,
                "pad": 1.6,
            },
            zorder=5,
        )
    _draw_origin(axis, sample)


def _chip_display_geometry(
    geometry: BaseGeometry,
    context_geometry: BaseGeometry,
    *,
    index: int,
    chip_count: int,
    offset_m: float,
) -> BaseGeometry:
    """Offset one chip inward with a unique display-only boundary shift."""
    context_centre = context_geometry.centroid
    centre = geometry.centroid
    inward_x = float(np.sign(context_centre.x - centre.x)) * offset_m
    inward_y = float(np.sign(context_centre.y - centre.y)) * offset_m
    angle = 0.2 + 2 * np.pi * index / max(chip_count, 1)
    return translate(
        geometry,
        xoff=inward_x + np.cos(angle) * offset_m * 0.25,
        yoff=inward_y + np.sin(angle) * offset_m * 0.25,
    )


def _chip_coverage_percent(sample: PreparedSample) -> float:
    """Return the percentage of context covered by at least one chip."""
    if not sample.chips or sample.context_geometry.area <= 0:
        return 0.0
    coverage = unary_union([chip.geometry for chip in sample.chips]).intersection(
        sample.context_geometry
    )
    return 100.0 * coverage.area / sample.context_geometry.area


def _chip_layout_label(
    sample: PreparedSample,
    chip_config: dict[str, Any] | None,
) -> str:
    """Describe the real chip dimensions without implying a central fifth chip."""
    if sample.chips_by_model:
        layouts = []
        for model_name, chips in sample.chips_by_model.items():
            dimensions_m = sorted(
                {
                    round(
                        min(
                            chip.geometry.bounds[2] - chip.geometry.bounds[0],
                            chip.geometry.bounds[3] - chip.geometry.bounds[1],
                        ),
                        6,
                    )
                    for chip in chips
                }
            )
            dimensions_px = sorted({(chip.width, chip.height) for chip in chips})
            size_label = "/".join(f"{value:g} m" for value in dimensions_m)
            pixel_label = "/".join(
                f"{width}×{height} px" for width, height in dimensions_px
            )
            layouts.append(
                f"{model_name}: {len(chips)} crops, {size_label} · {pixel_label}"
            )
        return "; ".join(layouts)
    if chip_config is not None:
        size_m = float(chip_config["size_m"])
        overlap_m = float(chip_config.get("overlap_m", 0.0))
    elif sample.chips:
        minx, miny, maxx, maxy = sample.chips[0].geometry.bounds
        size_m = min(maxx - minx, maxy - miny)
        overlap_m = 0.0
    else:
        return "no chips"
    noun = "square chip" if len(sample.chips) == 1 else "square chips"
    label = f"{len(sample.chips)} {noun}, {size_m:g}×{size_m:g} m"
    pixel_dimensions = sorted(
        {(chip.width, chip.height) for chip in sample.chips}
    )
    if len(pixel_dimensions) == 1:
        width_px, height_px = pixel_dimensions[0]
        label += f" · {width_px}×{height_px} px"
    elif pixel_dimensions:
        label += " · " + ", ".join(
            f"{width_px}×{height_px} px"
            for width_px, height_px in pixel_dimensions
        )
    if len(sample.chips) > 1:
        label += (
            f"; {overlap_m:g} m overlap"
            f"; {size_m - overlap_m:g} m stride"
        )
    return label


def _display_models(
    detections: list[Detection],
    model_names: Iterable[str] | None,
) -> tuple[str, ...]:
    """Return requested models, or detected models in a stable display order."""
    if model_names is not None:
        return tuple(dict.fromkeys(model_names))
    present = {item.model for item in detections}
    return tuple(
        [model for model in MODEL_ORDER if model in present]
        + sorted(present.difference(MODEL_ORDER))
    )


def _case_grid_dimensions(model_count: int) -> tuple[int, int]:
    """Return map columns and rows for model, agreement, and mask panels."""
    if model_count <= 2:
        return 2, 2
    map_columns = min(3, model_count + 2)
    map_rows = (model_count + 2 + map_columns - 1) // map_columns
    return map_columns, map_rows


def _priority_prefix(
    result_rank: int | None,
    seed_distance_m: float | None,
) -> str:
    """Format optional seed priority without presenting it as ground truth."""
    if result_rank is None:
        return ""
    distance = (
        f"{seed_distance_m:.1f} m"
        if seed_distance_m is not None
        else "unknown distance"
    )
    return f"P{result_rank} ({distance}) | "


def _detection_color(detection: Detection) -> str:
    """Distinguish automatic validation grades from raw proposals."""
    if "validation_accepted" in detection.appearance:
        return CONSENSUS_GRADE_COLORS[validation_grade(detection.appearance)]
    return DETECTION_COLOR


def _consensus_grade(
    consensus: Consensus,
    validation_by_source: dict[str, Detection],
    proposal_by_id: dict[str, Detection],
    clear_proposal_score: float,
) -> str:
    """Return the display grade linked to one proposal consensus."""
    proposal_id = consensus.prompt_detection_id or ""
    proposal = proposal_by_id.get(proposal_id)
    validation = validation_by_source.get(proposal_id)
    if proposal is not None:
        accepted, grade, _ = proposal_decision(
            proposal.score,
            validation.appearance if validation is not None else None,
            clear_proposal_score=float(
                proposal.appearance.get(
                    "clear_proposal_score", clear_proposal_score
                )
            ),
            nms_kept=bool(proposal.appearance.get("nms_kept", True)),
        )
        if not accepted and any(
            model != proposal.model
            and _is_specialized_model(model)
            for model in consensus.models
        ):
            return "green"
        return grade
    return "green" if consensus.is_consensus else "orange"


def _is_specialized_model(model_name: str) -> bool:
    """Return whether a catalogued model creates native proposals."""
    try:
        return model_definition(model_name).kind == "specialized"
    except ValueError:
        return False


def _validation_index(detections: Iterable[Detection]) -> dict[str, Detection]:
    """Choose deterministic aggregate evidence without losing an acceptance."""
    grouped: dict[str, list[Detection]] = defaultdict(list)
    for item in detections:
        source_id = item.appearance.get("validation_source_detection_id")
        if source_id is not None:
            grouped[str(source_id)].append(item)
    result = {}
    for source_id, values in grouped.items():
        values.sort(key=lambda item: (item.model, item.detection_id))
        result[source_id] = next(
            (
                item
                for item in values
                if item.appearance.get("validation_accepted") is True
            ),
            values[0],
        )
    return result


def _display_bbox(axis: Axes, geometry: BaseGeometry) -> Bbox:
    """Return a geometry envelope in display coordinates."""
    minx, miny, maxx, maxy = geometry.bounds
    pixels = axis.transData.transform(
        np.asarray(((minx, miny), (maxx, maxy)), dtype=float)
    )
    return Bbox.from_extents(
        float(pixels[:, 0].min()),
        float(pixels[:, 1].min()),
        float(pixels[:, 0].max()),
        float(pixels[:, 1].max()),
    )


def _bbox_overlap_area(first: Bbox, second: Bbox) -> float:
    """Return overlap area between two display-coordinate rectangles."""
    width = max(0.0, min(first.x1, second.x1) - max(first.x0, second.x0))
    height = max(0.0, min(first.y1, second.y1) - max(first.y0, second.y0))
    return width * height


def _segment_intersects_bbox(
    start: np.ndarray,
    end: np.ndarray,
    bbox: Bbox,
) -> bool:
    """Return whether a display-coordinate segment crosses a rectangle."""
    delta = end - start
    lower = 0.0
    upper = 1.0
    for direction, distance in (
        (-delta[0], start[0] - bbox.x0),
        (delta[0], bbox.x1 - start[0]),
        (-delta[1], start[1] - bbox.y0),
        (delta[1], bbox.y1 - start[1]),
    ):
        if direction == 0:
            if distance < 0:
                return False
            continue
        ratio = distance / direction
        if direction < 0:
            lower = max(lower, ratio)
        else:
            upper = min(upper, ratio)
        if lower > upper:
            return False
    return True


def _place_callout(
    axis: Axes,
    geometry: BaseGeometry,
    text: str,
    *,
    color: str,
    occupied: list[Bbox],
    avoid_geometries: Iterable[BaseGeometry],
    fontsize: float = 8.2,
    zorder: int = 15,
) -> None:
    """Place a local callout while avoiding labels and detection rectangles."""
    minx, miny, maxx, maxy = geometry.bounds
    midx = (minx + maxx) / 2
    midy = (miny + maxy) / 2
    anchors = (
        ((maxx, maxy), 1, 1, "left", "bottom"),
        ((minx, maxy), -1, 1, "right", "bottom"),
        ((maxx, miny), 1, -1, "left", "top"),
        ((minx, miny), -1, -1, "right", "top"),
        ((maxx, midy), 1, 0, "left", "center"),
        ((minx, midy), -1, 0, "right", "center"),
        ((midx, maxy), 0, 1, "center", "bottom"),
        ((midx, miny), 0, -1, "center", "top"),
    )
    local_candidates = [
        (
            anchor,
            (x_sign * distance, y_sign * distance),
            "offset points",
            horizontal,
            vertical,
        )
        for distance in (8, 20, 32, 44, 60, 76, 92)
        for anchor, x_sign, y_sign, horizontal, vertical in anchors
    ]
    canvas = axis.figure.canvas
    renderer = canvas.get_renderer()
    axis_box = axis.get_window_extent(renderer).padded(-5)
    avoid_boxes = [
        _display_bbox(axis, candidate).expanded(1.06, 1.12)
        for candidate in avoid_geometries
        if not candidate.is_empty
    ]
    fallback: tuple[tuple[float, ...], tuple[Any, ...]] | None = None

    def add_annotation(candidate: tuple[Any, ...]):
        anchor, position, coordinates, horizontal, vertical = candidate
        annotation = axis.annotate(
            text,
            anchor,
            xytext=position,
            textcoords=coordinates,
            ha=horizontal,
            va=vertical,
            fontsize=fontsize,
            linespacing=1.25,
            color="#172126",
            bbox={
                "boxstyle": "round,pad=0.28",
                "facecolor": "white",
                "edgecolor": color,
                "linewidth": 1.1,
                "alpha": 0.94,
            },
            arrowprops={
                "arrowstyle": "-",
                "color": color,
                "linewidth": 0.9,
                "shrinkA": 2,
                "shrinkB": 2,
            },
            annotation_clip=True,
            clip_on=True,
            zorder=zorder,
        )
        annotation.set_in_layout(False)
        return annotation

    for candidate in local_candidates:
        annotation = add_annotation(candidate)
        annotation.update_positions(renderer)
        annotation.update_bbox_position_size(renderer)
        label_box = (
            annotation.get_bbox_patch().get_window_extent(renderer).padded(2)
        )
        outside = (
            max(0.0, axis_box.x0 - label_box.x0)
            + max(0.0, label_box.x1 - axis_box.x1)
            + max(0.0, axis_box.y0 - label_box.y0)
            + max(0.0, label_box.y1 - axis_box.y1)
        )
        label_overlap = sum(
            _bbox_overlap_area(label_box, existing) for existing in occupied
        )
        geometry_overlap = sum(
            _bbox_overlap_area(label_box, candidate_box)
            for candidate_box in avoid_boxes
        )
        anchor = np.asarray(axis.transData.transform(candidate[0]), dtype=float)
        label_edge = np.asarray(
            (
                np.clip(anchor[0], label_box.x0, label_box.x1),
                np.clip(anchor[1], label_box.y0, label_box.y1),
            )
        )
        crossed_boxes = [*occupied, *avoid_boxes]
        leader_crossings = sum(
            _segment_intersects_bbox(anchor, label_edge, candidate_box)
            for candidate_box in crossed_boxes
            if not candidate_box.padded(1).contains(*anchor)
        )
        leader_length = float(np.linalg.norm(label_edge - anchor))
        penalty = (
            outside,
            label_overlap + geometry_overlap,
            float(leader_crossings),
            leader_length,
        )
        if fallback is None or penalty < fallback[0]:
            fallback = (penalty, candidate)
        annotation.remove()

    if fallback is None:
        return
    annotation = add_annotation(fallback[1])
    annotation.update_positions(renderer)
    annotation.update_bbox_position_size(renderer)
    occupied.append(
        annotation.get_bbox_patch().get_window_extent(renderer).padded(2)
    )


def _installation_count(masks: list[Segmentation]) -> int:
    """Count grouped installations while tolerating ungrouped fixtures."""
    return len({item.installation_id or item.mask_id for item in masks})


def _count_label(count: int, singular: str, plural: str) -> str:
    """Format a count with the correct Catalan noun form."""
    return f"{count} {singular if count == 1 else plural}"


def _draw_scale(axis, bounds: tuple[float, ...]) -> None:
    width = bounds[2] - bounds[0]
    target = width * 0.2
    magnitude = 10 ** np.floor(np.log10(target))
    scale = max(
        value * magnitude
        for value in (1, 2, 5)
        if value * magnitude <= target
    )
    x = bounds[0] + width * 0.06
    y = bounds[1] + (bounds[3] - bounds[1]) * 0.06
    axis.plot([x, x + scale], [y, y], color="white", linewidth=4, zorder=30)
    axis.plot([x, x + scale], [y, y], color="black", linewidth=1.5, zorder=31)
    axis.text(
        x + scale / 2,
        y + (bounds[3] - bounds[1]) * 0.015,
        f"{scale:g} m",
        color="white",
        fontsize=7,
        ha="center",
        path_effects=[path_effects.withStroke(linewidth=2, foreground="black")],
        zorder=32,
    )


def _imagery_label(imagery_config: dict[str, Any] | None) -> str:
    """Format configured orthophoto provenance for figures and case cards."""
    if not imagery_config:
        return "orthophoto source not specified"
    provider = str(imagery_config.get("provider", "unknown provider"))
    configured_product = str(imagery_config.get("product", "orthophoto"))
    product = FIGURE_PRODUCT_LABELS.get(configured_product, configured_product)
    year = imagery_config.get("year", "year unknown")
    return f"{provider} · {product} · {year}"


def _figure_imagery_label(imagery_config: dict[str, Any] | None) -> str:
    """Format orthophoto provenance in English for scientific figures."""
    if not imagery_config:
        return "orthophoto source not specified"
    provider = str(imagery_config.get("provider", "unknown provider"))
    configured_product = str(imagery_config.get("product", "orthophoto"))
    product = FIGURE_PRODUCT_LABELS.get(configured_product, configured_product)
    year = imagery_config.get("year", "year unknown")
    return f"{provider} {product} ({year})"


def _draw_summary_parameters(
    axis: Axes,
    sample: PreparedSample,
    *,
    chip_config: dict[str, Any] | None,
    imagery_config: dict[str, Any] | None,
) -> None:
    """Draw the styled parameter card used in the summary composition."""
    ink = "#172126"
    muted = "#58666D"
    accent = "#006B5B"
    axis.axis("off")
    axis.add_patch(
        FancyBboxPatch(
            (0.035, 0.035),
            0.93,
            0.93,
            boxstyle="round,pad=0.018,rounding_size=0.025",
            transform=axis.transAxes,
            facecolor="#F8FAF7",
            edgecolor="#C9D0CC",
            linewidth=1.0,
            clip_on=False,
            zorder=0,
        )
    )
    axis.plot(
        [0.075, 0.075],
        [0.835, 0.93],
        transform=axis.transAxes,
        color=accent,
        linewidth=4.0,
        solid_capstyle="round",
        zorder=2,
    )
    axis.text(
        0.105,
        0.925,
        "ANALYSIS SUMMARY",
        transform=axis.transAxes,
        ha="left",
        va="top",
        fontsize=9.3,
        fontweight="bold",
        color=accent,
    )
    axis.text(
        0.105,
        0.875,
        sample.sample_id,
        transform=axis.transAxes,
        ha="left",
        va="top",
        fontsize=14.5,
        fontweight="bold",
        color=ink,
    )
    axis.text(
        0.105,
        0.82,
        (
            f"SOURCE FIDS  {', '.join(str(seed.source_fid) for seed in sample.source_seeds)}"
            if len(sample.source_seeds) > 1
            else f"SOURCE FID  {sample.seed.source_fid}"
        ),
        transform=axis.transAxes,
        ha="left",
        va="top",
        fontsize=9.2,
        fontfamily="monospace",
        color=muted,
    )
    axis.plot(
        [0.075, 0.925],
        [0.77, 0.77],
        transform=axis.transAxes,
        color="#DDE3DF",
        linewidth=0.9,
    )

    imagery_label = textwrap.fill(_figure_imagery_label(imagery_config), width=32)
    chip_layout = textwrap.fill(_chip_layout_label(sample, chip_config), width=32)
    parameter_rows = (
        ("ORTHOPHOTO", imagery_label, 0.72, 0.68),
        ("SPATIAL REFERENCE", "EPSG:25831   |   X/Y 1:1", 0.555, 0.515),
        ("CHIP SAMPLING", chip_layout, 0.43, 0.39),
    )
    for label, value, label_y, value_y in parameter_rows:
        axis.text(
            0.09,
            label_y,
            label,
            transform=axis.transAxes,
            ha="left",
            va="top",
            fontsize=8.2,
            fontweight="bold",
            color=accent,
        )
        axis.text(
            0.09,
            value_y,
            value,
            transform=axis.transAxes,
            ha="left",
            va="top",
            fontsize=9.8,
            linespacing=1.25,
            color=ink,
        )

    axis.text(
        0.09,
        0.255,
        "CONTEXT COVERAGE",
        transform=axis.transAxes,
        ha="left",
        va="top",
        fontsize=8.2,
        fontweight="bold",
        color=accent,
    )
    axis.text(
        0.09,
        0.215,
        f"{_chip_coverage_percent(sample):.0f}% of context",
        transform=axis.transAxes,
        ha="left",
        va="top",
        fontsize=10.2,
        fontweight="bold",
        color=accent,
        bbox={
            "boxstyle": "round,pad=0.3",
            "facecolor": "#E3F0EB",
            "edgecolor": "none",
        },
    )
    axis.plot(
        [0.075, 0.925],
        [0.155, 0.155],
        transform=axis.transAxes,
        color="#DDE3DF",
        linewidth=0.9,
    )
    axis.text(
        0.09,
        0.125,
        "Chip boundaries are offset for display only.\n"
        "Gold star: source point in chip index only.",
        transform=axis.transAxes,
        ha="left",
        va="top",
        fontsize=8.1,
        linespacing=1.25,
        color=muted,
    )


def _validation_callout_text(
    group_index: int,
    group: list[Detection],
    config: dict[str, Any] | None,
) -> str:
    """Summarize one contrastive group decision and its surrounding context."""
    reference = group[0]
    accepted = reference.appearance.get("validation_accepted") is True
    positive_score = float(
        reference.appearance.get("validation_positive_score", 0.0)
    )
    negative_score = float(
        reference.appearance.get("validation_negative_score", 0.0)
    )
    ratio = float(
        reference.appearance.get("validation_positive_negative_ratio", 0.0)
    )
    positive_label = reference.appearance.get("validation_positive_label")
    negative_label = reference.appearance.get("validation_negative_label")
    if not negative_label and not accepted:
        negative_label = reference.label
    confuser = VALIDATION_LABELS.get(
        str(negative_label),
        str(negative_label or "alternative"),
    )
    score_threshold = float((config or {}).get("score_threshold", 0.01))
    positive_display = (
        f"{positive_score:.2f}" if positive_label else f"<{score_threshold:.2f}"
    )
    negative_display = (
        f"{negative_score:.2f}" if negative_label else f"<{score_threshold:.2f}"
    )
    proposal_count = _count_label(len(group), "prop", "props")
    status = validation_grade(reference.appearance).upper()
    label = (
        f"G{group_index:02d} · {status} · {proposal_count}\n"
        f"PV {positive_display} | {confuser} {negative_display} | r {ratio:.2f}"
    )
    if "validation_minimum_proposal_iom" not in reference.appearance:
        return label

    context_positive_score = float(
        reference.appearance.get("validation_context_positive_score", 0.0)
    )
    context_negative_score = float(
        reference.appearance.get("validation_context_negative_score", 0.0)
    )
    context_positive_label = reference.appearance.get(
        "validation_context_positive_label"
    )
    context_negative_label = reference.appearance.get(
        "validation_context_negative_label"
    )
    context_confuser = VALIDATION_LABELS.get(
        str(context_negative_label),
        str(context_negative_label or "alternative"),
    )
    context_positive_display = (
        f"{context_positive_score:.2f}"
        if context_positive_label
        else f"<{score_threshold:.2f}"
    )
    context_negative_display = (
        f"{context_negative_score:.2f}"
        if context_negative_label
        else f"<{score_threshold:.2f}"
    )
    return (
        label.replace("\nPV ", "\non prop: PV ")
        + f"\ncontext: PV {context_positive_display} | "
        f"{context_confuser} {context_negative_display}"
    )


def _validation_rule_note(config: dict[str, Any] | None) -> str:
    """Format the configured validator decision rules above its model panel."""
    values = config or {}
    validator_model = str(values.get("model", "owlv2"))
    proposal_model = str(values.get("proposal_model", "solarseg"))
    validator_label = MODEL_LABELS.get(
        validator_model,
        validator_model.replace("_", " ").title(),
    )
    proposal_label = MODEL_LABELS.get(
        proposal_model,
        proposal_model.replace("_", " ").title(),
    )
    clear_proposal = float(values.get("clear_proposal_score", 0.70))
    minimum_positive = float(values.get("minimum_positive_score", 0.02))
    minimum_ratio = float(
        values.get("minimum_positive_negative_ratio", 0.65)
    )
    minimum_iom = float(values.get("minimum_proposal_iom", 0.25))
    return (
        f"Policy: green when {validator_label} accepts on proposal "
        f"(IoM ≥ {minimum_iom:.2f}, "
        f"PV ≥ {minimum_positive:.2f}, PV/confuser ≥ {minimum_ratio:.2f}) | "
        f"red only when {proposal_label} < {clear_proposal:.2f} and "
        f"{validator_label} PV < "
        f"{minimum_positive:.2f} | otherwise orange"
    )


def _validation_panel_config(
    model_name: str,
    detections: list[Detection],
    base_config: dict[str, Any] | None,
) -> dict[str, Any]:
    """Recover the resolved policy recorded by one validator model."""
    values = dict(base_config or {})
    values["model"] = model_name
    if not detections:
        return values
    appearance = detections[0].appearance
    values["proposal_model"] = appearance.get(
        "validation_source_model", values.get("proposal_model", "solarseg")
    )
    if appearance.get("clear_proposal_score") is not None:
        values["clear_proposal_score"] = appearance["clear_proposal_score"]
    for target, source in (
        ("score_threshold", "validation_score_threshold"),
        ("minimum_positive_score", "validation_minimum_positive_score"),
        (
            "minimum_positive_negative_ratio",
            "validation_minimum_positive_negative_ratio",
        ),
        ("minimum_proposal_iom", "validation_minimum_proposal_iom"),
    ):
        if appearance.get(source) is not None:
            values[target] = appearance[source]
    return values


def _proposal_mask_entries(
    consensuses: list[Consensus],
    detections: list[Detection],
    masks: list[Segmentation],
    grades: dict[str, str],
) -> list[
    tuple[Consensus, BaseGeometry, str, float | None, Segmentation | None, str]
]:
    """Return reviewable native or fallback masks with automatic grades."""
    detection_by_id = {item.detection_id: item for item in detections}
    mask_by_consensus = {item.consensus_id: item for item in masks}
    entries = []
    for consensus in consensuses:
        proposal = detection_by_id.get(consensus.prompt_detection_id or "")
        mask = mask_by_consensus.get(consensus.consensus_id)
        if proposal is not None and proposal.native_geometry is not None:
            geometry = proposal.native_geometry
            source = "Native"
        elif mask is not None:
            geometry = mask.geometry
            source = "SAM2" if mask.segmenter == "sam2" else "Native"
        else:
            continue
        entries.append(
            (
                consensus,
                geometry,
                source,
                proposal.score if proposal is not None else None,
                mask,
                grades[consensus.consensus_id],
            )
        )
    return sorted(entries, key=lambda item: item[0].consensus_id)


def _proposal_mask_panel_title(
    entries: list[
        tuple[Consensus, BaseGeometry, str, float | None, Segmentation | None, str]
    ],
) -> str:
    """Build the review-mask title shared by the composition and card."""
    grade_counts = {
        grade: sum(item[5] == grade for item in entries)
        for grade in CONSENSUS_GRADE_COLORS
    }
    title = (
        f"{_count_label(len(entries), 'Proposal mask', 'Proposal masks')} for review | "
        f"{grade_counts['green']} green · {grade_counts['orange']} orange · "
        f"{grade_counts['red']} red"
    )
    if len(entries) > MAX_PANEL_CALLOUTS:
        title += f" | top {MAX_PANEL_CALLOUTS} labels"
    return title


def _draw_proposal_mask_results(
    axis: Axes,
    entries: list[
        tuple[Consensus, BaseGeometry, str, float | None, Segmentation | None, str]
    ],
    bounds: tuple[float, ...],
) -> None:
    """Draw reviewable proposal masks with non-authoritative grade colors."""
    _draw_scale(axis, bounds)
    for _, geometry, _, _, _, grade in entries:
        _fill(
            axis,
            geometry,
            color=CONSENSUS_GRADE_COLORS[grade],
            alpha=0.38,
            zorder=7,
        )
    occupied: list[Bbox] = []
    mask_geometries = [item[1] for item in entries]
    for consensus, geometry, source, score, mask, grade in entries[
        :MAX_PANEL_CALLOUTS
    ]:
        priority_prefix = _priority_prefix(
            consensus.result_rank,
            consensus.seed_centroid_distance_m,
        )
        installation_label = (
            f" · I{mask.installation_id.rsplit('-', 1)[-1]}"
            if mask is not None and mask.installation_id is not None
            else ""
        )
        proposal_number = consensus.consensus_id.rsplit("-", 1)[-1].upper()
        score_label = f"SolarSeg {score:.2f} · " if score is not None else ""
        _place_callout(
            axis,
            geometry,
            f"{priority_prefix}{proposal_number} · {grade.upper()} · {source}"
            f"{installation_label}\n{score_label}{geometry.area:.1f} m²",
            color=CONSENSUS_GRADE_COLORS[grade],
            occupied=occupied,
            avoid_geometries=mask_geometries,
            fontsize=8.3,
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


GALLERY_STYLE = """
:root {
  color-scheme: light;
  --ink: #172126;
  --muted: #58666d;
  --paper: #f3f1ea;
  --card: #fffef9;
  --line: #c9d0cc;
  --accent: #006b5b;
  --accent-dark: #00483e;
  --warm: #d55e00;
  --shadow: 0 18px 45px rgba(23, 33, 38, .12);
}
* { box-sizing: border-box; }
html { scroll-behavior: smooth; }
body {
  margin: 0;
  background: var(--paper);
  color: var(--ink);
  font-family: Inter, Aptos, "Segoe UI", sans-serif;
  line-height: 1.45;
}
button, a { font: inherit; }
button { color: inherit; }
a { color: var(--accent-dark); }
.gallery-shell { width: min(100% - 2rem, 112rem); margin: 0 auto; padding: 2rem 0 4rem; }
.gallery-header {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  gap: 2rem;
  align-items: end;
  border-bottom: 1px solid var(--line);
  padding: 1.5rem 0 1.75rem;
  margin-bottom: 2rem;
}
.eyebrow { margin: 0 0 .45rem; color: var(--accent); font-size: .76rem; font-weight: 800; letter-spacing: .14em; text-transform: uppercase; }
h1 { max-width: 18ch; margin: 0; font-family: Georgia, serif; font-size: clamp(2.3rem, 6vw, 5.4rem); font-weight: 500; letter-spacing: -.045em; line-height: .93; }
.intro { max-width: 42rem; margin: 1.2rem 0 0; color: var(--muted); font-size: 1rem; }
.case-total { min-width: 8rem; border-left: 3px solid var(--accent); padding-left: 1rem; }
.case-total strong { display: block; font-family: Georgia, serif; font-size: 2.8rem; line-height: 1; }
.case-total span { color: var(--muted); font-size: .82rem; text-transform: uppercase; letter-spacing: .08em; }
.case-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 25rem), 1fr)); gap: 1.35rem; align-items: start; }
.case-card { overflow: hidden; border: 1px solid var(--line); border-top: 4px solid var(--accent); background: var(--card); box-shadow: 0 5px 18px rgba(23, 33, 38, .05); transition: transform .18s ease, box-shadow .18s ease; }
.case-card:hover { transform: translateY(-3px); box-shadow: var(--shadow); }
.case-thumb { display: block; width: 100%; padding: 0; border: 0; border-bottom: 1px solid var(--line); background: #e7ebe8; cursor: zoom-in; }
.case-thumb:focus-visible, .action:focus-visible, .viewer-button:focus-visible { outline: 3px solid #f0a202; outline-offset: 3px; }
.thumb-frame { aspect-ratio: 1 / 1; display: grid; place-items: center; overflow: hidden; }
.thumb-frame img { display: block; width: 100%; height: 100%; object-fit: contain; background: white; transition: transform .25s ease; }
.case-card:hover .thumb-frame img { transform: scale(1.015); }
.card-body { padding: .9rem 1rem 1rem; }
.sample-id { margin: .8rem 0; color: var(--muted); font-family: ui-monospace, SFMono-Regular, Consolas, monospace; font-size: .78rem; }
.metrics { display: flex; flex-wrap: wrap; gap: .45rem; margin: .85rem 0; }
.metric { border: 1px solid var(--line); padding: .28rem .55rem; background: white; font-size: .76rem; font-weight: 700; }
.models { margin: .65rem 0 0; color: var(--muted); font-size: .82rem; }
.card-actions { display: flex; flex-wrap: wrap; gap: .55rem; align-items: center; }
.action { display: inline-flex; align-items: center; justify-content: center; min-height: 2.35rem; border: 1px solid var(--accent); padding: .45rem .75rem; background: transparent; color: var(--accent-dark); font-size: .8rem; font-weight: 750; text-decoration: none; cursor: pointer; }
.card-details { margin-top: .8rem; border-top: 1px solid var(--line); }
.card-details summary { display: flex; justify-content: space-between; gap: 1rem; padding: .8rem 0 0; color: var(--muted); cursor: pointer; font-size: .75rem; font-weight: 750; letter-spacing: .08em; list-style: none; text-transform: uppercase; }
.card-details summary::-webkit-details-marker { display: none; }
.card-details summary::after { content: "+"; color: var(--accent); font-size: 1rem; line-height: 1; }
.card-details[open] summary::after { content: "−"; }
.details-content { padding-top: .15rem; }
.empty { border: 1px dashed var(--line); padding: 2rem; color: var(--muted); text-align: center; }
.viewer { width: min(98vw, 118rem); height: min(96vh, 76rem); max-width: none; max-height: none; margin: auto; padding: 0; border: 1px solid #7d8984; background: #111918; color: white; box-shadow: 0 28px 90px rgba(0, 0, 0, .45); }
.viewer::backdrop { background: rgba(8, 16, 15, .82); backdrop-filter: blur(5px); }
.viewer-layout { display: grid; grid-template-rows: auto minmax(0, 1fr); height: 100%; }
.viewer-toolbar { display: grid; grid-template-columns: minmax(0, 1fr) auto auto; gap: 1rem; align-items: center; min-height: 4.5rem; border-bottom: 1px solid #3f4d49; padding: .65rem 1rem; background: #172522; }
.viewer-heading { min-width: 0; }
.viewer-heading strong { display: block; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-family: Georgia, serif; font-size: 1.15rem; font-weight: 500; }
.viewer-heading span { color: #b8c7c2; font-size: .75rem; }
.viewer-controls { display: flex; gap: .4rem; align-items: center; }
.viewer-button { min-width: 2.5rem; min-height: 2.5rem; border: 1px solid #65746f; background: #21332f; color: white; cursor: pointer; }
.viewer-button:hover { background: #2d4942; }
.zoom-value { min-width: 3.7rem; text-align: center; color: #d8e2df; font-variant-numeric: tabular-nums; font-size: .78rem; }
.viewer-links { display: flex; gap: .45rem; }
.viewer-links a { border: 1px solid #65746f; padding: .48rem .65rem; color: white; font-size: .75rem; text-decoration: none; }
.viewer-stage { position: relative; min-height: 0; overflow: auto; overscroll-behavior: contain; background: #0d1211; }
.viewer-canvas { min-width: 100%; min-height: 100%; display: grid; place-items: center; padding: 1rem 4.5rem; }
.viewer-image { display: block; width: auto; max-width: none; height: auto; background: white; box-shadow: 0 0 0 1px rgba(255,255,255,.18); user-select: none; }
.case-nav { position: fixed; top: 50%; z-index: 3; width: 3.25rem; height: 5rem; transform: translateY(-50%); border: 1px solid #82908c; background: rgba(23, 37, 34, .9); color: white; font-size: 1.8rem; cursor: pointer; }
.case-nav:hover { background: var(--accent); }
.case-nav.previous { left: 1.2rem; }
.case-nav.next { right: 1.2rem; }
@media (max-width: 760px) {
  .gallery-shell { width: min(100% - 1rem, 112rem); padding-top: .5rem; }
  .gallery-header { grid-template-columns: 1fr; gap: 1rem; }
  .case-total { border-left: 0; border-top: 3px solid var(--accent); padding: .75rem 0 0; }
  .viewer { width: 100vw; height: 100dvh; border: 0; }
  .viewer-toolbar { grid-template-columns: 1fr auto; gap: .5rem; }
  .viewer-controls { grid-column: 1 / -1; justify-content: center; order: 3; }
  .viewer-links a { display: none; }
  .viewer-canvas { padding: .5rem 2.8rem; }
  .case-nav { width: 2.5rem; height: 4rem; }
  .case-nav.previous { left: .2rem; }
  .case-nav.next { right: .2rem; }
}
@media (prefers-reduced-motion: reduce) {
  * { scroll-behavior: auto !important; transition: none !important; }
}
"""


GALLERY_SCRIPT = """
const cases = JSON.parse(document.getElementById("case-data").textContent);
const viewer = document.getElementById("case-viewer");
const viewerImage = document.getElementById("viewer-image");
const viewerCanvas = document.getElementById("viewer-canvas");
const viewerStage = document.getElementById("viewer-stage");
const viewerTitle = document.getElementById("viewer-title");
const viewerPosition = document.getElementById("viewer-position");
const svgLink = document.getElementById("viewer-svg-link");
const metadataLink = document.getElementById("viewer-metadata-link");
const zoomValue = document.getElementById("zoom-value");
let currentIndex = 0;
let zoom = 1;
let fitMode = false;
let pointerStart = null;

function viewerMetrics() {
  const style = getComputedStyle(viewerCanvas);
  const horizontalPadding = parseFloat(style.paddingLeft) + parseFloat(style.paddingRight);
  const verticalPadding = parseFloat(style.paddingTop) + parseFloat(style.paddingBottom);
  return {
    horizontalPadding,
    verticalPadding,
    usableWidth: Math.max(1, viewerStage.clientWidth - horizontalPadding),
    usableHeight: Math.max(1, viewerStage.clientHeight - verticalPadding),
  };
}

function applyZoom(nextZoom, preserveFit = false) {
  if (!preserveFit) fitMode = false;
  zoom = Math.max(0.25, Math.min(3, nextZoom));
  const metrics = viewerMetrics();
  const imageWidth = metrics.usableWidth * zoom;
  viewerImage.style.width = `${imageWidth}px`;
  viewerCanvas.style.width = `${Math.max(viewerStage.clientWidth, imageWidth + metrics.horizontalPadding)}px`;
  zoomValue.textContent = `${Math.round(zoom * 100)}%`;
}

function fitWholeCase() {
  if (!viewerImage.naturalWidth || !viewerImage.naturalHeight) return;
  fitMode = true;
  const metrics = viewerMetrics();
  const heightAtFullWidth = metrics.usableWidth
    * viewerImage.naturalHeight / viewerImage.naturalWidth;
  applyZoom(Math.min(1, metrics.usableHeight / heightAtFullWidth), true);
}

function showCase(index, updateHash = true) {
  if (!cases.length) return;
  currentIndex = (index + cases.length) % cases.length;
  const item = cases[currentIndex];
  viewerImage.src = item.svg;
  viewerImage.alt = `QA composition for ${item.id}`;
  viewerTitle.textContent = `FID ${item.fid} · ${item.id}`;
  viewerPosition.textContent = `${currentIndex + 1} / ${cases.length} · ${item.orthophoto}`;
  svgLink.href = item.svg;
  metadataLink.href = item.metadata;
  if (!viewer.open) viewer.showModal();
  applyZoom(1);
  viewerStage.scrollTo(0, 0);
  if (updateHash) history.replaceState(null, "", `#case=${encodeURIComponent(item.id)}`);
}

function moveCase(step) {
  showCase(currentIndex + step);
}

document.querySelectorAll("[data-open-case]").forEach((button) => {
  button.addEventListener("click", () => showCase(Number(button.dataset.openCase)));
});
document.getElementById("viewer-close").addEventListener("click", () => viewer.close());
document.querySelectorAll("[data-case-step]").forEach((button) => {
  button.addEventListener("click", () => moveCase(Number(button.dataset.caseStep)));
});
document.getElementById("zoom-in").addEventListener("click", () => applyZoom(zoom + 0.25));
document.getElementById("zoom-out").addEventListener("click", () => applyZoom(zoom - 0.25));
document.getElementById("zoom-width").addEventListener("click", () => applyZoom(1));
document.getElementById("zoom-fit").addEventListener("click", fitWholeCase);
viewerImage.addEventListener("load", () => {
  if (fitMode) fitWholeCase();
  else applyZoom(zoom, true);
  viewerStage.scrollTo(0, 0);
});
window.addEventListener("resize", () => {
  if (!viewer.open) return;
  if (fitMode) fitWholeCase();
  else applyZoom(zoom, true);
});

viewer.addEventListener("close", () => {
  history.replaceState(null, "", `${location.pathname}${location.search}`);
  viewerImage.removeAttribute("src");
});
viewer.addEventListener("click", (event) => {
  if (event.target === viewer) viewer.close();
});
viewer.addEventListener("keydown", (event) => {
  if (event.key === "ArrowLeft") moveCase(-1);
  if (event.key === "ArrowRight") moveCase(1);
  if (event.key === "+" || event.key === "=") applyZoom(zoom + 0.25);
  if (event.key === "-") applyZoom(zoom - 0.25);
  if (event.key === "0") applyZoom(1);
  if (event.key.toLowerCase() === "f") fitWholeCase();
});
viewerImage.addEventListener("pointerdown", (event) => {
  pointerStart = event.clientX;
});
viewerImage.addEventListener("pointerup", (event) => {
  if (pointerStart === null || zoom > 1) return;
  const distance = event.clientX - pointerStart;
  pointerStart = null;
  if (Math.abs(distance) > 60) moveCase(distance > 0 ? -1 : 1);
});

const hashMatch = decodeURIComponent(location.hash).match(/^#case=(.+)$/);
if (hashMatch) {
  const index = cases.findIndex((item) => item.id === hashMatch[1]);
  if (index >= 0) showCase(index, false);
}
"""


def render_gallery(
    qa_dir: Path,
    samples: list[PreparedSample],
    detections: list[Detection],
    consensuses: list[Consensus],
    segmentations: list[Segmentation],
    *,
    max_cases: int,
    dpi: int,
    chip_config: dict[str, Any] | None = None,
    model_names: Iterable[str] | None = None,
    imagery_config: dict[str, Any] | None = None,
    proposal_validation_config: dict[str, Any] | None = None,
    chip_guide_width_ratio: float = DEFAULT_CHIP_GUIDE_WIDTH_RATIO,
    chip_display_offset_m: float = 0.8,
    path_serializer: Callable[[Path], str] = project_relative_path,
) -> Path:
    """Render case SVGs and create a responsive offline review gallery."""
    qa_dir.mkdir(parents=True, exist_ok=True)
    display_models = _display_models(detections, model_names)
    map_columns, map_rows = _case_grid_dimensions(len(display_models))
    cards: list[str] = []
    cases: list[dict[str, object]] = []
    selected_samples = samples[:max_cases]
    orthophoto_label = _imagery_label(imagery_config)
    imagery_layer = str((imagery_config or {}).get("layer", "not specified"))
    imagery_metadata = {
        key: imagery_config.get(key)
        for key in (
            "provider",
            "product",
            "year",
            "layer",
            "service_url",
            "resolution_m",
            "attribution",
            "license",
            "published_at",
            "terms_url",
        )
        if imagery_config is not None and imagery_config.get(key) is not None
    }
    if imagery_metadata.get("service_url") is not None:
        imagery_metadata["service_url"] = redact_url(
            str(imagery_metadata["service_url"])
        )
    for case_index, sample in enumerate(selected_samples):
        case_dir = qa_dir / "cases" / sample.sample_id
        svg_path = case_dir / "summary.svg"
        png_path = case_dir / "summary.png"
        final_svg_path = case_dir / "final.svg"
        render_case(
            sample,
            detections,
            consensuses,
            segmentations,
            svg_path,
            dpi=dpi,
            chip_config=chip_config,
            model_names=display_models,
            imagery_config=imagery_config,
            proposal_validation_config=proposal_validation_config,
            chip_guide_width_ratio=chip_guide_width_ratio,
            chip_display_offset_m=chip_display_offset_m,
            preview_path=png_path,
        )
        render_final_panel(
            sample,
            detections,
            consensuses,
            segmentations,
            final_svg_path,
            dpi=dpi,
            proposal_validation_config=proposal_validation_config,
        )
        sample_detections = [
            item
            for item in detections
            if item.sample_id == sample.sample_id
        ]
        sample_consensus = [
            item
            for item in consensuses
            if item.sample_id == sample.sample_id
        ]
        sample_masks = [
            item
            for item in segmentations
            if item.sample_id == sample.sample_id
        ]
        chip_dimensions = [
            {
                "chip_id": chip.chip_id,
                "width_m": round(
                    chip.geometry.bounds[2] - chip.geometry.bounds[0],
                    3,
                ),
                "height_m": round(
                    chip.geometry.bounds[3] - chip.geometry.bounds[1],
                    3,
                ),
                "width_px": chip.width,
                "height_px": chip.height,
            }
            for chip in sorted(sample.chips, key=lambda item: item.chip_id)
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
        consensus_grade_counts = {
            grade: sum(
                _consensus_grade(
                    item,
                    validation_by_source,
                    proposal_by_id,
                    clear_proposal_score,
                )
                == grade
                for item in sample_consensus
            )
            for grade in CONSENSUS_GRADE_COLORS
        }
        proposal_mask_count = len(
            _proposal_mask_entries(
                sample_consensus,
                sample_detections,
                sample_masks,
                {
                    item.consensus_id: _consensus_grade(
                        item,
                        validation_by_source,
                        proposal_by_id,
                        clear_proposal_score,
                    )
                    for item in sample_consensus
                },
            )
        )
        metadata = {
            "sample_id": sample.sample_id,
            "source_fid": sample.seed.source_fid,
            "source_fids": [
                seed.source_fid for seed in sample.source_seeds
            ],
            "source_seed_ids": list(sample.source_seed_ids),
            "point": [sample.seed.point.x, sample.seed.point.y],
            "points": [
                [seed.point.x, seed.point.y]
                for seed in sample.source_seeds
            ],
            "grouping_type": sample.grouping_type,
            "grouping_id": sample.grouping_id,
            "building_count": len(sample.buildings),
            "chip_count": len(sample.chips),
            "chip_coverage_percent": round(_chip_coverage_percent(sample), 2),
            "chip_layout": _chip_layout_label(sample, chip_config),
            "chips": chip_dimensions,
            "orthophoto": imagery_metadata,
            "composition": {
                "svg": svg_path.name,
                "png_preview": png_path.name,
                "card_svg": final_svg_path.name,
                "language": "en",
                "layout": f"{map_columns + 1}x{map_rows}",
                "columns": map_columns + 1,
                "rows": map_rows,
                "map_columns": map_columns,
                "photointerpreted_point_panel": "chip_index",
                "chip_guide_width_ratio": chip_guide_width_ratio,
                "chip_display_offset_m": chip_display_offset_m,
            },
            "models_displayed": list(display_models),
            **(
                {
                    "seed_priority_reliability": (
                        sample.seed.priority_reliability
                    )
                }
                if sample.seed.priority_reliability is not None
                else {}
            ),
            "detections": [
                {
                    "id": item.detection_id,
                    "model": item.model,
                    "label": item.label,
                    "score": item.score,
                    "chip_id": item.chip_id,
                    "appearance": item.appearance,
                }
                for item in sample_detections
            ],
            "accepted_consensus": sum(
                item.accepted_for_segmentation for item in sample_consensus
            ),
            "consensus_grade_counts": consensus_grade_counts,
            "proposal_mask_count": proposal_mask_count,
            "masks_count": len(sample_masks),
            "installation_count": _installation_count(sample_masks),
            "masks": [
                {
                    "id": item.mask_id,
                    "segmenter": item.segmenter,
                    "installation_id": item.installation_id,
                    "area_m2": item.area_m2,
                    "prompt_area_m2": item.prompt_area_m2,
                    "axis_aligned_rectangularity": (
                        item.axis_aligned_rectangularity
                    ),
                    "rotated_rectangularity": item.rotated_rectangularity,
                    "boundary_complexity": item.boundary_complexity,
                    "mask_to_prompt_area_ratio": (
                        item.mask_to_prompt_area_ratio
                    ),
                    "prompt_overlap_fraction": item.prompt_overlap_fraction,
                    "box_like_flag": item.box_like_flag,
                    **(
                        {
                            "seed_priority_distance_m": (
                                item.seed_centroid_distance_m
                            ),
                            "seed_priority_rank": item.result_rank,
                            "seed_priority_first": item.is_primary,
                        }
                        if item.seed_centroid_distance_m is not None
                        else {}
                    ),
                    "raw_mask_path": (
                        path_serializer(item.raw_mask_path)
                        if item.raw_mask_path
                        else None
                    ),
                }
                for item in sample_masks
            ],
        }
        case_dir.mkdir(parents=True, exist_ok=True)
        with (case_dir / "metadata.yaml").open("w", encoding="utf-8") as stream:
            yaml.safe_dump(metadata, stream, sort_keys=False, allow_unicode=True)
        model_counts = {
            model: sum(item.model == model for item in sample_detections)
            for model in display_models
        }
        model_count_label = " | ".join(
            f"{MODEL_LABELS.get(model, model)} {model_counts[model]}"
            for model in display_models
        )
        light_surface_count = sum(
            bool(item.appearance.get("light_surface_flag"))
            for item in sample_detections
        )
        relative_base = f"cases/{sample.sample_id}"
        source_label = (
            f"FID {sample.seed.source_fid}"
            if len(sample.source_seeds) == 1
            else _count_label(
                len(sample.source_seeds),
                "source seed",
                "source seeds",
            )
        )
        chip_dimension_label = " · ".join(
            f"{html.escape(str(item['chip_id']))}: "
            f"{item['width_m']:g}×{item['height_m']:g} m · "
            f"{item['width_px']}×{item['height_px']} px"
            for item in chip_dimensions
        )
        cases.append(
            {
                "id": sample.sample_id,
                "fid": sample.seed.source_fid,
                "fids": [seed.source_fid for seed in sample.source_seeds],
                "svg": f"{relative_base}/summary.svg",
                "png": f"{relative_base}/summary.png",
                "thumbnail": f"{relative_base}/final.svg",
                "metadata": f"{relative_base}/metadata.yaml",
                "orthophoto": orthophoto_label,
            }
        )
        cards.append(
            f"""
            <article class="case-card">
              <button class="case-thumb" type="button" data-open-case="{case_index}"
                      aria-label="Open full viewer for {len(sample.source_seeds)} source seed(s)">
                <span class="thumb-frame">
                  <img loading="lazy" src="{relative_base}/final.svg"
                       alt="Graded proposal masks for {html.escape(sample.sample_id)}">
                </span>
              </button>
              <div class="card-body">
                <div class="card-actions">
                  <a class="action" href="{relative_base}/summary.svg" target="_blank">Full composition</a>
                  <a class="action" href="{relative_base}/metadata.yaml">Metadata</a>
                </div>
                <details class="card-details">
                  <summary><span>Case {case_index + 1:02d} · {source_label}</span><span>Details</span></summary>
                  <div class="details-content">
                    <p class="sample-id">{html.escape(sample.sample_id)}</p>
                    <div class="metrics">
                      <span class="metric">{consensus_grade_counts['green']} green · {consensus_grade_counts['orange']} orange · {consensus_grade_counts['red']} red</span>
                      <span class="metric">{_count_label(proposal_mask_count, 'proposal mask', 'proposal masks')}</span>
                      <span class="metric">{_count_label(_installation_count(sample_masks), 'installation candidate', 'installation candidates')}</span>
                      <span class="metric">{_chip_coverage_percent(sample):.0f}% context coverage</span>
                    </div>
                    <p class="models">{html.escape(model_count_label)} · {_count_label(len(sample.chips), 'chip', 'chips')} · {_count_label(light_surface_count, 'bright surface', 'bright surfaces')}</p>
                    <p class="models">{chip_dimension_label}</p>
                  </div>
                </details>
              </div>
            </article>
            """
        )
    case_json = json.dumps(cases, ensure_ascii=False).replace("</", "<\\/")
    empty_state = (
        "<p class=\"empty\">No cases were selected for display.</p>"
        if not cards
        else ""
    )
    gallery = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>salabret · case gallery</title><style>{GALLERY_STYLE}</style></head>
<body><main class="gallery-shell">
  <header class="gallery-header">
    <div><p class="eyebrow">salabret · visual review</p>
      <h1>Photovoltaic case gallery</h1>
      <p class="intro">Each card shows native proposal masks colored by a non-authoritative automatic
      grade; human review may accept red or remove green. Select an image to inspect the complete vector
      composition and navigate between cases. Orthophoto: {html.escape(orthophoto_label)};
      layer: {html.escape(imagery_layer)}. The gold star appears only in the chip index and marks the
      photointerpreted source point, not ground truth.</p></div>
    <div class="case-total"><strong>{len(cases)}</strong><span>{'case available' if len(cases) == 1 else 'cases available'}</span></div>
  </header>
  <section class="case-grid" aria-label="Analysed cases">{''.join(cards)}</section>{empty_state}
</main>
<dialog class="viewer" id="case-viewer" aria-labelledby="viewer-title">
  <div class="viewer-layout">
    <header class="viewer-toolbar">
      <div class="viewer-heading"><strong id="viewer-title">Case</strong><span id="viewer-position"></span></div>
      <div class="viewer-controls" aria-label="Zoom controls">
        <button class="viewer-button" id="zoom-out" type="button" aria-label="Zoom out">−</button>
        <span class="zoom-value" id="zoom-value">100%</span>
        <button class="viewer-button" id="zoom-in" type="button" aria-label="Zoom in">+</button>
        <button class="viewer-button" id="zoom-width" type="button" aria-label="Fit case to viewport width">Width</button>
        <button class="viewer-button" id="zoom-fit" type="button" aria-label="Fit whole case to viewport">Fit</button>
      </div>
      <div class="viewer-links">
        <a id="viewer-svg-link" target="_blank">Editable SVG</a>
        <a id="viewer-metadata-link">Metadata</a>
        <button class="viewer-button" id="viewer-close" type="button" aria-label="Close">×</button>
      </div>
    </header>
    <section class="viewer-stage" id="viewer-stage" aria-live="polite">
      <button class="case-nav previous" type="button" data-case-step="-1" aria-label="Previous case">‹</button>
      <div class="viewer-canvas" id="viewer-canvas"><img class="viewer-image" id="viewer-image" alt=""></div>
      <button class="case-nav next" type="button" data-case-step="1" aria-label="Next case">›</button>
    </section>
  </div>
</dialog>
<script id="case-data" type="application/json">{case_json}</script>
<script>{GALLERY_SCRIPT}</script></body></html>"""
    index_path = qa_dir / "index.html"
    index_path.write_text(gallery, encoding="utf-8")
    return index_path
