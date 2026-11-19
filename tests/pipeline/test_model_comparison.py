"""Tests for reproducible additional-model comparisons."""

from pathlib import Path

import numpy as np
import pytest
import rasterio
from affine import Affine
from shapely.geometry import Point, box

from salabret_pipeline.model_comparison import (
    contrastive_score_summary,
    detection_overlap_summary,
    fixed_context_crop,
    run_model_comparison,
)
from salabret_pipeline.project import initialize_project
from salabret_pipeline.types import PreparedSample, Seed


def test_contrastive_summary_keeps_positive_and_confuser_maxima() -> None:
    """Different validator score scales must remain visible in diagnostics."""
    result = contrastive_score_summary(
        ["solar panel array", "roof shadow", "solar panel array"],
        [0.12, 0.20, 0.18],
        positive_labels=("solar panel array",),
    )

    assert result["positive_score"] == 0.18
    assert result["negative_score"] == 0.20
    assert result["positive_negative_ratio"] == pytest.approx(0.9)


def test_fixed_context_crop_preserves_physical_size_at_an_edge(
    tmp_path: Path,
) -> None:
    """A 60 m comparison window should shift, rather than shrink, at an edge."""
    path = tmp_path / "context.tif"
    transform = Affine(0.25, 0, 100, 0, -0.25, 228)
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=512,
        height=512,
        count=3,
        dtype="uint8",
        crs="EPSG:25831",
        transform=transform,
    ) as destination:
        destination.write(np.zeros((3, 512, 512), dtype=np.uint8))
    sample = PreparedSample(
        seed=Seed("seed-1", 1, Point(102, 226)),
        context_path=path,
        context_geometry=box(100, 100, 228, 228),
        buildings=(),
        chips=(),
    )

    crop, crop_transform = fixed_context_crop(
        sample,
        box(101, 225, 103, 227),
        context_size_m=60,
    )

    assert crop.size == (240, 240)
    assert crop_transform * (0, 0) == (100.0, 228.0)


def test_non_overlapping_detector_score_is_not_reported_as_support() -> None:
    """A high-confidence box elsewhere in the context must have support score zero."""
    result = detection_overlap_summary(
        box(0, 0, 2, 2),
        [(box(10, 10, 12, 12), 0.95)],
        iom_threshold=0.2,
    )

    assert result["max_iom"] == 0.0
    assert result["matching_score"] == 0.0
    assert result["accepted_exploratory"] is False


def test_model_comparison_rejects_unknown_models_before_loading_data(
    tmp_path: Path,
) -> None:
    """A typo must not trigger downloads or model initialization."""
    context = initialize_project(
        "comparison-test",
        projects_root=tmp_path / "projects",
    )
    with pytest.raises(ValueError, match="Unsupported comparison models"):
        run_model_comparison(context, models=("unknown",))


def test_model_comparison_requires_project_settings(tmp_path: Path) -> None:
    """Comparison configuration comes from the selected project only."""
    context = initialize_project(
        "comparison-config",
        projects_root=tmp_path / "projects",
    )

    with pytest.raises(ValueError, match="missing model_comparison"):
        run_model_comparison(context, models=())
