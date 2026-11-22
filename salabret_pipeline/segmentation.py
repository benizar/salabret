"""SAM2 segmentation of cross-detector consensus boxes."""

from __future__ import annotations

import gc
import logging
import os
import time
from collections import defaultdict
from dataclasses import replace
from itertools import combinations
from pathlib import Path
from typing import Any

import numpy as np
import rasterio
from PIL import Image
from rasterio.features import shapes as raster_shapes
from shapely.geometry import shape
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from .config import load_model_config, load_task_defaults
from .model_catalog import model_definition, model_manifest
from .model_cache import cache_downloaded_weights
from .types import Consensus, Detection, PreparedSample, Segmentation

log = logging.getLogger(__name__)


def select_segmentation_prompts(
    consensuses: list[Consensus],
    *,
    candidate_policy: str = "all",
) -> list[Consensus]:
    """Select detector candidates under the configured segmentation policy."""
    if candidate_policy == "all":
        return list(consensuses)
    if candidate_policy == "accepted_only":
        return [item for item in consensuses if item.accepted_for_segmentation]
    raise ValueError(
        f"Unsupported segmentation candidate policy: {candidate_policy}"
    )


def group_segmentations(
    segmentations: list[Segmentation],
    *,
    max_gap_m: float,
) -> list[Segmentation]:
    """Assign nearby SAM parts to deterministic installation groups."""
    if max_gap_m < 0:
        raise ValueError("Installation grouping max_gap_m cannot be negative")

    by_sample: dict[str, list[Segmentation]] = defaultdict(list)
    for item in segmentations:
        by_sample[item.sample_id].append(item)

    installation_ids: dict[str, str] = {}
    for sample_id, sample_items in sorted(by_sample.items()):
        ordered = sorted(sample_items, key=lambda item: item.mask_id)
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

        components: dict[int, list[Segmentation]] = defaultdict(list)
        for index, item in enumerate(ordered):
            components[root(index)].append(item)
        ordered_components = sorted(
            components.values(),
            key=lambda component: min(item.mask_id for item in component),
        )
        for group_index, component in enumerate(ordered_components, start=1):
            installation_id = (
                f"{sample_id}-installation-{group_index:03d}"
            )
            for item in component:
                installation_ids[item.mask_id] = installation_id

    return [
        replace(item, installation_id=installation_ids[item.mask_id])
        for item in segmentations
    ]


def _read_rgb(path: Path) -> Image.Image:
    with rasterio.open(path) as dataset:
        data = dataset.read([1, 2, 3]).transpose(1, 2, 0)
    if data.dtype != np.uint8:
        maximum = float(np.nanmax(data)) if data.size else 0.0
        data = (
            np.clip(data / maximum * 255, 0, 255).astype(np.uint8)
            if maximum > 0
            else np.zeros(data.shape, dtype=np.uint8)
        )
    return Image.fromarray(data, mode="RGB")


def _mask_geometry(
    mask: np.ndarray,
    chip_path: Path,
) -> tuple[BaseGeometry | None, np.ndarray]:
    with rasterio.open(chip_path) as dataset:
        if mask.shape != (dataset.height, dataset.width):
            resized = Image.fromarray(mask.astype(np.uint8) * 255).resize(
                (dataset.width, dataset.height), Image.Resampling.NEAREST
            )
            mask = np.asarray(resized) > 0
        polygons = [
            shape(geometry)
            for geometry, value in raster_shapes(
                mask.astype(np.uint8), mask=mask, transform=dataset.transform
            )
            if value == 1
        ]
    if not polygons:
        return None, mask
    geometry = unary_union(polygons)
    if not geometry.is_valid:
        geometry = geometry.buffer(0)
    return (geometry if not geometry.is_empty else None), mask


def mask_quality_metrics(
    geometry: BaseGeometry,
    prompt_geometry: BaseGeometry,
    *,
    box_like_fill_threshold: float = 0.95,
) -> dict[str, float | bool]:
    """Measure whether a SAM mask behaves like its rectangular prompt."""
    area = float(geometry.area)
    envelope_area = float(geometry.envelope.area)
    rotated_rectangle = geometry.minimum_rotated_rectangle
    rotated_area = float(rotated_rectangle.area)
    rotated_perimeter = float(rotated_rectangle.length)
    prompt_area = float(prompt_geometry.area)
    axis_rectangularity = area / envelope_area if envelope_area > 0 else 0.0
    rotated_rectangularity = area / rotated_area if rotated_area > 0 else 0.0
    boundary_complexity = (
        float(geometry.length) / rotated_perimeter if rotated_perimeter > 0 else 0.0
    )
    return {
        "prompt_area_m2": prompt_area,
        "axis_aligned_rectangularity": axis_rectangularity,
        "rotated_rectangularity": rotated_rectangularity,
        "boundary_complexity": boundary_complexity,
        "mask_to_prompt_area_ratio": area / prompt_area if prompt_area > 0 else 0.0,
        "prompt_overlap_fraction": (
            float(geometry.intersection(prompt_geometry).area) / area
            if area > 0
            else 0.0
        ),
        "box_like_flag": rotated_rectangularity >= box_like_fill_threshold,
    }


def _segmentation_record(
    consensus: Consensus,
    geometry: BaseGeometry,
    *,
    mask_id: str,
    segmenter: str,
    proposal_model: str,
    raw_mask_path: Path | None,
    box_like_fill_threshold: float,
) -> Segmentation:
    quality = mask_quality_metrics(
        geometry,
        consensus.geometry,
        box_like_fill_threshold=box_like_fill_threshold,
    )
    return Segmentation(
        mask_id=mask_id,
        consensus_id=consensus.consensus_id,
        sample_id=consensus.sample_id,
        chip_id=consensus.chip_id,
        building_id=consensus.building_id,
        geometry=geometry,
        area_m2=float(geometry.area),
        prompt_area_m2=float(quality["prompt_area_m2"]),
        axis_aligned_rectangularity=float(
            quality["axis_aligned_rectangularity"]
        ),
        rotated_rectangularity=float(quality["rotated_rectangularity"]),
        boundary_complexity=float(quality["boundary_complexity"]),
        mask_to_prompt_area_ratio=float(quality["mask_to_prompt_area_ratio"]),
        prompt_overlap_fraction=float(quality["prompt_overlap_fraction"]),
        box_like_flag=bool(quality["box_like_flag"]),
        raw_mask_path=raw_mask_path,
        seed_centroid_distance_m=consensus.seed_centroid_distance_m,
        result_rank=consensus.result_rank,
        is_primary=consensus.is_primary,
        segmenter=segmenter,
        proposal_model=proposal_model,
    )


def segment_native_masks(
    consensuses: list[Consensus],
    detections: list[Detection],
    *,
    diagnostics_dir: Path | None = None,
    box_like_fill_threshold: float = 0.95,
) -> tuple[list[Segmentation], list[Consensus]]:
    """Use a proposal detector's native masks and return unresolved prompts."""
    by_id = {item.detection_id: item for item in detections}
    segmentations: list[Segmentation] = []
    unresolved: list[Consensus] = []
    for consensus in consensuses:
        detection = (
            by_id.get(consensus.prompt_detection_id)
            if consensus.prompt_detection_id is not None
            else None
        )
        if detection is None or detection.native_geometry is None:
            unresolved.append(consensus)
            continue
        mask_id = f"{consensus.consensus_id}-native"
        raw_mask_path: Path | None = None
        if diagnostics_dir is not None and detection.native_mask is not None:
            diagnostics_dir.mkdir(parents=True, exist_ok=True)
            raw_mask_path = diagnostics_dir / f"{mask_id}.png"
            Image.fromarray(
                detection.native_mask.astype(np.uint8) * 255,
                mode="L",
            ).save(raw_mask_path)
        segmentations.append(
            _segmentation_record(
                consensus,
                detection.native_geometry,
                mask_id=mask_id,
                segmenter=f"{detection.model}_native",
                proposal_model=detection.model,
                raw_mask_path=raw_mask_path,
                box_like_fill_threshold=box_like_fill_threshold,
            )
        )
    return segmentations, unresolved


def _release_cuda() -> None:
    try:
        import torch

        gc.collect()
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
    except ImportError:
        gc.collect()


def eligible_sam_prompt_consensuses(
    consensuses: list[Consensus],
    detections: list[Detection],
    *,
    prompt_models: tuple[str, ...],
) -> tuple[list[Consensus], int]:
    """Allow only prompt detections from selected specialized models."""
    prompt_model_set = set(prompt_models)
    detection_by_id = {
        detection.detection_id: detection for detection in detections
    }
    eligible: list[Consensus] = []
    invalid_prompt_count = 0
    for consensus in consensuses:
        prompt = detection_by_id.get(consensus.prompt_detection_id or "")
        if prompt is None or prompt.model not in prompt_model_set:
            invalid_prompt_count += 1
            continue
        if model_definition(prompt.model).kind == "specialized":
            eligible.append(consensus)
        else:
            invalid_prompt_count += 1
    return eligible, invalid_prompt_count


def readable_sam_prompt_consensuses(
    samples: list[PreparedSample],
    consensuses: list[Consensus],
) -> tuple[list[Consensus], int]:
    """Resolve prompt crops by sample and chip ID before loading SAM2."""
    chips = {
        (sample.sample_id, chip.chip_id): chip
        for sample in samples
        for chip in sample.chips
    }
    readable: list[Consensus] = []
    missing_prompt_crop_count = 0
    for consensus in consensuses:
        chip = chips.get((consensus.sample_id, consensus.chip_id))
        if chip is None or not chip.path.is_file():
            missing_prompt_crop_count += 1
            continue
        readable.append(consensus)
    return readable, missing_prompt_crop_count


def run_sam2(
    samples: list[PreparedSample],
    consensuses: list[Consensus],
    *,
    model_cache: Path,
    device: str = "auto",
    diagnostics_dir: Path | None = None,
    detections: list[Detection] | None = None,
    candidate_policy: str = "all",
    prompt_models: tuple[str, ...],
    segmenter_name: str | None = None,
) -> tuple[list[Segmentation], dict[str, Any]]:
    """Segment prompts from the explicitly selected detector allowlist."""
    name = segmenter_name or str(load_task_defaults()["new_project"]["segmenter"])
    manifest = model_manifest(name)
    if (manifest["status"] != "ready" or manifest["type"] != "segmenter"
            or manifest["adapter"] != "ultralytics_sam"):
        raise ValueError(f"Segmenter {name} has no supported executable adapter")
    candidates = select_segmentation_prompts(
        consensuses,
        candidate_policy=candidate_policy,
    )
    if not candidates:
        return [], {
            "status": "skipped",
            "reason": "no detector candidates",
            "candidate_policy": candidate_policy,
        }

    detection_values = detections or []
    detection_by_id = {
        detection.detection_id: detection for detection in detection_values
    }
    candidates, invalid_prompt_count = eligible_sam_prompt_consensuses(
        candidates,
        detection_values,
        prompt_models=prompt_models,
    )
    if not candidates:
        return [], {
            "status": "skipped",
            "reason": "no allowlisted detector prompts",
            "candidate_policy": candidate_policy,
            "invalid_prompt_count": invalid_prompt_count,
        }

    config = load_model_config(name)
    total_consensus_count = len(candidates)
    native_segmentations, candidates = segment_native_masks(
        candidates,
        detection_values,
        diagnostics_dir=diagnostics_dir,
        box_like_fill_threshold=float(
            config.get("box_like_fill_threshold", 0.95)
        ),
    )
    if not candidates:
        return native_segmentations, {
            "status": "ok",
            "device": "detector",
            "model_name": "native proposal masks",
            "consensus_count": total_consensus_count,
            "candidate_policy": candidate_policy,
            "native_mask_count": len(native_segmentations),
            "sam2_mask_count": 0,
            "invalid_prompt_count": invalid_prompt_count,
            "mask_count": len(native_segmentations),
            "box_like_mask_count": sum(
                item.box_like_flag for item in native_segmentations
            ),
            "errors": [],
            "time_s": 0.0,
        }
    candidates, missing_prompt_crop_count = readable_sam_prompt_consensuses(
        samples,
        candidates,
    )
    if not candidates:
        return native_segmentations, {
            "status": "ok" if native_segmentations else "skipped",
            "reason": "no readable prompt crops",
            "candidate_policy": candidate_policy,
            "consensus_count": total_consensus_count,
            "native_mask_count": len(native_segmentations),
            "sam2_mask_count": 0,
            "invalid_prompt_count": invalid_prompt_count,
            "missing_prompt_crop_count": missing_prompt_crop_count,
            "mask_count": len(native_segmentations),
            "errors": [],
            "time_s": 0.0,
        }
    ultralytics_dir = model_cache / "ultralytics"
    ultralytics_dir.mkdir(parents=True, exist_ok=True)
    os.environ["HOME"] = str(model_cache)
    os.environ["YOLO_CONFIG_DIR"] = str(ultralytics_dir)

    import torch
    from ultralytics import SAM, settings
    from ultralytics.utils.downloads import attempt_download_asset

    preferred_device = (
        "cuda" if device == "auto" and torch.cuda.is_available() else device
    )
    if preferred_device == "auto":
        preferred_device = "cpu"
    devices = [preferred_device] + (["cpu"] if preferred_device == "cuda" else [])
    weights_dir = ultralytics_dir / "weights"
    weights_dir.mkdir(parents=True, exist_ok=True)
    settings.update({"weights_dir": str(weights_dir)})
    weights_path = weights_dir / Path(config["model_name"]).name
    if not weights_path.exists():
        downloaded_path = Path(attempt_download_asset(config["model_name"]))
        cache_downloaded_weights(downloaded_path, weights_path)
    chips = {
        (sample.sample_id, chip.chip_id): chip
        for sample in samples
        for chip in sample.chips
    }
    grouped: dict[tuple[str, str], list[Consensus]] = defaultdict(list)
    for consensus in candidates:
        grouped[(consensus.sample_id, consensus.chip_id)].append(consensus)

    started = time.monotonic()
    errors: list[str] = []
    for attempt_device in devices:
        model = None
        try:
            model = SAM(str(weights_path))
            device_argument: int | str = 0 if attempt_device == "cuda" else "cpu"
            segmentations: list[Segmentation] = []
            for key, group in sorted(grouped.items()):
                chip = chips[key]
                image = _read_rgb(chip.path)
                ordered = sorted(group, key=lambda item: item.consensus_id)
                result = model.predict(
                    source=image,
                    bboxes=[list(item.bbox_px) for item in ordered],
                    imgsz=int(config.get("image_size_px", 512)),
                    conf=0.0,
                    device=device_argument,
                    half=attempt_device == "cuda",
                    verbose=False,
                )[0]
                if result.masks is None:
                    continue
                masks = result.masks.data.detach().cpu().numpy().astype(bool)
                for consensus, mask in zip(ordered, masks):
                    geometry, normalized_mask = _mask_geometry(mask, chip.path)
                    if geometry is None:
                        continue
                    mask_id = f"{consensus.consensus_id}-{name}"
                    raw_mask_path: Path | None = None
                    if diagnostics_dir is not None:
                        diagnostics_dir.mkdir(parents=True, exist_ok=True)
                        raw_mask_path = diagnostics_dir / f"{mask_id}.png"
                        Image.fromarray(
                            normalized_mask.astype(np.uint8) * 255,
                            mode="L",
                        ).save(raw_mask_path)
                    segmentations.append(
                        _segmentation_record(
                            consensus,
                            geometry,
                            mask_id=mask_id,
                            segmenter=name,
                            proposal_model=detection_by_id[
                                consensus.prompt_detection_id or ""
                            ].model,
                            raw_mask_path=raw_mask_path,
                            box_like_fill_threshold=float(
                                config.get("box_like_fill_threshold", 0.95)
                            ),
                        )
                    )
            all_segmentations = native_segmentations + segmentations
            return all_segmentations, {
                "status": "ok",
                "device": attempt_device,
                "model_name": config["model_name"],
                "consensus_count": total_consensus_count,
                "candidate_policy": candidate_policy,
                "native_mask_count": len(native_segmentations),
                "sam2_mask_count": len(segmentations),
                "invalid_prompt_count": invalid_prompt_count,
                "missing_prompt_crop_count": missing_prompt_crop_count,
                "mask_count": len(all_segmentations),
                "box_like_mask_count": sum(
                    item.box_like_flag for item in all_segmentations
                ),
                "errors": errors,
                "time_s": round(time.monotonic() - started, 2),
            }
        except Exception as error:
            errors.append(f"{attempt_device}: {type(error).__name__}: {error}")
            message = str(error).lower()
            if attempt_device != "cuda" or not any(
                value in message
                for value in ("cuda", "out of memory", "cublas", "half", "not implemented")
            ):
                break
            log.warning("SAM2 failed on CUDA; retrying on CPU: %s", error)
        finally:
            if model is not None:
                if getattr(model, "predictor", None) is not None:
                    predictor = model.predictor
                    if hasattr(predictor, "reset_image"):
                        predictor.reset_image()
                    model.predictor = None
                del model
            _release_cuda()

    return native_segmentations, {
        "status": "partial" if native_segmentations else "failed",
        "model_name": config["model_name"],
        "consensus_count": total_consensus_count,
        "candidate_policy": candidate_policy,
        "native_mask_count": len(native_segmentations),
        "sam2_mask_count": 0,
        "invalid_prompt_count": invalid_prompt_count,
        "missing_prompt_crop_count": missing_prompt_crop_count,
        "mask_count": len(native_segmentations),
        "errors": errors,
        "time_s": round(time.monotonic() - started, 2),
    }
