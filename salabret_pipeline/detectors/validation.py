"""Group specialized proposals and collect contrastive evidence on centred crops."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import replace
from itertools import combinations
from pathlib import Path
from typing import Any, Callable
import math
import time

from PIL import Image
from rasterio.windows import Window
from shapely.ops import unary_union
import numpy as np
import rasterio

from ..agreement import geometry_to_pixel_box
from ..config import load_model_config
from ..model_catalog import model_definition
from ..types import Detection, PreparedSample

from .device import _is_cuda_failure, _release_torch, _torch_device
from .pixels import RawDetection
from .registry import _runner_for


def group_proposals_for_validation(
    detections: list[Detection],
    *,
    max_gap_m: float,
) -> list[list[Detection]]:
    """Group nearby proposal parts before classifying their regular pattern."""
    if max_gap_m < 0:
        raise ValueError("Proposal validation max_gap_m cannot be negative")
    grouped: dict[str, list[Detection]] = defaultdict(list)
    for detection in detections:
        grouped[detection.sample_id].append(detection)

    result: list[list[Detection]] = []
    for sample_id in sorted(grouped):
        sample_detections = grouped[sample_id]
        ordered = sorted(sample_detections, key=lambda item: item.detection_id)
        parents = list(range(len(ordered)))

        def root(index: int) -> int:
            while parents[index] != index:
                parents[index] = parents[parents[index]]
                index = parents[index]
            return index

        def union(first: int, second: int) -> None:
            first_root = root(first)
            second_root = root(second)
            if first_root != second_root:
                parents[second_root] = first_root

        for first_index, second_index in combinations(range(len(ordered)), 2):
            if (
                ordered[first_index].geometry.distance(
                    ordered[second_index].geometry
                )
                <= max_gap_m
            ):
                union(first_index, second_index)

        components: dict[int, list[Detection]] = defaultdict(list)
        for index, detection in enumerate(ordered):
            components[root(index)].append(detection)
        result.extend(
            sorted(
                components.values(),
                key=lambda component: min(
                    item.detection_id for item in component
                ),
            )
        )
    return result


def contrastive_validation_scores(
    detections: list[RawDetection],
    *,
    positive_labels: tuple[str, ...],
    minimum_positive_score: float,
    minimum_positive_negative_ratio: float,
    proposal_boxes: tuple[tuple[float, float, float, float], ...] | None = None,
    minimum_proposal_iom: float = 0.25,
) -> dict[str, object]:
    """Compare proposal-overlapping PV and confuser scores plus crop context."""
    if not 0.0 <= minimum_proposal_iom <= 1.0:
        raise ValueError(
            "Proposal validation minimum_proposal_iom must be between 0 and 1"
        )

    def intersection_over_minimum_area(
        first: tuple[float, float, float, float],
        second: tuple[float, float, float, float],
    ) -> float:
        intersection_width = max(
            0.0,
            min(first[2], second[2]) - max(first[0], second[0]),
        )
        intersection_height = max(
            0.0,
            min(first[3], second[3]) - max(first[1], second[1]),
        )
        intersection_area = intersection_width * intersection_height
        first_area = max(0.0, first[2] - first[0]) * max(
            0.0, first[3] - first[1]
        )
        second_area = max(0.0, second[2] - second[0]) * max(
            0.0, second[3] - second[1]
        )
        minimum_area = min(first_area, second_area)
        return intersection_area / minimum_area if minimum_area > 0.0 else 0.0

    if proposal_boxes is None:
        proposal_detections = detections
        context_detections: list[RawDetection] = []
    else:
        proposal_detections = []
        context_detections = []
        for detection in detections:
            maximum_iom = max(
                (
                    intersection_over_minimum_area(detection.bbox, proposal_box)
                    for proposal_box in proposal_boxes
                ),
                default=0.0,
            )
            target = (
                proposal_detections
                if maximum_iom >= minimum_proposal_iom
                else context_detections
            )
            target.append(detection)

    positive_set = set(positive_labels)
    positive = max(
        (item for item in proposal_detections if item.label in positive_set),
        key=lambda item: item.score,
        default=None,
    )
    negative = max(
        (item for item in proposal_detections if item.label not in positive_set),
        key=lambda item: item.score,
        default=None,
    )
    context_positive = max(
        (item for item in context_detections if item.label in positive_set),
        key=lambda item: item.score,
        default=None,
    )
    context_negative = max(
        (item for item in context_detections if item.label not in positive_set),
        key=lambda item: item.score,
        default=None,
    )
    positive_score = positive.score if positive is not None else 0.0
    negative_score = negative.score if negative is not None else 0.0
    ratio = positive_score / max(negative_score, 1e-6)
    contrastive_accepted = (
        positive_score >= minimum_positive_score
        and ratio >= minimum_positive_negative_ratio
    )
    return {
        "accepted": contrastive_accepted,
        "acceptance_rule": "contrastive" if contrastive_accepted else None,
        "positive_score": positive_score,
        "negative_score": negative_score,
        "positive_negative_ratio": ratio,
        "positive_label": positive.label if positive is not None else None,
        "negative_label": negative.label if negative is not None else None,
        "context_positive_score": (
            context_positive.score if context_positive is not None else 0.0
        ),
        "context_negative_score": (
            context_negative.score if context_negative is not None else 0.0
        ),
        "context_positive_label": (
            context_positive.label if context_positive is not None else None
        ),
        "context_negative_label": (
            context_negative.label if context_negative is not None else None
        ),
    }


def validate_proposal_groups(
    samples: list[PreparedSample],
    detections: list[Detection],
    *,
    config: dict[str, Any],
    model_cache: Path,
    device: str = "auto",
) -> tuple[list[Detection], dict[str, Any]]:
    """Return proposal-linked contrastive evidence from one zero-shot model."""
    raw_proposal_models = config.get("proposal_models")
    proposal_models = (
        tuple(str(value) for value in raw_proposal_models)
        if isinstance(raw_proposal_models, (list, tuple))
        else (str(config["proposal_model"]),)
    )
    proposal_model_set = set(proposal_models)
    proposals = [item for item in detections if item.model in proposal_model_set]
    groups = group_proposals_for_validation(
        proposals,
        max_gap_m=float(config.get("max_gap_m", 2.0)),
    )
    if not groups:
        return [], {
            "status": "skipped",
            "reason": f"no proposals from {', '.join(proposal_models)}",
        }

    positive_labels = tuple(str(value) for value in config["positive_labels"])
    negative_labels = tuple(str(value) for value in config["negative_labels"])
    source_model = str(config["model"])
    validator_model = str(config.get("output_model", source_model))
    crop_profile = dict(model_definition(source_model).crop_profile)
    configured_crop = config.get("crop_profile", {})
    if not isinstance(configured_crop, dict):
        raise ValueError("Zero-shot crop_profile must be a mapping")
    crop_profile.update(configured_crop)
    if crop_profile.get("strategy") != "proposal_centered":
        raise ValueError("Zero-shot validation requires proposal_centered crops")
    model_config = load_model_config(source_model)
    runtime_config = dict(model_config)
    runtime_config.update(dict(config.get("model_parameters", {})))
    runtime_config["prompts"] = [*positive_labels, *negative_labels]
    runtime_config["cache_dir"] = str(model_cache / "huggingface")
    runtime_config["score_threshold"] = float(
        config.get("score_threshold", 0.01)
    )
    if model_definition(source_model).adapter == "transformers_grounding_dino":
        runtime_config["box_threshold"] = runtime_config["score_threshold"]
        runtime_config["text_threshold"] = runtime_config["score_threshold"]
        runtime_config["separate_prompts"] = True
    sample_by_id = {sample.sample_id: sample for sample in samples}
    started = time.monotonic()
    preferred_device = _torch_device(device)
    devices_to_try = [preferred_device] + (
        ["cpu"] if preferred_device == "cuda" else []
    )
    errors: list[str] = []

    for attempt_device in devices_to_try:
        close: Callable[[], None] | None = None
        try:
            infer, close = _runner_for(
                source_model,
                runtime_config,
                attempt_device,
                model_cache,
            )
            validations: list[Detection] = []
            accepted_group_count = 0
            for group_index, group in enumerate(groups, start=1):
                sample = sample_by_id[group[0].sample_id]
                group_geometry = unary_union(
                    [item.geometry for item in group]
                ).envelope
                with rasterio.open(sample.context_path) as dataset:
                    pixel_box = geometry_to_pixel_box(
                        group_geometry,
                        dataset.transform,
                        dataset.width,
                        dataset.height,
                    )
                    proposal_pixel_boxes = tuple(
                        geometry_to_pixel_box(
                            item.geometry,
                            dataset.transform,
                            dataset.width,
                            dataset.height,
                        )
                        for item in group
                    )
                    resolution_x = abs(float(dataset.transform.a))
                    resolution_y = abs(float(dataset.transform.e))
                    bounds = group_geometry.bounds
                    required_size_m = max(
                        bounds[2] - bounds[0],
                        bounds[3] - bounds[1],
                    ) + 2 * float(crop_profile["padding_m"])
                    crop_size_m = max(
                        required_size_m,
                        float(crop_profile["minimum_size_m"]),
                    )
                    crop_size_m = max(
                        min(crop_size_m, float(crop_profile["maximum_size_m"])),
                        bounds[2] - bounds[0],
                        bounds[3] - bounds[1],
                    )
                    crop_width = min(
                        dataset.width,
                        max(1, math.ceil(crop_size_m / resolution_x)),
                    )
                    crop_height = min(
                        dataset.height,
                        max(1, math.ceil(crop_size_m / resolution_y)),
                    )
                    centre_x = (pixel_box[0] + pixel_box[2]) / 2
                    centre_y = (pixel_box[1] + pixel_box[3]) / 2
                    column_offset = min(
                        max(0, math.floor(centre_x - crop_width / 2)),
                        dataset.width - crop_width,
                    )
                    row_offset = min(
                        max(0, math.floor(centre_y - crop_height / 2)),
                        dataset.height - crop_height,
                    )
                    crop_window = Window(
                        column_offset,
                        row_offset,
                        crop_width,
                        crop_height,
                    )
                    crop_data = dataset.read(
                        indexes=(1, 2, 3), window=crop_window
                    ).transpose(1, 2, 0)
                    crop_profile_for_write = dataset.profile.copy()
                    crop_transform = dataset.window_transform(crop_window)
                    crop_bounds = list(
                        rasterio.transform.array_bounds(
                            crop_height,
                            crop_width,
                            crop_transform,
                        )
                    )
                crop_id = f"{source_model}-proposal-g{group_index:03d}"
                crop_path = (
                    sample.context_path.parent
                    / "crops"
                    / source_model
                    / f"{crop_id}.tif"
                )
                crop_path.parent.mkdir(parents=True, exist_ok=True)
                crop_profile_for_write.update(
                    width=crop_width,
                    height=crop_height,
                    count=3,
                    transform=crop_transform,
                    compress="deflate",
                    predictor=2,
                )
                with rasterio.open(
                    crop_path, "w", **crop_profile_for_write
                ) as destination:
                    destination.write(crop_data.transpose(2, 0, 1))
                if crop_data.dtype != np.uint8:
                    finite = crop_data[np.isfinite(crop_data)]
                    maximum = float(finite.max()) if finite.size else 0.0
                    crop_data = (
                        np.clip(crop_data / maximum * 255, 0, 255).astype(np.uint8)
                        if maximum > 0
                        else np.zeros(crop_data.shape, dtype=np.uint8)
                    )
                crop = Image.fromarray(crop_data, mode="RGB")
                crop_proposal_boxes = tuple(
                    (
                        proposal_box[0] - column_offset,
                        proposal_box[1] - row_offset,
                        proposal_box[2] - column_offset,
                        proposal_box[3] - row_offset,
                    )
                    for proposal_box in proposal_pixel_boxes
                )
                raw_detections = infer(crop)
                scores = contrastive_validation_scores(
                    raw_detections,
                    positive_labels=positive_labels,
                    minimum_positive_score=float(
                        config.get("minimum_positive_score", 0.02)
                    ),
                    minimum_positive_negative_ratio=float(
                        config.get("minimum_positive_negative_ratio", 0.65)
                    ),
                    proposal_boxes=crop_proposal_boxes,
                    minimum_proposal_iom=float(
                        config.get("minimum_proposal_iom", 0.25)
                    ),
                )
                if bool(scores["accepted"]):
                    accepted_group_count += 1
                selected_label = (
                    scores["positive_label"]
                    if scores["accepted"]
                    else scores["negative_label"]
                ) or "no contrastive match"
                selected_score = (
                    scores["positive_score"]
                    if scores["accepted"]
                    else scores["negative_score"]
                )
                group_id = (
                    f"{group[0].sample_id}-validation-{group_index:03d}"
                )
                for proposal in group:
                    validations.append(
                        replace(
                            proposal,
                            detection_id=(
                                f"{validator_model}-{proposal.detection_id}"
                            ),
                            model=validator_model,
                            label=str(selected_label),
                            score=float(selected_score),
                            native_geometry=None,
                            native_mask=None,
                            appearance={
                                "validation_accepted": bool(scores["accepted"]),
                                "validation_acceptance_rule": scores[
                                    "acceptance_rule"
                                ],
                                "validation_positive_label": scores[
                                    "positive_label"
                                ],
                                "validation_negative_label": scores[
                                    "negative_label"
                                ],
                                "validation_context_positive_label": scores[
                                    "context_positive_label"
                                ],
                                "validation_context_negative_label": scores[
                                    "context_negative_label"
                                ],
                                "validation_positive_score": float(
                                    scores["positive_score"]
                                ),
                                "validation_minimum_positive_score": float(
                                    config.get("minimum_positive_score", 0.02)
                                ),
                                "validation_minimum_positive_negative_ratio": float(
                                    config.get(
                                        "minimum_positive_negative_ratio", 0.65
                                    )
                                ),
                                "validation_score_threshold": float(
                                    config.get("score_threshold", 0.01)
                                ),
                                "validation_negative_score": float(
                                    scores["negative_score"]
                                ),
                                "validation_positive_negative_ratio": float(
                                    scores["positive_negative_ratio"]
                                ),
                                "validation_context_positive_score": float(
                                    scores["context_positive_score"]
                                ),
                                "validation_context_negative_score": float(
                                    scores["context_negative_score"]
                                ),
                                "validation_minimum_proposal_iom": float(
                                    config.get("minimum_proposal_iom", 0.25)
                                ),
                                "validation_group": group_id,
                                "validation_source_detection_id": (
                                    proposal.detection_id
                                ),
                                "validation_source_model": proposal.model,
                                "clear_proposal_score": proposal.appearance.get(
                                    "clear_proposal_score",
                                    config.get("clear_proposal_score", 0.70),
                                ),
                                "crop_strategy": "proposal_centered",
                                "crop_profile": crop_profile,
                                "crop_bounds": crop_bounds,
                                "crop_transform": [
                                    crop_transform.a,
                                    crop_transform.b,
                                    crop_transform.c,
                                    crop_transform.d,
                                    crop_transform.e,
                                    crop_transform.f,
                                ],
                                "crop_width": crop.width,
                                "crop_height": crop.height,
                            },
                        )
                    )
            return validations, {
                "status": "ok",
                "device": attempt_device,
                "model_name": model_config.get("model_name"),
                "model_revision": model_config.get("model_revision"),
                "validator_model": source_model,
                "proposal_models": list(proposal_models),
                "crop_profile": crop_profile,
                "proposal_count": len(proposals),
                "group_count": len(groups),
                "accepted_group_count": accepted_group_count,
                "accepted_proposal_count": sum(
                    bool(item.appearance.get("validation_accepted"))
                    for item in validations
                ),
                "parameters": config,
                "errors": errors,
                "time_s": round(time.monotonic() - started, 2),
            }
        except Exception as error:
            errors.append(f"{attempt_device}: {type(error).__name__}: {error}")
            if attempt_device != "cuda" or not _is_cuda_failure(error):
                break
        finally:
            if close is not None:
                close()
            else:
                _release_torch()

    return [], {
        "status": "failed",
        "model_name": model_config.get("model_name"),
        "model_revision": model_config.get("model_revision"),
        "validator_model": source_model,
        "errors": errors,
        "time_s": round(time.monotonic() - started, 2),
    }
