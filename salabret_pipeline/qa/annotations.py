"""Measure and place figure callouts without obscuring neighbouring labels."""

from __future__ import annotations

from typing import Any, Iterable
import numpy as np
from matplotlib.axes import Axes
from matplotlib.transforms import Bbox
from shapely.geometry.base import BaseGeometry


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
