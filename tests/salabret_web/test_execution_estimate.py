"""Focused tests for honest project execution estimates."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from shapely.geometry import Point
import yaml

from salabret_pipeline.project import ProjectContext, RunSpec, initialize_project
from salabret_pipeline.types import Seed
from salabret_web.projects import preflight_project


def _target_context(projects_root: Path) -> ProjectContext:
    """Create one valid managed target project using CPU and SolarSeg."""
    context = initialize_project(
        "target",
        projects_root=projects_root,
        imagery_source="wms",
    )
    config = context.config
    config["pipeline"]["models"] = ["solarseg"]
    config["pipeline"]["model_roles"] = {
        "proposal": ["solarseg"],
        "validator": [],
        "evidence": [],
    }
    config["run"]["device"] = "cpu"
    context = ProjectContext(context.layout, config)
    context.layout.config_path.write_text(
        yaml.safe_dump(config, sort_keys=False),
        encoding="utf-8",
    )
    return context


def _write_run(
    projects_root: Path,
    slug: str,
    *,
    duration_s: object,
    seed_count: object,
    models: object = None,
    device: object = "cpu",
    prepare_only: object = False,
    completed_at: object = "2026-08-30T10:00:00+00:00",
) -> None:
    """Write one direct immutable project manifest for estimator tests."""
    project_root = projects_root / slug
    output_dir = project_root / "dist"
    output_dir.mkdir(parents=True)
    (project_root / "project.yaml").write_text(
        "schema_version: 1\n",
        encoding="utf-8",
    )
    manifest: dict[str, Any] = {
        "run": {
            "run_kind": "project",
            "completed_at": completed_at,
            "duration_s": duration_s,
            "device_requested": device,
            "models_requested": ["solarseg"] if models is None else models,
            "prepare_only": prepare_only,
        },
        "source": {"selected_seed_count": seed_count},
    }
    (output_dir / "run.yaml").write_text(
        yaml.safe_dump(manifest, sort_keys=False),
        encoding="utf-8",
    )


def _preflight(
    context: ProjectContext,
    monkeypatch: pytest.MonkeyPatch,
    *,
    selected_seed_count: int,
) -> dict[str, Any]:
    """Run preflight with deterministic in-memory seeds."""
    seed = Seed("seed-1", 1, Point(0, 0))
    monkeypatch.setattr(
        "salabret_web.project_services.preflight.load_seed_candidates",
        lambda *_args, **_kwargs: [seed],
    )
    monkeypatch.setattr(
        "salabret_web.project_services.preflight.select_seeds",
        lambda *_args, **_kwargs: [seed] * selected_seed_count,
    )
    return preflight_project(context, RunSpec.from_config(context.config))


def test_execution_estimate_does_not_invent_total_without_history(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No comparable history leaves all total-duration fields unavailable."""
    context = _target_context(tmp_path / "projects")

    result = _preflight(context, monkeypatch, selected_seed_count=4)

    estimate = result["execution_estimate"]
    assert estimate["selected_seed_count"] == 4
    assert estimate["method"] == "historical_per_seed"
    assert estimate["status"] == "unavailable_no_comparable_runs"
    assert estimate["estimated_duration_s"] is None
    assert estimate["estimated_duration_range_s"] is None
    assert estimate["comparable_run_count"] == 0
    assert estimate["remote_pacing"]["status"] == "not_applicable"
    assert "no es pot estimar" in estimate["message_ca"]


def test_execution_estimate_projects_one_comparable_run_per_seed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One matching run produces a transparent point projection and flat range."""
    projects_root = tmp_path / "projects"
    context = _target_context(projects_root)
    _write_run(projects_root, "history", duration_s=100, seed_count=10)

    estimate = _preflight(
        context,
        monkeypatch,
        selected_seed_count=4,
    )["execution_estimate"]

    assert estimate["status"] == "available"
    assert estimate["comparable_run_count"] == 1
    assert estimate["historical_rate_s_per_seed"] == {
        "central": 10.0,
        "minimum_observed": 10.0,
        "maximum_observed": 10.0,
        "central_method": "median",
    }
    assert estimate["estimated_duration_s"] == 40.0
    assert estimate["estimated_duration_range_s"] == {
        "minimum": 40.0,
        "maximum": 40.0,
        "basis": "minimum_and_maximum_observed_per_seed_rates",
    }


def test_execution_estimate_uses_exact_config_project_test_calibrations(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Completed 5/25-seed tests can calibrate their unchanged project."""
    context = _target_context(tmp_path / "projects")
    test_output = context.root / "sandbox" / "tests" / "five-seed"
    test_output.mkdir(parents=True)
    (test_output / "run.yaml").write_text(
        yaml.safe_dump(
            {
                "run": {
                    "run_kind": "project_test",
                    "completed_at": "2026-08-31T10:00:00+00:00",
                    "duration_s": 100,
                    "device_requested": "cpu",
                    "models_requested": ["solarseg"],
                    "prepare_only": False,
                    "project_config_sha256": context.config_sha256,
                },
                "source": {"selected_seed_count": 5},
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )

    estimate = _preflight(
        context,
        monkeypatch,
        selected_seed_count=25,
    )["execution_estimate"]

    assert estimate["comparable_run_count"] == 1
    assert estimate["estimated_duration_s"] == 500.0


def test_execution_estimate_uses_median_and_observed_rate_range(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Multiple matching runs expose median, minimum, and maximum seed rates."""
    projects_root = tmp_path / "projects"
    context = _target_context(projects_root)
    _write_run(projects_root, "fast", duration_s=50, seed_count=10)
    _write_run(projects_root, "middle", duration_s=100, seed_count=10)
    _write_run(projects_root, "slow", duration_s=300, seed_count=10)

    estimate = _preflight(
        context,
        monkeypatch,
        selected_seed_count=4,
    )["execution_estimate"]

    assert estimate["comparable_run_count"] == 3
    assert estimate["historical_rate_s_per_seed"] == {
        "central": 10.0,
        "minimum_observed": 5.0,
        "maximum_observed": 30.0,
        "central_method": "median",
    }
    assert estimate["historical_projection_s"] == {
        "central": 40.0,
        "minimum": 20.0,
        "maximum": 120.0,
    }
    assert estimate["estimated_duration_range_s"]["minimum"] == 20.0
    assert estimate["estimated_duration_range_s"]["maximum"] == 120.0


def test_execution_estimate_excludes_mismatched_models_and_device(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only the exact requested model set and requested device are comparable."""
    projects_root = tmp_path / "projects"
    context = _target_context(projects_root)
    _write_run(
        projects_root,
        "other-model",
        duration_s=100,
        seed_count=10,
        models=["solarseg", "owlv2"],
    )
    _write_run(
        projects_root,
        "other-device",
        duration_s=100,
        seed_count=10,
        device="cuda",
    )

    estimate = _preflight(
        context,
        monkeypatch,
        selected_seed_count=4,
    )["execution_estimate"]

    assert estimate["comparable_run_count"] == 0
    assert estimate["estimated_duration_s"] is None


def test_execution_estimate_ignores_malformed_and_incomplete_manifests(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Bad YAML and invalid required metrics cannot contaminate history."""
    projects_root = tmp_path / "projects"
    context = _target_context(projects_root)
    malformed_dir = projects_root / "malformed"
    (malformed_dir / "dist").mkdir(parents=True)
    (malformed_dir / "project.yaml").write_text(
        "schema_version: 1\n",
        encoding="utf-8",
    )
    (malformed_dir / "dist" / "run.yaml").write_text(
        "run: [\n",
        encoding="utf-8",
    )
    _write_run(
        projects_root,
        "bad-duration",
        duration_s="unknown",
        seed_count=10,
    )
    _write_run(
        projects_root,
        "not-completed",
        duration_s=100,
        seed_count=10,
        completed_at=None,
    )
    outside_root = tmp_path / "outside"
    _write_run(outside_root, "external", duration_s=10, seed_count=10)
    linked_project = projects_root / "linked-output"
    linked_project.mkdir()
    (linked_project / "project.yaml").write_text(
        "schema_version: 1\n",
        encoding="utf-8",
    )
    (linked_project / "dist").symlink_to(
        outside_root / "external" / "dist",
        target_is_directory=True,
    )
    _write_run(projects_root, "valid", duration_s=120, seed_count=10)

    estimate = _preflight(
        context,
        monkeypatch,
        selected_seed_count=5,
    )["execution_estimate"]

    assert estimate["comparable_run_count"] == 1
    assert estimate["estimated_duration_s"] == 60.0


def test_execution_estimate_exposes_tarragona_scale_wfs_pacing_budget(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No-reuse WFS pacing is labelled as a ceiling, never a duration floor."""
    context = _target_context(tmp_path / "projects")
    context.config["pipeline"]["parcels"].update(
        {
            "enabled": True,
            "service_url": "https://example.test/wfs",
            "type_name": "cp:CadastralParcel",
            "request_interval_s": 1.0,
        }
    )

    estimate = _preflight(
        context,
        monkeypatch,
        selected_seed_count=19_289,
    )["execution_estimate"]

    pacing = estimate["remote_pacing"]
    assert estimate["estimated_duration_s"] is None
    assert pacing["status"] == "available"
    assert pacing["maximum_base_pacing_s"] == 19_289.0
    assert pacing["pacing_ceiling_only"] is True
    assert pacing["spatial_reuse"] is True
    assert pacing["cache_assumption"] == "cold"
    assert pacing["services"] == [
        {
            "service": "parcel_wfs",
            "request_count_ceiling": 19_289,
            "request_interval_s": 1.0,
            "maximum_base_pacing_s": 19_289.0,
            "basis": "one_request_per_seed_without_spatial_reuse",
        }
    ]
    assert "5 h 21 min 29 s" in estimate["message_ca"]
    assert "com a màxim" in estimate["message_ca"]
