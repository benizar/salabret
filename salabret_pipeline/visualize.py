"""Public entry points for headless visual QA and the portable gallery."""

from __future__ import annotations

from .qa.figures import render_case, render_final_panel
from .qa.gallery import GALLERY_SCRIPT, GALLERY_STYLE, render_gallery
from .qa.style import (
    CHIP_COLORS,
    DEFAULT_CHIP_GUIDE_WIDTH_RATIO,
    DETECTION_COLOR,
    DETECTION_LABELS,
    FIGURE_PRODUCT_LABELS,
    MASK_FILL_COLOR,
    MAX_PANEL_CALLOUTS,
    MODEL_LABELS,
    MODEL_ORDER,
    ORIGIN_COLOR,
    SUMMARY_COLUMN_WSPACE,
    VALIDATION_ACCEPTED_COLOR,
    VALIDATION_LABELS,
    VALIDATION_REJECTED_COLOR,
)

__all__ = [
    "CHIP_COLORS",
    "DEFAULT_CHIP_GUIDE_WIDTH_RATIO",
    "DETECTION_COLOR",
    "DETECTION_LABELS",
    "FIGURE_PRODUCT_LABELS",
    "GALLERY_SCRIPT",
    "GALLERY_STYLE",
    "MASK_FILL_COLOR",
    "MAX_PANEL_CALLOUTS",
    "MODEL_LABELS",
    "MODEL_ORDER",
    "ORIGIN_COLOR",
    "SUMMARY_COLUMN_WSPACE",
    "VALIDATION_ACCEPTED_COLOR",
    "VALIDATION_LABELS",
    "VALIDATION_REJECTED_COLOR",
    "render_case",
    "render_final_panel",
    "render_gallery",
]
