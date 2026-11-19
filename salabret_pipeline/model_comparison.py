"""Reproducible comparison of additional rooftop-PV models in a project."""

from __future__ import annotations

import csv
import gc
import json
import math
import os
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from collections.abc import Mapping
from typing import Any, Callable, Iterable

import numpy as np
import rasterio
import yaml
from affine import Affine
from PIL import Image
from shapely.geometry import mapping
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from .agreement import geometry_to_pixel_box, overlap_metrics, pixel_box_to_polygon
from .model_catalog import (
    effective_model_settings,
    normalize_crop_profiles,
    normalize_vocabulary,
)
from .imagery.wms import redact_url_mapping
from .models import (
    _raster_image,
    group_proposals_for_validation,
    run_detectors,
    validate_proposal_groups,
)
from .preparation import prepare_samples
from .project import ProjectContext
from .types import Detection, PreparedSample


@dataclass(frozen=True)
class ProposalGroup:
    """One deterministic group of nearby SolarSeg proposal parts."""

    group_id: str
    sample: PreparedSample
    detections: tuple[Detection, ...]
    geometry: BaseGeometry


def _torch_device(requested: str) -> str:
    import torch

    if requested != "auto":
        return requested
    return "cuda" if torch.cuda.is_available() else "cpu"


def _release_models() -> None:
    import torch

    gc.collect()
    if torch.cuda.is_available():
        torch.cuda.empty_cache()


def _group_proposals(
    samples: list[PreparedSample],
    detections: list[Detection],
    *,
    max_gap_m: float,
) -> list[ProposalGroup]:
    sample_by_id = {sample.sample_id: sample for sample in samples}
    grouped = group_proposals_for_validation(
        detections,
        max_gap_m=max_gap_m,
    )
    return [
        ProposalGroup(
            group_id=f"group-{index:03d}",
            sample=sample_by_id[group[0].sample_id],
            detections=tuple(group),
            geometry=unary_union([item.geometry for item in group]),
        )
        for index, group in enumerate(grouped, start=1)
    ]


def _tight_group_crop(group: ProposalGroup, *, padding_px: int) -> Image.Image:
    image = _raster_image(group.sample.context_path)
    with rasterio.open(group.sample.context_path) as dataset:
        bbox = geometry_to_pixel_box(
            group.geometry.envelope,
            dataset.transform,
            dataset.width,
            dataset.height,
        )
    crop_box = (
        max(0, math.floor(bbox[0] - padding_px)),
        max(0, math.floor(bbox[1] - padding_px)),
        min(image.width, math.ceil(bbox[2] + padding_px)),
        min(image.height, math.ceil(bbox[3] + padding_px)),
    )
    return image.crop(crop_box)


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


def _run_omdet(
    groups: list[ProposalGroup],
    *,
    config: dict[str, Any],
    positive_labels: tuple[str, ...],
    negative_labels: tuple[str, ...],
    model_cache: Path,
    device: str,
) -> tuple[dict[str, dict[str, object]], dict[str, object]]:
    import torch
    from transformers import (
        AutoConfig,
        AutoProcessor,
        OmDetTurboForObjectDetection,
    )

    started = time.monotonic()
    checkpoint = str(config["model_name"])
    revision = str(config["model_revision"])
    cache_dir = model_cache / "huggingface"
    model_config = AutoConfig.from_pretrained(
        checkpoint,
        revision=revision,
        cache_dir=cache_dir,
    )
    model_config.disable_custom_kernels = True
    processor = AutoProcessor.from_pretrained(
        checkpoint,
        revision=revision,
        cache_dir=cache_dir,
    )
    model = OmDetTurboForObjectDetection.from_pretrained(
        checkpoint,
        revision=revision,
        config=model_config,
        cache_dir=cache_dir,
        use_safetensors=True,
    ).to(device).eval()
    prompts = [*positive_labels, *negative_labels]
    results: dict[str, dict[str, object]] = {}
    try:
        for group in groups:
            crop = _tight_group_crop(
                group,
                padding_px=int(config.get("crop_padding_px", 12)),
            )
            inputs = processor(images=crop, text=prompts, return_tensors="pt")
            inputs = {name: value.to(device) for name, value in inputs.items()}
            with torch.inference_mode():
                outputs = model(**inputs)
            output = processor.post_process_grounded_object_detection(
                outputs,
                classes=prompts,
                target_sizes=[crop.size[::-1]],
                score_threshold=float(config.get("score_threshold", 0.01)),
                nms_threshold=float(config.get("nms_threshold", 0.3)),
            )[0]
            summary = contrastive_score_summary(
                output["classes"],
                output["scores"].detach().cpu().tolist(),
                positive_labels=positive_labels,
            )
            summary["accepted_exploratory"] = (
                float(summary["positive_score"])
                >= float(config["exploratory_minimum_positive_score"])
                and float(summary["positive_negative_ratio"])
                >= float(config["exploratory_minimum_positive_negative_ratio"])
            )
            results[group.group_id] = summary
    finally:
        del model
        del processor
        _release_models()
    return results, {
        "status": "ok",
        "model_name": checkpoint,
        "model_revision": revision,
        "license": config.get("license"),
        "device": device,
        "group_count": len(groups),
        "time_s": round(time.monotonic() - started, 2),
        "parameters": config,
    }


def _run_deeppvmapper(
    groups: list[ProposalGroup],
    *,
    config: dict[str, Any],
    model_cache: Path,
    device: str,
    diagnostics_dir: Path,
    path_serializer: Callable[[Path], str],
) -> tuple[dict[str, dict[str, object]], dict[str, object]]:
    import torch
    from huggingface_hub import hf_hub_download
    from torchvision import transforms
    from torchvision.models.segmentation import deeplabv3_resnet101

    started = time.monotonic()
    checkpoint = str(config["model_name"])
    revision = str(config["model_revision"])
    weights_path = hf_hub_download(
        repo_id=checkpoint,
        filename=str(config["weights_file"]),
        revision=revision,
        cache_dir=model_cache / "huggingface",
    )
    model = deeplabv3_resnet101(
        weights=None,
        weights_backbone=None,
        aux_loss=True,
        num_classes=1,
    )
    state = torch.load(weights_path, map_location="cpu", weights_only=True)
    model.load_state_dict(state, strict=True)
    model.aux_classifier = None
    model.eval().to(device)
    preprocess = transforms.Compose(
        [
            transforms.Resize(
                (int(config["input_size_px"]), int(config["input_size_px"])),
                antialias=True,
            ),
            transforms.ToTensor(),
            transforms.Normalize(
                mean=(0.485, 0.456, 0.406),
                std=(0.229, 0.224, 0.225),
            ),
        ]
    )
    diagnostics_dir.mkdir(parents=True, exist_ok=True)
    threshold = float(config.get("mask_threshold", 0.5))
    results: dict[str, dict[str, object]] = {}
    try:
        for group in groups:
            crop, transform = fixed_context_crop(
                group.sample,
                group.geometry,
                context_size_m=float(config["context_size_m"]),
            )
            batch = preprocess(crop.convert("RGB")).unsqueeze(0).to(device)
            with torch.inference_mode():
                probability = torch.sigmoid(model(batch)["out"][0, 0])
            probability_image = Image.fromarray(
                probability.detach().cpu().numpy().astype(np.float32),
                mode="F",
            ).resize(crop.size, Image.Resampling.BILINEAR)
            probability_array = np.asarray(probability_image, dtype=np.float32)
            mask = probability_array >= threshold
            Image.fromarray(mask.astype(np.uint8) * 255, mode="L").save(
                diagnostics_dir / f"{group.group_id}.png"
            )
            bbox = geometry_to_pixel_box(
                group.geometry.envelope,
                transform,
                crop.width,
                crop.height,
            )
            x1, y1, x2, y2 = (
                max(0, math.floor(bbox[0])),
                max(0, math.floor(bbox[1])),
                min(crop.width, math.ceil(bbox[2])),
                min(crop.height, math.ceil(bbox[3])),
            )
            proposal_mask = mask[y1:y2, x1:x2]
            proposal_probability = probability_array[y1:y2, x1:x2]
            proposal_coverage = (
                float(proposal_mask.mean()) if proposal_mask.size else 0.0
            )
            results[group.group_id] = {
                "proposal_coverage_fraction": proposal_coverage,
                "proposal_mean_probability": (
                    float(proposal_probability.mean())
                    if proposal_probability.size
                    else 0.0
                ),
                "context_foreground_fraction": float(mask.mean()),
                "accepted_exploratory": proposal_coverage
                >= float(config["exploratory_proposal_coverage_threshold"]),
                "mask_path": path_serializer(
                    diagnostics_dir / f"{group.group_id}.png"
                ),
            }
    finally:
        del model
        _release_models()
    return results, {
        "status": "ok",
        "model_name": checkpoint,
        "model_revision": revision,
        "weights_file": config["weights_file"],
        "license": config.get("license"),
        "device": device,
        "group_count": len(groups),
        "time_s": round(time.monotonic() - started, 2),
        "parameters": config,
    }


def _run_agademer(
    groups: list[ProposalGroup],
    *,
    config: dict[str, Any],
    model_cache: Path,
    device: str,
) -> tuple[
    dict[str, dict[str, object]],
    list[dict[str, object]],
    dict[str, object],
]:
    from huggingface_hub import hf_hub_download
    from ultralytics import YOLO

    started = time.monotonic()
    checkpoint = str(config["model_name"])
    revision = str(config["model_revision"])
    ultralytics_dir = model_cache / "ultralytics"
    ultralytics_dir.mkdir(parents=True, exist_ok=True)
    os.environ["HOME"] = str(model_cache)
    os.environ["YOLO_CONFIG_DIR"] = str(ultralytics_dir)
    weights_path = hf_hub_download(
        repo_id=checkpoint,
        filename=str(config["weights_file"]),
        revision=revision,
        cache_dir=model_cache / "huggingface",
    )
    model = YOLO(weights_path)
    device_argument: int | str = 0 if device == "cuda" else "cpu"
    geometries_by_sample: dict[str, list[tuple[BaseGeometry, float]]] = {}
    features: list[dict[str, object]] = []
    samples = {group.sample.sample_id: group.sample for group in groups}
    try:
        for sample_id, sample in sorted(samples.items()):
            image = _raster_image(sample.context_path)
            with rasterio.open(sample.context_path) as dataset:
                transform = dataset.transform
            prediction = model.predict(
                source=image,
                classes=[int(config.get("class_id", 1))],
                imgsz=int(config.get("image_size_px", 640)),
                conf=float(config.get("score_threshold", 0.05)),
                iou=float(config.get("iou_threshold", 0.5)),
                max_det=100,
                device=device_argument,
                half=device == "cuda",
                verbose=False,
            )[0]
            sample_geometries: list[tuple[BaseGeometry, float]] = []
            if prediction.boxes is not None:
                for index, (box_values, score) in enumerate(
                    zip(
                        prediction.boxes.xyxy.float().cpu().tolist(),
                        prediction.boxes.conf.float().cpu().tolist(),
                    ),
                    start=1,
                ):
                    bbox = tuple(float(value) for value in box_values)
                    geometry = pixel_box_to_polygon(bbox, transform)
                    sample_geometries.append((geometry, float(score)))
                    features.append(
                        {
                            "type": "Feature",
                            "geometry": mapping(geometry),
                            "properties": {
                                "detection_id": f"agademer-{sample_id}-{index:03d}",
                                "sample_id": sample_id,
                                "source_seed_ids": ",".join(
                                    sample.source_seed_ids
                                ),
                                "source_fids": ",".join(
                                    str(seed.source_fid)
                                    for seed in sample.source_seeds
                                ),
                                "score": round(float(score), 6),
                                "label": "photovoltaic panel",
                            },
                        }
                    )
            geometries_by_sample[sample_id] = sample_geometries
    finally:
        if getattr(model, "predictor", None) is not None:
            model.predictor = None
        del model
        _release_models()

    results: dict[str, dict[str, object]] = {}
    for group in groups:
        candidates = geometries_by_sample.get(group.sample.sample_id, [])
        results[group.group_id] = detection_overlap_summary(
            group.geometry.envelope,
            candidates,
            iom_threshold=float(config["exploratory_iom_threshold"]),
        )
    return results, features, {
        "status": "ok",
        "model_name": checkpoint,
        "model_revision": revision,
        "weights_file": config["weights_file"],
        "license": config.get("license"),
        "device": device,
        "detection_count": len(features),
        "time_s": round(time.monotonic() - started, 2),
        "parameters": config,
    }


def _write_feature_collection(
    path: Path,
    features: list[dict[str, object]],
    *,
    crs: str,
) -> None:
    path.write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "crs": {"type": "name", "properties": {"name": crs}},
                "features": features,
            },
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


def _contrastive_result(detection: Detection | None) -> dict[str, object]:
    """Return comparable grouped-crop scores from one validator detection."""
    if detection is None:
        return {
            "accepted": False,
            "positive_score": 0.0,
            "negative_score": 0.0,
            "context_positive_score": 0.0,
            "context_negative_score": 0.0,
            "positive_negative_ratio": 0.0,
            "positive_label": None,
            "negative_label": None,
        }
    appearance = detection.appearance
    return {
        "accepted": bool(appearance.get("validation_accepted")),
        "positive_score": float(appearance.get("validation_positive_score", 0.0)),
        "negative_score": float(appearance.get("validation_negative_score", 0.0)),
        "context_positive_score": float(
            appearance.get("validation_context_positive_score", 0.0)
        ),
        "context_negative_score": float(
            appearance.get("validation_context_negative_score", 0.0)
        ),
        "positive_negative_ratio": float(
            appearance.get("validation_positive_negative_ratio", 0.0)
        ),
        "positive_label": appearance.get("validation_positive_label"),
        "negative_label": appearance.get("validation_negative_label"),
    }


def run_model_comparison(
    context: ProjectContext,
    *,
    count: int = 5,
    source_fids: Iterable[int] | None = None,
    models: Iterable[str] = ("omdet", "deeppvmapper", "agademer"),
    device: str = "auto",
    run_id: str = "comparison",
) -> dict[str, object]:
    """Compare additional models without changing production consensus."""
    if not run_id or any(value in run_id for value in ("/", "\\", "..")):
        raise ValueError("run_id must be a simple directory name")
    selected_models = tuple(dict.fromkeys(models))
    supported_models = {
        "omdet",
        "deeppvmapper",
        "agademer",
        "owlv2",
        "groundingdino",
        "yoloworld",
    }
    unknown = set(selected_models).difference(supported_models)
    if unknown:
        raise ValueError(f"Unsupported comparison models: {', '.join(sorted(unknown))}")

    project_config = context.pipeline_config
    comparison_config = project_config.get("model_comparison")
    if not isinstance(comparison_config, Mapping):
        raise ValueError("Project pipeline is missing model_comparison settings")
    selection = context.config.get("selection", {})
    if not isinstance(selection, Mapping):
        raise ValueError("Project selection must be a mapping")
    configured_fids = selection.get("source_fids", ())
    configured_filters = selection.get("filters", {})
    if not isinstance(configured_filters, Mapping):
        raise ValueError("Project selection filters must be a mapping")
    requested_fids = list(
        source_fids if source_fids is not None else configured_fids
    )
    samples, source_manifest = prepare_samples(
        project_config,
        count=count,
        source_fids=requested_fids,
        source_filters=configured_filters,
        selection_strategy=str(selection.get("strategy", "maximin")),
        random_seed=int(selection.get("random_seed", 0)),
        stratify_by=(
            str(selection["stratify_by"])
            if selection.get("stratify_by") is not None and not requested_fids
            else None
        ),
        model_names=("solarseg",),
        overwrite=False,
        context=context,
    )
    model_cache = context.configured_path("model_cache_dir")
    output_root = context.resolve_path(
        comparison_config.get("output_dir", "dist/model-comparisons")
    )
    output_dir = output_root / run_id
    output_dir.mkdir(parents=True, exist_ok=True)
    used_device = _torch_device(device)

    proposals, solarseg_metadata = run_detectors(
        samples,
        ["solarseg"],
        model_cache=model_cache,
        device=used_device,
        prompt_profile="baseline",
        appearance_config=project_config.get("appearance_analysis", {}),
        chip_edge_margin_px=float(
            project_config["agreement"].get("chip_edge_margin_px", 2.0)
        ),
        crop_profiles=normalize_crop_profiles(project_config, ["solarseg"]),
    )
    groups = _group_proposals(
        samples,
        proposals,
        max_gap_m=float(comparison_config.get("group_gap_m", 2.0)),
    )
    raw_validation_config = project_config.get("proposal_validation", {})
    validation_policy = (
        dict(raw_validation_config)
        if isinstance(raw_validation_config, Mapping)
        else {}
    )
    vocabulary = normalize_vocabulary(project_config)
    positive_labels = tuple(vocabulary["positive_labels"])
    negative_labels = tuple(vocabulary["negative_labels"])

    def validator_config(model_name: str) -> dict[str, Any]:
        settings = effective_model_settings(project_config, model_name)
        parameters = dict(settings["parameters"])
        model_vocabulary = settings["vocabulary"]
        return {
            **validation_policy,
            "enabled": True,
            "proposal_model": "solarseg",
            "model": model_name,
            "output_model": f"{model_name}_crop",
            "positive_labels": list(model_vocabulary["positive_labels"]),
            "negative_labels": list(model_vocabulary["negative_labels"]),
            "score_threshold": float(
                parameters.get(
                    "validator_score_threshold",
                    parameters.get("score_threshold", 0.01),
                )
            ),
            "model_parameters": parameters,
        }

    validator_results: dict[str, dict[str, Detection]] = {}
    model_metadata: dict[str, object] = {
        "solarseg": solarseg_metadata["solarseg"],
    }
    for validator_model in ("owlv2", "groundingdino", "yoloworld"):
        if validator_model not in selected_models:
            continue
        validator_detections, validator_metadata = validate_proposal_groups(
            samples,
            proposals,
            config=validator_config(validator_model),
            model_cache=model_cache,
            device=used_device,
        )
        model_metadata[validator_model] = validator_metadata
        validator_results[validator_model] = {
            str(item.appearance["validation_source_detection_id"]): item
            for item in validator_detections
            if "validation_source_detection_id" in item.appearance
        }

    rows: dict[str, dict[str, object]] = {}
    for group in groups:
        row: dict[str, object] = {
            "group_id": group.group_id,
            "sample_id": group.sample.sample_id,
            "source_fid": group.sample.seed.source_fid,
            "source_seed_ids": ",".join(group.sample.source_seed_ids),
            "source_fids": ",".join(
                str(seed.source_fid)
                for seed in group.sample.source_seeds
            ),
            "proposal_count": len(group.detections),
            "proposal_area_m2": float(group.geometry.area),
            "solarseg_max_score": max(item.score for item in group.detections),
        }
        for validator_model, validator_by_proposal in validator_results.items():
            values = _contrastive_result(
                validator_by_proposal.get(group.detections[0].detection_id)
            )
            row.update(
                {
                    f"{validator_model}_{key}": value
                    for key, value in values.items()
                }
            )
        rows[group.group_id] = row
    agademer_features: list[dict[str, object]] = []
    if "omdet" in selected_models:
        values, metadata = _run_omdet(
            groups,
            config=comparison_config["omdet"],
            positive_labels=positive_labels,
            negative_labels=negative_labels,
            model_cache=model_cache,
            device=used_device,
        )
        model_metadata["omdet"] = metadata
        for group_id, result in values.items():
            rows[group_id].update(
                {f"omdet_{key}": value for key, value in result.items()}
            )
    if "deeppvmapper" in selected_models:
        values, metadata = _run_deeppvmapper(
            groups,
            config=comparison_config["deeppvmapper"],
            model_cache=model_cache,
            device=used_device,
            diagnostics_dir=output_dir / "deeppvmapper_masks",
            path_serializer=context.relative_path,
        )
        model_metadata["deeppvmapper"] = metadata
        for group_id, result in values.items():
            rows[group_id].update(
                {f"deeppvmapper_{key}": value for key, value in result.items()}
            )
    if "agademer" in selected_models:
        values, agademer_features, metadata = _run_agademer(
            groups,
            config=comparison_config["agademer"],
            model_cache=model_cache,
            device=used_device,
        )
        model_metadata["agademer"] = metadata
        for group_id, result in values.items():
            rows[group_id].update(
                {f"agademer_{key}": value for key, value in result.items()}
            )

    ordered_rows = [rows[group.group_id] for group in groups]
    fieldnames = list(dict.fromkeys(key for row in ordered_rows for key in row))
    with (output_dir / "groups.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(ordered_rows)

    group_features = [
        {
            "type": "Feature",
            "geometry": mapping(group.geometry),
            "properties": rows[group.group_id],
        }
        for group in groups
    ]
    crs = str(project_config["imagery"]["crs"])
    _write_feature_collection(
        output_dir / "groups.geojson",
        group_features,
        crs=crs,
    )
    _write_feature_collection(
        output_dir / "agademer_detections.geojson",
        agademer_features,
        crs=crs,
    )

    summary = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "project": context.project_slug,
        "run_id": run_id,
        "source_attributes_are_ground_truth": False,
        "interpretation": "exploratory project comparison, not precision/recall",
        "device": used_device,
        "selected_models": list(selected_models),
        "source": source_manifest["source"],
        "parcels": source_manifest["parcels"],
        "analysis_units": source_manifest["samples"],
        "orthophoto": redact_url_mapping(project_config["imagery"]),
        "proposal_count": len(proposals),
        "group_count": len(groups),
        "models": model_metadata,
        "exploratory_acceptance_counts": {
            "owlv2": sum(bool(row["owlv2_accepted"]) for row in ordered_rows),
            **{
                model: sum(
                    bool(
                        row.get(
                            f"{model}_accepted"
                            if model in {"owlv2", "groundingdino", "yoloworld"}
                            else f"{model}_accepted_exploratory"
                        )
                    )
                    for row in ordered_rows
                )
                for model in selected_models
            },
        },
        "outputs": {
            "groups_csv": context.relative_path(output_dir / "groups.csv"),
            "groups_geojson": context.relative_path(output_dir / "groups.geojson"),
            "agademer_detections_geojson": context.relative_path(
                output_dir / "agademer_detections.geojson"
            ),
        },
    }
    with (output_dir / "comparison.yaml").open("w", encoding="utf-8") as stream:
        yaml.safe_dump(summary, stream, sort_keys=False, allow_unicode=True)
    return {
        "output_dir": output_dir,
        "group_count": len(groups),
        "proposal_count": len(proposals),
        "summary": summary,
    }
