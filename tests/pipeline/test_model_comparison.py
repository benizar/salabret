"""Tests for reproducible additional-model comparisons."""

from pathlib import Path

import numpy as np
import pytest
import rasterio
import yaml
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
import salabret_pipeline.model_comparison as comparison_module
from salabret_pipeline.project import ProjectContext, RunSpec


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


def test_model_comparison_requires_a_selected_model(tmp_path: Path) -> None:
    """Comparison configuration comes from the selected project only."""
    context = initialize_project(
        "comparison-config",
        projects_root=tmp_path / "projects",
    )

    with pytest.raises(ValueError, match="Select at least one model"):
        run_model_comparison(context, models=())


def test_comparison_builds_canonical_variants_with_one_seed_selection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Proposal and evidence variants share selection without mutating production."""
    context = initialize_project("compare-trees", projects_root=tmp_path / "projects")
    context = context.with_overrides({
        "pipeline": {
            "models": ["agademer", "owlv2"],
            "model_roles": {"proposal": ["agademer"], "validator": [], "evidence": ["owlv2"]},
            "vocabulary": {"positive_labels": ["tree canopy"], "negative_labels": ["shadow"]},
        },
        "selection": {"strategy": "random", "random_seed": 42},
    })
    original = context.config_sha256
    runs: list[tuple[ProjectContext, RunSpec]] = []

    def fake_run(variant: ProjectContext, spec: RunSpec) -> dict[str, object]:
        runs.append((variant, spec))
        output = variant.configured_path("test_output_dir") / spec.run_id
        output.mkdir(parents=True)
        path = output / "run.yaml"
        path.write_text(yaml.safe_dump({
            "run": {"duration_s": 2.5},
            "models": {name: {"status": "ok"} for name in spec.model_names},
            "hardware": {"peak_process_memory_bytes": 1024},
        }), encoding="utf-8")
        return {"manifest_path": path, "sample_count": 3, "mask_count": 4}

    monkeypatch.setattr(comparison_module, "run_project", fake_run)
    result = run_model_comparison(
        context, models=("agademer", "owlv2"), count=3, source_fids=(2, 5, 8),
    )
    assert len(runs) == 2
    assert all(spec.run_kind == "project_test" for _variant, spec in runs)
    assert all(spec.source_fids == (2, 5, 8) and spec.random_seed == 42 for _variant, spec in runs)
    assert runs[0][1].model_names == ("agademer",)
    assert runs[1][1].model_names == ("agademer", "owlv2")
    assert context.config_sha256 == original
    assert not (context.layout.dist_dir / "run.yaml").exists()
    summary = result["summary"]
    assert summary["source_attributes_are_ground_truth"] is False
    assert summary["models"]["owlv2"]["proposal_models"] == ["agademer"]
    assert summary["models"]["owlv2"]["hardware"]["peak_process_memory_bytes"] == 1024
    assert (result["output_dir"] / "comparison.csv").is_file()
    with pytest.raises(FileExistsError):
        run_model_comparison(context, models=("agademer", "owlv2"))
