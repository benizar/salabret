"""Opt-in functional benchmark for CPU and CUDA project execution."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import math
import os
import time
from typing import Any

import pytest

from salabret_pipeline.project import REPOSITORY_ROOT, ProjectContext, RunSpec
from salabret_pipeline.project_test import load_repository_test, run_project


RUN_PERFORMANCE = os.environ.get("SALABRET_RUN_PERFORMANCE") == "1"

pytestmark = [
    pytest.mark.integration,
    pytest.mark.performance,
    pytest.mark.skipif(
        not RUN_PERFORMANCE,
        reason="set SALABRET_RUN_PERFORMANCE=1 to load model weights",
    ),
]


def _summarize_run(result: dict[str, Any], wall_time_s: float) -> dict[str, Any]:
    """Extract stable benchmark fields from a project result."""
    models = {
        name: {
            "status": metadata.get("status"),
            "device": metadata.get("device"),
            "time_s": metadata.get("time_s"),
            "detection_count": metadata.get("detection_count"),
            "errors": metadata.get("errors", []),
        }
        for name, metadata in result["model_metadata"].items()
    }
    return {
        "wall_time_s": round(wall_time_s, 3),
        "model_time_s": round(
            sum(
                float(metadata["time_s"])
                for metadata in models.values()
                if metadata["time_s"] is not None
            ),
            3,
        ),
        "sample_count": result["sample_count"],
        "detection_count": result["detection_count"],
        "consensus_count": result["consensus_count"],
        "mask_count": result["mask_count"],
        "models": models,
        "segmenter": result["segmenter_metadata"],
    }


def _run_device(
    context: ProjectContext,
    device: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Run one project device path and return raw and summarized results."""
    import torch

    if device == "cuda":
        torch.cuda.synchronize()
        torch.cuda.reset_peak_memory_stats()
    started = time.monotonic()
    spec = RunSpec.from_config(
        context.config,
        count=1,
        device=device,
        visual_limit=0,
        run_id=f"performance-test-{device}",
        run_kind="repository_test",
    )
    result = run_project(context, spec)
    if device == "cuda":
        torch.cuda.synchronize()
    summary = _summarize_run(result, time.monotonic() - started)
    if device == "cuda":
        summary["peak_cuda_memory_mib"] = round(
            torch.cuda.max_memory_allocated() / 1024**2,
            1,
        )
    return result, summary


def test_project_device_performance() -> None:
    """Measure available devices and require equivalent functional outputs."""
    import torch

    context, _ = load_repository_test()

    cuda_available = torch.cuda.is_available()
    report: dict[str, Any] = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "benchmark_order": [],
        "hardware": {
            "logical_cpu_count": os.cpu_count(),
            "torch_version": torch.__version__,
            "torch_cuda_runtime": torch.version.cuda,
            "cuda_available": cuda_available,
        },
        "runs": {},
    }

    gpu_result: dict[str, Any] | None = None
    if cuda_available:
        properties = torch.cuda.get_device_properties(0)
        report["hardware"].update(
            {
                "cuda_device": properties.name,
                "cuda_capability": list(torch.cuda.get_device_capability(0)),
                "cuda_total_memory_mib": round(properties.total_memory / 1024**2),
            }
        )
        gpu_result, gpu_summary = _run_device(context, "cuda")
        report["benchmark_order"].append("cuda")
        report["runs"]["cuda"] = gpu_summary

    # Ultralytics masks CUDA when explicitly selecting CPU, so CPU runs last.
    cpu_result, cpu_summary = _run_device(context, "cpu")
    report["benchmark_order"].append("cpu")
    report["runs"]["cpu"] = cpu_summary

    if gpu_result is not None:
        report["wall_speedup_cpu_over_cuda"] = round(
            cpu_summary["wall_time_s"] / gpu_summary["wall_time_s"],
            3,
        )
        report["model_speedup_cpu_over_cuda"] = round(
            cpu_summary["model_time_s"] / gpu_summary["model_time_s"],
            3,
        )
        comparison_keys = (
            "detection_count",
            "consensus_count",
            "mask_count",
        )
        count_deltas = {
            key: abs(int(cpu_result[key]) - int(gpu_result[key]))
            for key in comparison_keys
        }
        count_tolerances = {
            key: max(
                1,
                math.ceil(
                    max(int(cpu_result[key]), int(gpu_result[key])) * 0.05
                ),
            )
            for key in comparison_keys
        }
        report["functional_count_deltas"] = count_deltas
        report["functional_count_tolerances"] = count_tolerances
        report["functional_match"] = (
            cpu_result["sample_count"] == gpu_result["sample_count"]
            and all(
                count_deltas[key] <= count_tolerances[key]
                for key in comparison_keys
            )
        )

    output_path = (
        REPOSITORY_ROOT
        / "sandbox"
        / "repository-tests"
        / "performance-report.json"
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        json.dumps(report, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    print(json.dumps(report, indent=2, ensure_ascii=False))

    assert cpu_result["mask_count"] > 0
    assert all(
        metadata["status"] == "ok" and metadata["device"] == "cpu"
        for metadata in cpu_result["model_metadata"].values()
    )
    assert cpu_result["segmenter_metadata"]["status"] == "ok"
    assert cpu_result["segmenter_metadata"]["device"] == "cpu"

    if gpu_result is not None:
        assert report["functional_match"]
        assert gpu_result["mask_count"] > 0
        assert all(
            metadata["status"] == "ok" and metadata["device"] == "cuda"
            for metadata in gpu_result["model_metadata"].values()
        )
        assert gpu_result["segmenter_metadata"]["status"] == "ok"
        assert gpu_result["segmenter_metadata"]["device"] == "cuda"
