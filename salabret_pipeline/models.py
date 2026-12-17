"""Run detectors sequentially and retain their projected results and execution metadata."""

from __future__ import annotations

import logging
import time
from collections import defaultdict
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable, Mapping

from shapely.geometry.base import BaseGeometry
import numpy as np

from .agreement import non_maximum_suppression, pixel_box_to_polygon
from .config import load_model_config
from .model_catalog import effective_model_settings, model_definition
from .types import Detection, PreparedSample

from .detectors.device import _is_cuda_failure, _release_torch, _torch_device
from .detectors.pixels import (
    RawDetection,
    _chip_image,
    _native_mask_geometry,
    appearance_metrics,
)
from .detectors.registry import _runner_for
from .detectors.validation import (
    contrastive_validation_scores,
    group_proposals_for_validation,
    validate_proposal_groups,
)

log = logging.getLogger(__name__)


def resolve_prompts(config: dict[str, Any], profile: str | None) -> list[str]:
    """Resolve one configured prompt profile or the legacy prompt list."""
    if profile is None:
        prompts = config.get("prompts", [])
    else:
        profiles = config.get("prompt_profiles", {})
        if profile not in profiles:
            available = ", ".join(sorted(profiles)) or "none"
            raise ValueError(
                f"Unknown prompt profile '{profile}'; available profiles: {available}"
            )
        prompts = profiles[profile]
    if not prompts or not all(isinstance(prompt, str) and prompt.strip() for prompt in prompts):
        raise ValueError("A prompt profile must contain at least one non-empty string")
    return [prompt.strip() for prompt in prompts]


def run_detectors(
    samples: list[PreparedSample],
    model_names: list[str],
    *,
    model_cache: Path,
    device: str = "auto",
    prompt_profile: str | None = None,
    prompt_profiles: dict[str, list[str]] | None = None,
    pipeline_config: dict[str, Any] | None = None,
    appearance_config: dict[str, Any] | None = None,
    chip_edge_margin_px: float = 2.0,
    crop_profiles: Mapping[str, Mapping[str, object]] | None = None,
) -> tuple[list[Detection], dict[str, Any]]:
    """Run specialized detectors on their model-owned crop grids."""
    preferred_device = _torch_device(device)
    all_detections: list[Detection] = []
    metadata: dict[str, Any] = {}
    buildings: dict[str, list[tuple[str, Any]]] = defaultdict(list)
    for sample in samples:
        for building in sample.buildings:
            buildings[sample.sample_id].append(
                (building.building_id, building.geometry)
            )
    for model_name in model_names:
        definition = model_definition(model_name)
        if definition.kind != "specialized":
            raise ValueError(
                f"Zero-shot model {model_name} requires proposal-centred crops"
            )
        missing_crops = [
            sample.sample_id
            for sample in samples
            if model_name not in sample.chips_by_model
        ]
        if missing_crops:
            raise ValueError(
                f"Model {model_name} has no owned crops for: "
                f"{', '.join(missing_crops)}"
            )
        chips = [
            chip
            for sample in samples
            for chip in sample.chips_by_model.get(model_name, ())
        ]
        crop_profile = dict(
            (crop_profiles or {}).get(model_name, definition.crop_profile)
        )
        config = load_model_config(model_name)
        runtime_config = dict(config)
        effective = (
            effective_model_settings(pipeline_config, model_name)
            if pipeline_config is not None
            else None
        )
        if effective is not None:
            runtime_config.update(effective["parameters"])
            if definition.supports_vocabulary:
                vocabulary = effective["vocabulary"]
                runtime_config["prompts"] = [
                    *vocabulary["positive_labels"],
                    *vocabulary["negative_labels"],
                ]
        else:
            runtime_config["prompt_profiles"] = {
                **dict(config.get("prompt_profiles", {})),
                **dict(prompt_profiles or {}),
            }
            runtime_config["prompts"] = resolve_prompts(
                runtime_config,
                prompt_profile,
            )
        resolved_parameters = (
            effective["parameters"]
            if effective is not None
            else definition.defaults
        )
        started = time.monotonic()
        devices_to_try = [preferred_device]
        if preferred_device == "cuda":
            devices_to_try.append("cpu")
        model_detections: list[Detection] | None = None
        errors: list[str] = []
        used_device = devices_to_try[-1]
        for attempt_device in devices_to_try:
            close: Callable[[], None] | None = None
            try:
                log.info("Loading %s on %s", model_name, attempt_device)
                infer, close = _runner_for(
                    model_name, runtime_config, attempt_device, model_cache
                )
                candidate_detections: list[Detection] = []
                for chip in chips:
                    image = _chip_image(chip)
                    raw_detections = infer(image)
                    for index, raw in enumerate(raw_detections, start=1):
                        geometry = pixel_box_to_polygon(raw.bbox, chip.transform)
                        native_geometry: BaseGeometry | None = None
                        native_mask: np.ndarray | None = None
                        if raw.mask is not None:
                            native_geometry, native_mask = _native_mask_geometry(
                                raw.mask,
                                transform=chip.transform,
                                width=chip.width,
                                height=chip.height,
                            )
                        building_id = chip.building_id
                        overlap = 0.0
                        if geometry.area > 0:
                            for candidate_id, building in buildings[chip.sample_id]:
                                candidate_overlap = (
                                    geometry.intersection(building.buffer(2.0)).area
                                    / geometry.area
                                )
                                if candidate_overlap > overlap:
                                    building_id = candidate_id
                                    overlap = candidate_overlap
                        candidate_detections.append(
                            Detection(
                                detection_id=(
                                    f"{model_name}-{chip.sample_id}-{chip.chip_id}-d{index:03d}"
                                ),
                                sample_id=chip.sample_id,
                                chip_id=chip.chip_id,
                                building_id=building_id,
                                model=model_name,
                                label=raw.label,
                                score=raw.score,
                                bbox_px=raw.bbox,
                                geometry=geometry,
                                image_width=chip.width,
                                image_height=chip.height,
                                building_overlap=float(overlap),
                                transform=chip.transform,
                                appearance={
                                    **appearance_metrics(
                                        image,
                                        raw.bbox,
                                        appearance_config or {},
                                    ),
                                    "crop_strategy": "regular_grid",
                                    "crop_model": model_name,
                                    "crop_profile": crop_profile,
                                    "clear_proposal_score": resolved_parameters.get(
                                        "clear_proposal_score", 0.70
                                    ),
                                },
                                native_geometry=native_geometry,
                                native_mask=native_mask,
                            )
                        )
                model_detections = candidate_detections
                used_device = attempt_device
                break
            except Exception as error:
                errors.append(f"{attempt_device}: {type(error).__name__}: {error}")
                if attempt_device != "cuda" or not _is_cuda_failure(error):
                    break
                log.warning("%s failed on CUDA; retrying on CPU: %s", model_name, error)
            finally:
                if close is not None:
                    close()
                else:
                    _release_torch()

        if model_detections is None:
            metadata[model_name] = {
                "status": "failed",
                "errors": errors,
                "time_s": round(time.monotonic() - started, 2),
                "model_name": config.get("model_name"),
                "model_revision": config.get("model_revision"),
                **(
                    {
                        "vocabulary": effective.get("vocabulary"),
                        "vocabulary_source": effective.get("vocabulary_source"),
                    }
                    if effective is not None
                    else {"prompt_profile": prompt_profile}
                ),
            }
            continue

        grouped: dict[str, list[Detection]] = defaultdict(list)
        for detection in model_detections:
            grouped[detection.sample_id].append(detection)
        kept = [
            detection
            for group in grouped.values()
            for detection in non_maximum_suppression(
                group,
                iou_threshold=float(runtime_config.get("nms_iou_threshold", 0.5)),
                edge_margin_px=chip_edge_margin_px,
            )
        ]
        kept_ids = {item.detection_id for item in kept}
        all_detections.extend(
            replace(
                detection,
                appearance={
                    **detection.appearance,
                    "nms_kept": detection.detection_id in kept_ids,
                },
            )
            for detection in model_detections
        )
        metadata[model_name] = {
            "status": "ok",
            "device": used_device,
            "raw_count": len(model_detections),
            "detection_count": len(kept),
            "light_surface_count": sum(
                bool(item.appearance.get("light_surface_flag")) for item in kept
            ),
            "errors": errors,
            "time_s": round(time.monotonic() - started, 2),
            "model_name": config.get("model_name"),
            "model_revision": config.get("model_revision"),
            "crop_profile": crop_profile,
            **(
                {
                    "vocabulary": effective.get("vocabulary"),
                    "vocabulary_source": effective.get("vocabulary_source"),
                }
                if effective is not None
                else {"prompt_profile": prompt_profile}
            ),
            "parameters": {
                key: value
                for key, value in runtime_config.items()
                if key
                not in {
                    "description",
                    "module",
                    "project_model",
                    "prompt_profiles",
                }
            },
        }

    return all_detections, metadata

__all__ = [
    "RawDetection",
    "appearance_metrics",
    "contrastive_validation_scores",
    "group_proposals_for_validation",
    "resolve_prompts",
    "run_detectors",
    "validate_proposal_groups",
]
