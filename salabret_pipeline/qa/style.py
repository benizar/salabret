"""Shared model labels, colours and figure layout settings."""

from __future__ import annotations

from ..grading import CONSENSUS_GRADE_COLORS
from ..model_catalog import list_model_definitions


MODEL_ORDER = tuple(item.name for item in list_model_definitions())


MODEL_LABELS = {
    key: label
    for item in list_model_definitions()
    for key, label in (
        (item.name, item.label),
        (f"{item.name}_crop", f"{item.label} group validation"),
    )
}


DETECTION_COLOR = "#E6194B"


VALIDATION_ACCEPTED_COLOR = CONSENSUS_GRADE_COLORS["green"]


VALIDATION_REJECTED_COLOR = CONSENSUS_GRADE_COLORS["red"]


CHIP_COLORS = ("#0072B2", "#E69F00", "#009E73", "#CC79A7")


ORIGIN_COLOR = "#b47736"


MASK_FILL_COLOR = "#edb353"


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
