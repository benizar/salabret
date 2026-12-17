"""Exercise Make's operation routing without starting jobs or downloading data."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Any

import pytest
import yaml

from salabret_pipeline.project import ProjectContext, REPOSITORY_ROOT
from salabret_pipeline.project_test import load_project_test


def _run_make(
    tmp_path: Path, target: str, **variables: str,
) -> tuple[subprocess.CompletedProcess[str], list[dict[str, Any]]]:
    """Run the actual Make recipes with a recording Compose executable."""
    recorder = tmp_path / "compose.py"
    log = tmp_path / "calls.jsonl"
    recorder.write_text(
        "import json, os, sys\n"
        "with open(os.environ['SALABRET_TEST_CALLS'], 'a') as stream:\n"
        "    stream.write(json.dumps({'args': sys.argv[1:], 'env': {\n"
        "        key: os.environ.get(key) for key in (\n"
        "            'SALABRET_PORT', 'SALABRET_WEB_CONFIG',\n"
        "            'SALABRET_CONTAINER_PORT')}}) + '\\n')\n",
        encoding="utf-8",
    )
    environment = dict(os.environ)
    for key in ("MAKEFLAGS", "MFLAGS", "MAKEOVERRIDES", "MAKELEVEL"):
        environment.pop(key, None)
    environment["SALABRET_TEST_CALLS"] = str(log)
    result = subprocess.run(
        [shutil.which("make") or "make", "--no-print-directory", target,
         f"COMPOSE={sys.executable} {recorder}",
         *(f"{key}={value}" for key, value in variables.items())],
        cwd=REPOSITORY_ROOT, env=environment, capture_output=True, text=True,
        timeout=30, check=False,
    )
    calls = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
    return result, calls


@pytest.mark.parametrize("service,web", [
    ("segmentation-cpu", "web"), ("segmentation", "web-gpu"),
])
def test_up_waits_for_correct_service_and_preserves_port_configuration(
    tmp_path: Path, service: str, web: str,
) -> None:
    """CPU/GPU selection and custom ports must reach the actual service recipe."""
    result, calls = _run_make(
        tmp_path, "up", SERVICE=service, PORT="8765",
        WEB_CONFIG="custom.yaml", WEB_CONTAINER_PORT="8766",
    )
    assert result.returncode == 0, result.stderr
    assert calls[0]["args"] == [
        "up", "--detach", "--no-build", "--wait", "--wait-timeout", "120", web,
    ]
    assert calls[0]["env"] == {
        "SALABRET_PORT": "8765", "SALABRET_WEB_CONFIG": "custom.yaml",
        "SALABRET_CONTAINER_PORT": "8766",
    }


def test_down_includes_gpu_profile_without_removing_data(tmp_path: Path) -> None:
    """Down must cover either web service and never request volume removal."""
    result, calls = _run_make(tmp_path, "down")
    assert result.returncode == 0, result.stderr
    assert calls[0]["args"] == ["--profile", "gpu", "down"]


@pytest.mark.parametrize("target", ["mission", "mission-init", "mission-test"])
def test_mission_operations_reject_missing_project_before_launching(
    tmp_path: Path, target: str,
) -> None:
    """A missing mission must fail before any container or job is launched."""
    result, calls = _run_make(tmp_path, target, PROJECT="")
    assert result.returncode != 0
    assert "PROJECT" in result.stderr
    assert calls == []


def test_generic_mission_test_forwards_overrides_without_class_assumptions(
    tmp_path: Path,
) -> None:
    """A generic mission's identity and sample controls must survive Make."""
    result, calls = _run_make(
        tmp_path, "mission-test", PROJECT="trees", COUNT="7",
        TEST_RUN_ID="trial-7", PREPARE_ONLY="1", DEVICE="cpu",
    )
    assert result.returncode == 0, result.stderr
    args = calls[0]["args"]
    assert args[args.index("salabret") + 1:] == [
        "project", "test", "trees", "--test-config", "tests/smoke/test.yaml",
        "--device", "cpu", "--run-id", "trial-7", "--count", "7", "--prepare-only",
    ]
    assert "--overwrite" not in args


@pytest.mark.parametrize("samples", ["5", "25"])
def test_vila_seca_shortcuts_use_the_matching_versioned_test(
    tmp_path: Path, samples: str,
) -> None:
    """The named shortcut must execute the municipal fixture via the normal CLI."""
    result, calls = _run_make(tmp_path, "vila-seca-test", SAMPLES=samples)
    assert result.returncode == 0, result.stderr
    args = calls[0]["args"]
    assert args[args.index("salabret") + 1:args.index("--device")] == [
        "project", "test", "tarragona", "--test-config",
        f"tests/vila-seca-{samples}/test.yaml",
    ]


def test_unknown_vila_seca_sample_size_never_launches_a_job(tmp_path: Path) -> None:
    """A typo cannot quietly start another size or a full provincial job."""
    result, calls = _run_make(tmp_path, "vila-seca-test", SAMPLES="250")
    assert result.returncode != 0
    assert calls == []


@pytest.mark.parametrize("target", ["vila-seca-review", "vila-seca-export"])
def test_review_and_export_keep_an_explicit_trial_identity(
    tmp_path: Path, target: str,
) -> None:
    """A custom run ID cannot silently fall back to the default sample result."""
    workspace = tmp_path / "review.gpkg"
    workspace.touch()
    result, calls = _run_make(
        tmp_path, target, SAMPLES="25", TEST_RUN_ID="my-trial",
        RUN_DIR=str(tmp_path), REVIEW_WORKSPACE=str(workspace),
    )
    assert result.returncode == 0, result.stderr
    assert '--workspace' in calls[0]["args"]
    assert str(workspace) in calls[0]["args"]
    # Separately inspect the expansion of RUN_DIR: the real recipes (not a
    # duplicated Python path builder) must select the caller's run identity.
    result = subprocess.run(
        ["make", "--no-print-directory", "-n", target, "SAMPLES=25",
         "TEST_RUN_ID=my-trial", "COMPOSE=echo"],
        cwd=REPOSITORY_ROOT, capture_output=True, text=True, check=False,
    )
    assert "projects/tarragona/sandbox/tests/my-trial/review.gpkg" in result.stdout
    if target.endswith("export"):
        assert "--reviewed-only" in calls[0]["args"]


def test_external_masks_can_be_consolidated_without_a_mission(tmp_path: Path) -> None:
    """Standalone consolidation must not depend on a pipeline project."""
    result, calls = _run_make(
        tmp_path, "consolidate", PROJECT="", INPUTS="trees.geojson", CRS="EPSG:32618",
    )
    assert result.returncode == 0, result.stderr
    args = calls[0]["args"]
    assert args[args.index("salabret") + 1:] == [
        "masks", "consolidate", "trees.geojson", "--target-crs", "EPSG:32618",
        "--output-dir", "dist/consolidated",
    ]


def test_missing_review_workspace_cannot_create_an_empty_database(tmp_path: Path) -> None:
    """An export aimed at the wrong result must fail before opening SQLite."""
    result, calls = _run_make(
        tmp_path, "mission-export", REVIEW_WORKSPACE=str(tmp_path / "absent.gpkg"),
    )
    assert result.returncode != 0
    assert calls == []


def test_complete_project_transfer_uses_separate_cli_operations(tmp_path: Path) -> None:
    """Transport must not accidentally invoke the reviewed-geometry export."""
    result, calls = _run_make(tmp_path, "export", PROJECT="trees")
    assert result.returncode == 0, result.stderr
    args = calls[0]["args"]
    assert args[args.index("salabret") + 1:] == [
        "project", "export", "trees", "--output", "dist/transfers/trees.salabret.zip",
        '--mode', 'reference', '--web-config', 'salabret-web.yaml',
    ]
    archive = tmp_path / "trees.zip"
    archive.touch()
    result, calls = _run_make(tmp_path, "import", ARCHIVE=str(archive))
    assert result.returncode == 0, result.stderr
    args = calls[-1]["args"]
    assert args[args.index("salabret") + 1:] == ['project','import',str(archive),'--web-config','salabret-web.yaml']


def test_model_comparison_forwards_explicit_models_and_selection(tmp_path: Path) -> None:
    """Make must not substitute a fixed list or a photovoltaic baseline."""
    result, calls = _run_make(
        tmp_path, "compare-models", PROJECT="trees", MODELS="trees-small trees-large",
        COUNT="3", RUN_ID="canopies", DEVICE="cpu",
    )
    assert result.returncode == 0, result.stderr
    args = calls[0]["args"]
    assert args[args.index("salabret") + 1:] == [
        "project", "compare-models", "trees", "--model", "trees-small",
        "--model", "trees-large", "--count", "3", "--device", "cpu",
        "--run-id", "canopies",
    ]


@pytest.mark.parametrize("samples", [5, 25])
def test_municipal_fixtures_preserve_base_sources_and_models(samples: int) -> None:
    """Small tests select Vila-seca without disabling context or swapping models."""
    base = ProjectContext.load("tarragona")
    context, spec = load_project_test(base, f"tests/vila-seca-{samples}/test.yaml")
    assert spec.count == samples
    assert spec.run_id == f"vila-seca-{samples}"
    assert spec.selection_strategy == "random"
    assert spec.random_seed == 20260823
    assert dict(spec.source_filters)["municipality"] == "Vila-seca"
    assert spec.overwrite is False
    assert context.pipeline_config == base.pipeline_config


def test_web_and_checks_do_not_require_gpu_or_publish_worker_ports() -> None:
    """CPU work and tests must coexist with a running web without port clashes."""
    config = yaml.safe_load((REPOSITORY_ROOT / "docker-compose.yml").read_text())
    services = config["services"]
    for name in ("segmentation-cpu", "checks", "web"):
        assert "gpus" not in services[name]
    for name in ("segmentation-cpu", "segmentation", "checks"):
        assert "ports" not in services[name]
    assert services["web-gpu"]["gpus"] == "all"
    assert "healthcheck" in services["web"]
