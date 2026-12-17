"""Compose summary and mask-result panels from cartographic layers and evidence."""

from __future__ import annotations

import textwrap
from typing import Any
from matplotlib.axes import Axes
from matplotlib.patches import FancyBboxPatch
from matplotlib.transforms import Bbox
from shapely.geometry.base import BaseGeometry
from ..grading import CONSENSUS_GRADE_COLORS
from ..types import Consensus, PreparedSample, Segmentation

from .annotations import _place_callout
from .evidence import _figure_imagery_label, _priority_prefix
from .map_layers import (
    _chip_coverage_percent,
    _chip_layout_label,
    _draw_scale,
    _fill,
    _outline,
)
from .style import MASK_FILL_COLOR, MAX_PANEL_CALLOUTS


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
        "Brown star: source point in chip index only.",
        transform=axis.transAxes,
        ha="left",
        va="top",
        fontsize=8.1,
        linespacing=1.25,
        color=muted,
    )


def _draw_proposal_mask_results(
    axis: Axes,
    entries: list[
        tuple[Consensus, BaseGeometry, str, float | None, Segmentation | None, str]
    ],
    bounds: tuple[float, ...],
) -> None:
    """Use fish-gold interiors and keep confidence encoded in borders and labels."""
    _draw_scale(axis, bounds)
    for _, geometry, _, _, _, grade in entries:
        _fill(
            axis,
            geometry,
            color=MASK_FILL_COLOR,
            alpha=0.38,
            zorder=7,
        )
        _outline(axis, geometry, color=CONSENSUS_GRADE_COLORS[grade], linewidth=1.5, zorder=8)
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
