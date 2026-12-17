"""Compare configured models through the canonical project/test engine."""

from __future__ import annotations

import csv
from collections.abc import Iterable, Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from affine import Affine
from PIL import Image
import rasterio
import yaml
from shapely.geometry.base import BaseGeometry

from .agreement import overlap_metrics
from .model_catalog import (
    model_definition,
    model_manifest,
    normalize_model_roles,
    project_model_names,
)
from .detectors.pixels import _raster_image
from .project import ProjectContext, RunSpec
from .project_test import run_project
from .types import PreparedSample


def fixed_context_crop(
    sample: PreparedSample,
    geometry: BaseGeometry,
    *,
    context_size_m: float,
) -> tuple[Image.Image, Affine]:
    """Extract a fixed physical window while keeping it inside the context."""
    image = _raster_image(sample.context_path)
    with rasterio.open(sample.context_path) as dataset:
        resolution = abs(float(dataset.transform.a))
        size_px = min(
            dataset.width,
            dataset.height,
            max(1, round(context_size_m / resolution)),
        )
        centre_x, centre_y = (~dataset.transform) * (
            geometry.centroid.x,
            geometry.centroid.y,
        )
        left = min(max(round(centre_x - size_px / 2), 0), dataset.width - size_px)
        top = min(max(round(centre_y - size_px / 2), 0), dataset.height - size_px)
        transform = dataset.transform * Affine.translation(left, top)
    return image.crop((left, top, left + size_px, top + size_px)), transform


def contrastive_score_summary(
    labels: Iterable[str],
    scores: Iterable[float],
    *,
    positive_labels: tuple[str, ...],
) -> dict[str, object]:
    """Summarize strongest positive and confuser scores from prompted output."""
    positive_set = set(positive_labels)
    pairs = list(zip(labels, scores))
    positive = max(
        (pair for pair in pairs if pair[0] in positive_set),
        key=lambda pair: pair[1],
        default=(None, 0.0),
    )
    negative = max(
        (pair for pair in pairs if pair[0] not in positive_set),
        key=lambda pair: pair[1],
        default=(None, 0.0),
    )
    positive_score = float(positive[1])
    negative_score = float(negative[1])
    return {
        "positive_label": positive[0],
        "positive_score": positive_score,
        "negative_label": negative[0],
        "negative_score": negative_score,
        "positive_negative_ratio": positive_score / max(negative_score, 1e-6),
        "detection_count": len(pairs),
    }


def detection_overlap_summary(
    proposal: BaseGeometry,
    candidates: list[tuple[BaseGeometry, float]],
    *,
    iom_threshold: float,
) -> dict[str, object]:
    """Summarize the candidate with strongest geometric proposal support."""
    metrics = [
        (*overlap_metrics(proposal, geometry), score)
        for geometry, score in candidates
    ]
    best_iou = max((value[0] for value in metrics), default=0.0)
    best_iom = max((value[1] for value in metrics), default=0.0)
    matching_score = (
        max(
            (value[2] for value in metrics if value[1] == best_iom),
            default=0.0,
        )
        if best_iom > 0
        else 0.0
    )
    return {
        "max_iou": best_iou,
        "max_iom": best_iom,
        "matching_score": matching_score,
        "accepted_exploratory": best_iom >= iom_threshold,
        "sample_detection_count": len(candidates),
    }


def run_model_comparison(
    context: ProjectContext,
    *,
    count: int = 5,
    source_fids: Iterable[int] | None = None,
    models: Iterable[str] | None = None,
    device: str = "auto",
    run_id: str = "comparison",
) -> dict[str, Any]:
    """Run comparable variants with identical seeds using ``run_project``.

    Proposal models are measured independently. Evidence models run against the
    proposal generators explicitly configured in the project. Counts and timings
    are exploratory; seed locations are never treated as reference annotations.
    """
    RunSpec(run_id=run_id)
    pipeline = context.pipeline_config
    selected = tuple(dict.fromkeys(models)) if models is not None else ()
    unknown = set(selected) - project_model_names()
    if unknown:
        raise ValueError(
            f"Unsupported comparison models: {', '.join(sorted(unknown))}"
        )
    settings = pipeline.get("model_comparison", {})
    if not isinstance(settings, Mapping):
        raise ValueError("Project model_comparison settings must be a mapping")
    if models is None:
        configured = settings.get("models", pipeline.get("models", []))
        if not isinstance(configured, (list, tuple)):
            raise ValueError("Comparison models must be a list")
        selected = tuple(dict.fromkeys(configured))
    if not selected:
        raise ValueError("Select at least one model for comparison")
    definitions = {name: model_definition(name) for name in selected}
    baseline = normalize_model_roles(pipeline)["proposal"]
    needs_baseline = any(
        "proposal" not in item.roles for item in definitions.values()
    )
    if needs_baseline and not baseline:
        raise ValueError("Evidence comparisons require configured proposal models")
    fids = tuple(source_fids) if source_fids is not None else None
    root = context.resolve_path(
        settings.get("output_dir", "sandbox/model-comparisons")
    )
    output_dir = root / run_id
    if output_dir.exists():
        raise FileExistsError(f"Comparison already exists: {output_dir}")
    plans: dict[str, tuple[ProjectContext, RunSpec]] = {}
    for name, definition in definitions.items():
        proposal = [name] if "proposal" in definition.roles else baseline
        evidence = [] if "proposal" in definition.roles else [name]
        test_root = context.relative_path(output_dir / "runs")
        variant = context.with_overrides({
            "paths": {"test_output_dir": test_root},
            "pipeline": {
                "models": [*proposal, *evidence],
                "model_roles": {
                    "proposal": proposal, "validator": [], "evidence": evidence,
                },
                "proposal_validation": {"enabled": False},
            },
        })
        spec = RunSpec.from_config(
            variant.config, run_kind="project_test", run_id=name,
            count=count, source_fids=fids, device=device, prepare_only=False,
            overwrite=False,
        )
        plans[name] = variant, spec
    output_dir.mkdir(parents=True)
    records: dict[str, dict[str, Any]] = {}
    for name, (variant, spec) in plans.items():
        # Keep the effective configuration beside its reviewable run.
        (output_dir / f"{name}.yaml").write_text(
            yaml.safe_dump(variant.config, sort_keys=False, allow_unicode=True),
            encoding="utf-8",
        )
        result = run_project(variant, spec)
        run_dir = variant.configured_path("test_output_dir") / spec.run_id
        manifest_path = Path(result.get("manifest_path", run_dir / "run.yaml"))
        manifest = (
            yaml.safe_load(manifest_path.read_text(encoding="utf-8")) or {}
            if manifest_path.is_file() else {}
        )
        run_models = manifest.get("models", {})
        failed = any(
            item.get("status") == "failed" for item in run_models.values()
        )
        failed |= manifest.get("segmenter", {}).get("status") == "failed"
        record = {
            "status": "failed" if failed else "completed",
            "model": name,
            "model_manifest": model_manifest(name),
            "proposal_models": variant.pipeline_config["model_roles"]["proposal"],
            "sample_count": result.get("sample_count", 0),
            "detection_count": result.get("detection_count", 0),
            "proposal_count": sum(
                run_models.get(model, {}).get("detection_count", 0)
                for model in variant.pipeline_config["model_roles"]["proposal"]
            ),
            "consensus_count": result.get("consensus_count", 0),
            "mask_count": result.get("mask_count", 0),
            "duration_s": manifest.get("run", {}).get("duration_s"),
            "hardware": manifest.get("hardware", {}),
            "models": run_models,
            "output_dir": context.relative_path(run_dir),
        }
        records[name] = record
    fields = [
        "model", "status", "sample_count", "detection_count", "proposal_count",
        "consensus_count", "mask_count", "duration_s", "output_dir",
    ]
    with (output_dir / "comparison.csv").open(
        "w", encoding="utf-8", newline="",
    ) as stream:
        writer = csv.DictWriter(stream, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(records.values())
    selection = next(iter(plans.values()))[1]
    summary = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "project": context.project_slug, "run_id": run_id,
        "selected_models": list(selected),
        "source_attributes_are_ground_truth": False,
        "interpretation": (
            "exploratory counts and resource measurements, not precision/recall"
        ),
        "selection": {
            "count": count,
            "source_fids": list(fids) if fids is not None else None,
            "strategy": selection.selection_strategy,
            **({'region': selection.region.as_dict()} if selection.region else {}),
            "random_seed": selection.random_seed,
        },
        "models": records,
    }
    (output_dir / "comparison.yaml").write_text(
        yaml.safe_dump(summary, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )
    return {
        "output_dir": output_dir, "summary": summary,
        "proposal_count": sum(row["proposal_count"] for row in records.values()),
        "group_count": sum(row["consensus_count"] for row in records.values()),
    }
