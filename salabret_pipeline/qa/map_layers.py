"""Draw ortho, seed, context and scale layers in native coordinates."""

from __future__ import annotations

from typing import Any, Iterable
import matplotlib.patheffects as path_effects
import numpy as np
import rasterio
from matplotlib.axes import Axes
from matplotlib.patches import Polygon as PolygonPatch
from shapely.affinity import translate
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union
from ..types import PreparedSample

from .style import CHIP_COLORS, ORIGIN_COLOR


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
