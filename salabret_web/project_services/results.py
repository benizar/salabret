"""Inspect saved run manifests, timing, hardware and output state."""

from __future__ import annotations

import math
from typing import Any, Mapping
import yaml
from ..workflow import inference_finished
from salabret_pipeline.project import ProjectContext, run_operators
from salabret_pipeline.project_test import MANAGED_RUN_OUTPUTS, is_completed_project_manifest


def _manifest_mapping(value: object) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _runtime_metadata(
    value: object,
    *,
    fields: frozenset[str],
    include_counts: bool = False,
) -> dict[str, Any]:
    """Return an allowlisted JSON-safe subset of runtime manifest metadata."""
    return {
        str(key): item
        for key, item in _manifest_mapping(value).items()
        if (
            str(key) in fields
            or (include_counts and str(key).endswith("_count"))
        )
        and (
            item is None
            or isinstance(item, (bool, int, str))
            or (isinstance(item, float) and math.isfinite(item))
        )
    }


def _hardware_runtime_metadata(value: object) -> dict[str, Any]:
    """Return safe scalar and per-GPU hardware fields for the web API."""
    metadata = _runtime_metadata(
        value,
        fields=frozenset(
            {
                "platform",
                "machine",
                "processor",
                "cpu_model",
                "python_version",
                "system_ram_bytes",
                "physical_cpu_count",
                "physical_core_count",
                "logical_cpu_count",
                "device_requested",
                "torch_version",
                "cuda_available",
                "cuda_device_count",
                "cuda_device",
                "peak_process_memory_bytes",
            }
        ),
    )
    gpus = _manifest_mapping(value).get("gpus", [])
    if isinstance(gpus, list):
        safe_gpus = [
            _runtime_metadata(
                gpu,
                fields=frozenset(
                    {
                        "index",
                        "name",
                        "total_vram_bytes",
                        "peak_memory_allocated_bytes",
                        "peak_memory_reserved_bytes",
                    }
                ),
            )
            for gpu in gpus
            if isinstance(gpu, Mapping)
        ]
        metadata["gpus"] = safe_gpus
    return metadata


def project_outputs_exist(context: ProjectContext) -> bool:
    """Return whether the project's single managed execution has artifacts."""
    output_dir = context.configured_path("output_dir")
    return any((output_dir / name).exists() for name in MANAGED_RUN_OUTPUTS)


def has_saved_results(context: ProjectContext) -> bool:
    """Protect production results, imported reviews and named project-test results."""
    output = context.configured_path('output_dir')
    tests = context.configured_path('test_output_dir')
    comparison = context.pipeline_config.get('model_comparison', {})
    comparisons = context.resolve_path(comparison.get('output_dir', 'sandbox/model-comparisons'))
    return (project_outputs_exist(context) or any((context.root / 'dist/calades').glob('*/*')) or any(output.glob('reviews/*.gpkg')) or
            (tests.is_dir() and any((run / name).exists() for run in tests.iterdir()
                                    if run.is_dir() for name in MANAGED_RUN_OUTPUTS)) or
            (comparisons.is_relative_to(context.root) and any(comparisons.glob('*/runs/*/run.yaml'))))


def project_execution(context: ProjectContext) -> dict[str, Any] | None:
    """Describe the project's single managed execution without exposing paths."""
    output_dir = context.configured_path("output_dir")
    manifest_path = output_dir / "run.yaml"
    workspace_path = output_dir / "review.gpkg"
    if not project_outputs_exist(context):
        return None
    malformed = False
    manifest: dict[str, Any] = {}
    if manifest_path.is_file():
        try:
            with manifest_path.open(encoding="utf-8") as stream:
                loaded = yaml.safe_load(stream) or {}
            if not isinstance(loaded, Mapping):
                raise ValueError("run manifest must be a mapping")
            manifest = dict(loaded)
        except (
            OSError,
            UnicodeError,
            RecursionError,
            ValueError,
            yaml.YAMLError,
        ):
            malformed = True
    run = _manifest_mapping(manifest.get("run"))
    source = _manifest_mapping(manifest.get("source"))
    imagery = _manifest_mapping(manifest.get("imagery"))
    parcels = _manifest_mapping(manifest.get("parcels"))
    spatial_context = _manifest_mapping(manifest.get("spatial_context"))
    outputs = _manifest_mapping(manifest.get("outputs"))
    counts = _manifest_mapping(outputs.get("counts"))
    models = _manifest_mapping(manifest.get("models"))
    hardware = _hardware_runtime_metadata(manifest.get("hardware"))
    segmenter = _runtime_metadata(
        manifest.get("segmenter"),
        fields=frozenset(
            {
                "status",
                "reason",
                "candidate_policy",
                "device",
                "model_name",
                "time_s",
            }
        ),
        include_counts=True,
    )
    try:
        operators = list(run_operators(run))
    except ValueError:
        operators = []
        malformed = True
    completed = is_completed_project_manifest(manifest)
    if (
        manifest_path.is_file()
        and "completed_at" in run
        and not completed
    ):
        malformed = True
    recorded_hash = run.get("project_config_sha256")
    stale = bool(
        completed
        and recorded_hash
        and recorded_hash != context.config_sha256
    )
    reviewable = (
        completed
        and workspace_path.is_file()
        and not malformed
        and not stale
        and inference_finished(run, models, segmenter)
    )
    if malformed:
        state = "invalid"
    elif not completed:
        state = "incomplete"
    elif stale:
        state = "stale"
    elif reviewable:
        state = "reviewable"
    elif bool(run.get("prepare_only")):
        state = "prepared"
    else:
        state = "completed"
    return {
        "state": state,
        "reviewable": reviewable,
        "stale": stale,
        "created_at": run.get("created_at"),
        "started_at": run.get("started_at"),
        "completed_at": run.get("completed_at"),
        "duration_s": run.get("duration_s"),
        "gallery": _manifest_mapping(run.get('gallery')),
        "operators": operators,
        "device": run.get("device_requested"),
        "models": list(run.get("models_requested", []))
        if isinstance(run.get("models_requested", []), list)
        else [],
        "prepare_only": bool(run.get("prepare_only", False)),
        "selection": {
            "count": source.get("selection_count"),
            "strategy": source.get("selection_strategy"),
            **({'region': source['region']} if source.get('region') else {}),
            "stratify_by": source.get("stratify_by"),
            "filters": _manifest_mapping(source.get("filters")),
            "selected_seed_count": source.get("selected_seed_count"),
            "analysis_unit_count": source.get("analysis_unit_count"),
        },
        "imagery": {
            "provider": imagery.get("provider"),
            "product": imagery.get("product"),
            "year": imagery.get("year"),
            "source": imagery.get("source"),
        },
        "context": {
            "enabled": bool(spatial_context.get("enabled", False)),
            "name": spatial_context.get("name"),
            "source": _manifest_mapping(spatial_context.get("source")).get("type"),
            "feature_count": spatial_context.get("feature_count"),
            "parcels_enabled": bool(parcels.get("enabled", False)),
            "parcel_source": parcels.get("source"),
        },
        "counts": counts,
        "hardware": hardware,
        "model_results": {
            str(name): _runtime_metadata(
                metadata,
                fields=frozenset({"status", "device", "time_s"}),
                include_counts=True,
            ) | ({"errors": [e for e in metadata["errors"] if isinstance(e, str)]}
                 if isinstance(metadata, dict) and isinstance(metadata.get("errors"), list) else {})
            for name, metadata in models.items()
        },
        "segmenter": segmenter,
    }
