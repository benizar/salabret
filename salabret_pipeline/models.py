"""Lazy, sequential adapters for project detection models."""

from __future__ import annotations

import gc
import hashlib
import logging
import math
import os
import time
from collections import defaultdict
from dataclasses import dataclass, replace
from itertools import combinations
from pathlib import Path
from typing import Any, Callable, Mapping

import numpy as np
import rasterio
from affine import Affine
from PIL import Image
from rasterio.features import shapes as raster_shapes
from rasterio.windows import Window
from shapely.geometry import box, shape
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from .agreement import (
    geometry_to_pixel_box,
    non_maximum_suppression,
    pixel_box_to_polygon,
)
from .config import load_model_config
from .model_cache import cache_downloaded_weights
from .model_catalog import effective_model_settings, model_definition
from .model_adapters import DETECTOR_ADAPTERS
from .types import Detection, PreparedSample

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class RawDetection:
    """Detector output before geospatial conversion."""

    bbox: tuple[float, float, float, float]
    score: float
    label: str
    mask: np.ndarray | None = None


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


def _raster_image(path: Path) -> Image.Image:
    with rasterio.open(path) as dataset:
        data = dataset.read([1, 2, 3]).transpose(1, 2, 0)
    if data.dtype != np.uint8:
        finite = data[np.isfinite(data)]
        maximum = float(finite.max()) if finite.size else 0.0
        if maximum > 0:
            data = np.clip(data / maximum * 255, 0, 255).astype(np.uint8)
        else:
            data = np.zeros(data.shape, dtype=np.uint8)
    return Image.fromarray(data, mode="RGB")


def _chip_image(chip: Chip) -> Image.Image:
    return _raster_image(chip.path)


def _clip_box(
    values: list[float] | tuple[float, ...], width: int, height: int
) -> tuple[float, float, float, float] | None:
    x1, y1, x2, y2 = (float(value) for value in values)
    x1 = min(max(x1, 0.0), float(width))
    x2 = min(max(x2, 0.0), float(width))
    y1 = min(max(y1, 0.0), float(height))
    y2 = min(max(y2, 0.0), float(height))
    if x2 <= x1 or y2 <= y1:
        return None
    return x1, y1, x2, y2


def _native_mask_geometry(
    mask: np.ndarray,
    *,
    transform: Affine,
    width: int,
    height: int,
) -> tuple[BaseGeometry | None, np.ndarray]:
    """Convert one detector mask to source pixels and projected geometry."""
    normalized = np.asarray(mask, dtype=bool)
    if normalized.shape != (height, width):
        resized = Image.fromarray(normalized.astype(np.uint8) * 255).resize(
            (width, height), Image.Resampling.NEAREST
        )
        normalized = np.asarray(resized) > 0
    polygons = [
        shape(geometry)
        for geometry, value in raster_shapes(
            normalized.astype(np.uint8),
            mask=normalized,
            transform=transform,
        )
        if value == 1
    ]
    if not polygons:
        return None, normalized
    geometry = unary_union(polygons)
    if not geometry.is_valid:
        geometry = geometry.buffer(0)
    return (geometry if not geometry.is_empty else None), normalized


def appearance_metrics(
    image: Image.Image,
    bbox: tuple[float, float, float, float],
    config: dict[str, Any],
) -> dict[str, object]:
    """Summarize color, brightness, local contrast, and edges inside a box."""
    rgb = np.asarray(image.convert("RGB"), dtype=np.float32) / 255.0
    height, width = rgb.shape[:2]
    x1 = max(0, min(width, math.floor(bbox[0])))
    y1 = max(0, min(height, math.floor(bbox[1])))
    x2 = max(0, min(width, math.ceil(bbox[2])))
    y2 = max(0, min(height, math.ceil(bbox[3])))
    if x2 <= x1 or y2 <= y1:
        return {"pixel_count": 0, "light_surface_flag": False}

    maximum = rgb.max(axis=2)
    minimum = rgb.min(axis=2)
    saturation = np.divide(
        maximum - minimum,
        maximum,
        out=np.zeros_like(maximum),
        where=maximum > 0,
    )
    luminance = (
        0.2126 * rgb[:, :, 0]
        + 0.7152 * rgb[:, :, 1]
        + 0.0722 * rgb[:, :, 2]
    ) * 100.0
    inside_luminance = luminance[y1:y2, x1:x2]
    inside_saturation = saturation[y1:y2, x1:x2]

    light_threshold = float(config.get("light_luminance_threshold", 80))
    dark_threshold = float(config.get("dark_luminance_threshold", 35))
    light_fraction = float(np.mean(inside_luminance >= light_threshold))
    dark_fraction = float(np.mean(inside_luminance <= dark_threshold))
    median_luminance = float(np.median(inside_luminance))
    median_saturation = float(np.median(inside_saturation))

    if min(inside_luminance.shape) >= 2:
        gradient_y, gradient_x = np.gradient(inside_luminance)
        edge_density = float(
            np.mean(
                np.hypot(gradient_x, gradient_y)
                >= float(config.get("edge_gradient_threshold", 12))
            )
        )
    else:
        edge_density = 0.0

    margin = max(
        2,
        round(
            max(x2 - x1, y2 - y1)
            * float(config.get("ring_fraction", 0.20))
        ),
    )
    ring_x1 = max(0, x1 - margin)
    ring_y1 = max(0, y1 - margin)
    ring_x2 = min(width, x2 + margin)
    ring_y2 = min(height, y2 + margin)
    ring_values = luminance[ring_y1:ring_y2, ring_x1:ring_x2]
    ring_mask = np.ones(ring_values.shape, dtype=bool)
    ring_mask[
        y1 - ring_y1 : y2 - ring_y1,
        x1 - ring_x1 : x2 - ring_x1,
    ] = False
    surrounding = ring_values[ring_mask]
    local_contrast = (
        float(np.median(surrounding) - median_luminance)
        if surrounding.size
        else 0.0
    )

    luminance_histogram = np.histogram(
        inside_luminance,
        bins=int(config.get("luminance_bins", 10)),
        range=(0, 100),
    )[0]
    saturation_histogram = np.histogram(
        inside_saturation,
        bins=int(config.get("saturation_bins", 10)),
        range=(0, 1),
    )[0]
    pixel_count = int(inside_luminance.size)
    light_surface_flag = (
        light_fraction >= float(config.get("light_fraction_warning", 0.60))
        and median_saturation
        <= float(config.get("low_saturation_warning", 0.25))
        and local_contrast <= 0
    )
    return {
        "pixel_count": pixel_count,
        "median_luminance": round(median_luminance, 3),
        "light_pixel_fraction": round(light_fraction, 4),
        "dark_pixel_fraction": round(dark_fraction, 4),
        "median_saturation": round(median_saturation, 4),
        "local_luminance_contrast": round(local_contrast, 3),
        "edge_density": round(edge_density, 4),
        "light_surface_flag": light_surface_flag,
        "luminance_histogram": [
            round(float(value) / pixel_count, 4) for value in luminance_histogram
        ],
        "saturation_histogram": [
            round(float(value) / pixel_count, 4) for value in saturation_histogram
        ],
    }


def _torch_device(requested: str) -> str:
    import torch

    if requested != "auto":
        return requested
    return "cuda" if torch.cuda.is_available() else "cpu"


def _release_torch() -> None:
    try:
        import torch

        gc.collect()
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
    except ImportError:
        gc.collect()


def _groundingdino_runner(
    config: dict[str, Any], device_name: str, model_cache: Path | None = None,
) -> tuple[Callable[[Image.Image], list[RawDetection]], Callable[[], None]]:
    import torch
    from transformers import AutoConfig, AutoModelForZeroShotObjectDetection, AutoProcessor

    checkpoint = config["model_name"]
    revision = config.get("model_revision")
    cache_dir = config.get("cache_dir")
    if cache_dir is None and model_cache is not None:
        cache_dir = str(model_cache / "huggingface")
    if cache_dir is not None:
        cache_root = Path(cache_dir)
        repository_name = f"models--{str(checkpoint).replace('/', '--')}"
        legacy_cache = cache_root / "hub"
        if (not (cache_root / repository_name).is_dir()
                and (legacy_cache / repository_name).is_dir()):
            # Older runs used HF_HOME/hub instead of an explicit cache_dir.
            cache_dir = str(legacy_cache)
    use_half = device_name == "cuda" and bool(config.get("half_precision", False))
    dtype = torch.float16 if use_half else torch.float32
    model_config = AutoConfig.from_pretrained(
        checkpoint, revision=revision, cache_dir=cache_dir,
    )
    model_config.disable_custom_kernels = True
    processor = AutoProcessor.from_pretrained(
        checkpoint, revision=revision, cache_dir=cache_dir,
    )
    model = AutoModelForZeroShotObjectDetection.from_pretrained(
        checkpoint,
        revision=revision,
        cache_dir=cache_dir,
        config=model_config,
        torch_dtype=dtype,
        use_safetensors=True,
    ).to(device_name).eval()
    prompts = list(config["prompts"])
    separate_prompts = bool(config.get("separate_prompts", False))

    def infer_caption(
        image: Image.Image,
        caption: str,
        label_override: str | None = None,
    ) -> list[RawDetection]:
        inputs = processor(
            images=image,
            text=caption,
            size={
                "shortest_edge": int(config.get("shortest_edge_px", 512)),
                "longest_edge": int(config.get("longest_edge_px", 768)),
            },
            return_tensors="pt",
        )
        inputs = {name: value.to(device_name) for name, value in inputs.items()}
        inputs["pixel_values"] = inputs["pixel_values"].to(dtype)
        with torch.inference_mode():
            outputs = model(**inputs)
        result = processor.post_process_grounded_object_detection(
            outputs,
            inputs["input_ids"],
            box_threshold=float(config.get("box_threshold", 0.20)),
            text_threshold=float(config.get("text_threshold", 0.20)),
            target_sizes=[(image.height, image.width)],
        )[0]
        label_values = result.get("text_labels", result.get("labels", []))
        if hasattr(label_values, "tolist"):
            label_values = label_values.tolist()
        raw: list[RawDetection] = []
        for index, (box_values, score_value) in enumerate(
            zip(result["boxes"].detach().cpu().tolist(), result["scores"].detach().cpu().tolist())
        ):
            clipped = _clip_box(box_values, image.width, image.height)
            if clipped is None:
                continue
            label_value = (
                label_values[index]
                if index < len(label_values)
                else "photovoltaic"
            )
            if label_override is not None:
                label = label_override
            elif isinstance(label_value, int):
                label = (
                    prompts[label_value]
                    if 0 <= label_value < len(prompts)
                    else "photovoltaic"
                )
            else:
                label = str(label_value)
            raw.append(RawDetection(clipped, float(score_value), label))
        return raw

    def infer(image: Image.Image) -> list[RawDetection]:
        if separate_prompts:
            return [
                detection
                for prompt in prompts
                for detection in infer_caption(
                    image,
                    prompt.rstrip(".") + ".",
                    prompt,
                )
            ]
        caption = ". ".join(prompt.rstrip(".") for prompt in prompts) + "."
        return infer_caption(image, caption)

    def close() -> None:
        nonlocal model, processor
        del model
        del processor
        _release_torch()

    return infer, close


def _owlv2_runner(
    config: dict[str, Any], device_name: str, model_cache: Path | None = None,
) -> tuple[Callable[[Image.Image], list[RawDetection]], Callable[[], None]]:
    import torch
    from transformers import AutoModelForZeroShotObjectDetection, AutoProcessor

    checkpoint = config["model_name"]
    revision = config.get("model_revision")
    cache_dir = config.get("cache_dir")
    if cache_dir is None and model_cache is not None:
        cache_dir = str(model_cache / "huggingface")
    dtype = torch.float16 if device_name == "cuda" else torch.float32
    processor = AutoProcessor.from_pretrained(
        checkpoint,
        revision=revision,
        cache_dir=cache_dir,
    )
    model = AutoModelForZeroShotObjectDetection.from_pretrained(
        checkpoint,
        revision=revision,
        cache_dir=cache_dir,
        torch_dtype=dtype,
        use_safetensors=True,
    ).to(device_name).eval()
    prompts = list(config["prompts"])

    def infer(image: Image.Image) -> list[RawDetection]:
        inputs = processor(text=[prompts], images=image, return_tensors="pt")
        inputs = {name: value.to(device_name) for name, value in inputs.items()}
        inputs["pixel_values"] = inputs["pixel_values"].to(dtype)
        with torch.inference_mode():
            outputs = model(**inputs)
        result = processor.post_process_object_detection(
            outputs=outputs,
            threshold=float(config.get("score_threshold", 0.10)),
            target_sizes=torch.tensor(
                [(image.height, image.width)], device=device_name
            ),
        )[0]
        raw: list[RawDetection] = []
        for box_values, score_value, label_value in zip(
            result["boxes"].detach().cpu().tolist(),
            result["scores"].detach().cpu().tolist(),
            result["labels"].detach().cpu().tolist(),
        ):
            clipped = _clip_box(box_values, image.width, image.height)
            if clipped is None:
                continue
            label_index = int(label_value)
            label = prompts[label_index] if 0 <= label_index < len(prompts) else "photovoltaic"
            raw.append(RawDetection(clipped, float(score_value), label))
        return raw

    def close() -> None:
        nonlocal model, processor
        del model
        del processor
        _release_torch()

    return infer, close


def _yoloworld_runner(
    config: dict[str, Any], device_name: str, model_cache: Path
) -> tuple[Callable[[Image.Image], list[RawDetection]], Callable[[], None]]:
    ultralytics_dir = model_cache / "ultralytics"
    ultralytics_dir.mkdir(parents=True, exist_ok=True)
    os.environ["HOME"] = str(model_cache)
    os.environ["YOLO_CONFIG_DIR"] = str(ultralytics_dir)

    from ultralytics import YOLOWorld, settings
    from ultralytics.utils.downloads import attempt_download_asset

    weights_dir = ultralytics_dir / "weights"
    weights_dir.mkdir(parents=True, exist_ok=True)
    settings.update({"weights_dir": str(weights_dir)})
    weights_path = weights_dir / Path(config["model_name"]).name
    if not weights_path.exists():
        downloaded_path = Path(attempt_download_asset(config["model_name"]))
        cache_downloaded_weights(downloaded_path, weights_path)
    expected_sha256 = config.get("weights_sha256")
    if expected_sha256:
        with weights_path.open("rb") as stream:
            actual_sha256 = hashlib.file_digest(stream, "sha256").hexdigest()
        if actual_sha256 != expected_sha256:
            raise ValueError(
                f"YOLO-World weights checksum mismatch: {actual_sha256}"
            )
    model = YOLOWorld(str(weights_path))
    prompts = list(config["prompts"])
    model.set_classes(prompts)
    if getattr(model.model, "clip_model", None) is not None:
        model.model.clip_model = None
        gc.collect()
    device_argument: int | str = 0 if device_name == "cuda" else "cpu"

    def infer(image: Image.Image) -> list[RawDetection]:
        result = model.predict(
            source=image,
            imgsz=int(config.get("image_size_px", 640)),
            conf=float(config.get("score_threshold", 0.10)),
            max_det=int(config.get("max_detections", 100)),
            device=device_argument,
            half=device_name == "cuda",
            verbose=False,
        )[0]
        if result.boxes is None:
            return []
        raw: list[RawDetection] = []
        for box_values, score_value, label_value in zip(
            result.boxes.xyxy.float().cpu().tolist(),
            result.boxes.conf.float().cpu().tolist(),
            result.boxes.cls.int().cpu().tolist(),
        ):
            clipped = _clip_box(box_values, image.width, image.height)
            if clipped is None:
                continue
            raw.append(
                RawDetection(
                    clipped,
                    float(score_value),
                    str(result.names[int(label_value)]),
                )
            )
        return raw

    def close() -> None:
        nonlocal model
        if getattr(model, "predictor", None) is not None:
            model.predictor = None
        del model
        _release_torch()

    return infer, close


def _hf_ultralytics_segmentation_runner(
    config: dict[str, Any], device_name: str, model_cache: Path
) -> tuple[Callable[[Image.Image], list[RawDetection]], Callable[[], None]]:
    from huggingface_hub import hf_hub_download

    ultralytics_dir = model_cache / "ultralytics"
    ultralytics_dir.mkdir(parents=True, exist_ok=True)
    os.environ["HOME"] = str(model_cache)
    os.environ["YOLO_CONFIG_DIR"] = str(ultralytics_dir)

    from ultralytics import YOLO

    weights_path = hf_hub_download(
        repo_id=str(config["model_name"]),
        filename=str(config.get("weights_file", "best.pt")),
        revision=config.get("model_revision"),
        cache_dir=model_cache / "huggingface",
    )
    model = YOLO(weights_path)
    device_argument: int | str = 0 if device_name == "cuda" else "cpu"

    def infer(image: Image.Image) -> list[RawDetection]:
        result = model.predict(
            source=image,
            imgsz=int(config.get("image_size_px", 640)),
            conf=float(config.get("score_threshold", 0.25)),
            max_det=int(config.get("max_detections", 100)),
            device=device_argument,
            half=device_name == "cuda",
            retina_masks=True,
            verbose=False,
        )[0]
        if result.boxes is None:
            return []
        masks = (
            result.masks.data.detach().cpu().numpy()
            if result.masks is not None
            else None
        )
        raw: list[RawDetection] = []
        for index, (box_values, score_value, label_value) in enumerate(
            zip(
                result.boxes.xyxy.float().cpu().tolist(),
                result.boxes.conf.float().cpu().tolist(),
                result.boxes.cls.int().cpu().tolist(),
            )
        ):
            clipped = _clip_box(box_values, image.width, image.height)
            if clipped is None:
                continue
            raw.append(
                RawDetection(
                    clipped,
                    float(score_value),
                    str(result.names[int(label_value)]),
                    mask=(masks[index] > 0.5 if masks is not None else None),
                )
            )
        return raw

    def close() -> None:
        nonlocal model
        if getattr(model, "predictor", None) is not None:
            model.predictor = None
        del model
        _release_torch()

    return infer, close


def _hf_ultralytics_detection_runner(
    config: dict[str, Any], device_name: str, model_cache: Path
) -> tuple[Callable[[Image.Image], list[RawDetection]], Callable[[], None]]:
    from huggingface_hub import hf_hub_download

    ultralytics_dir = model_cache / "ultralytics"
    ultralytics_dir.mkdir(parents=True, exist_ok=True)
    os.environ["HOME"] = str(model_cache)
    os.environ["YOLO_CONFIG_DIR"] = str(ultralytics_dir)

    from ultralytics import YOLO

    weights_path = hf_hub_download(
        repo_id=str(config["model_name"]),
        filename=str(config["weights_file"]),
        revision=config.get("model_revision"),
        cache_dir=model_cache / "huggingface",
    )
    model = YOLO(weights_path)
    device_argument: int | str = 0 if device_name == "cuda" else "cpu"

    def infer(image: Image.Image) -> list[RawDetection]:
        result = model.predict(
            source=image,
            classes=([int(config["class_id"])] if "class_id" in config else None),
            imgsz=int(config.get("image_size_px", 640)),
            conf=float(config.get("score_threshold", 0.05)),
            iou=float(config.get("iou_threshold", 0.5)),
            max_det=int(config.get("max_detections", 100)),
            device=device_argument,
            half=device_name == "cuda",
            verbose=False,
        )[0]
        if result.boxes is None:
            return []
        raw: list[RawDetection] = []
        for box_values, score_value, label_value in zip(
            result.boxes.xyxy.float().cpu().tolist(),
            result.boxes.conf.float().cpu().tolist(),
            result.boxes.cls.int().cpu().tolist(),
        ):
            clipped = _clip_box(box_values, image.width, image.height)
            if clipped is None:
                continue
            raw.append(
                RawDetection(
                    clipped,
                    float(score_value),
                    str(result.names[int(label_value)]),
                )
            )
        return raw

    def close() -> None:
        nonlocal model
        if getattr(model, "predictor", None) is not None:
            model.predictor = None
        del model
        _release_torch()

    return infer, close


def _omdet_runner(
    config: dict[str, Any], device_name: str, model_cache: Path
) -> tuple[Callable[[Image.Image], list[RawDetection]], Callable[[], None]]:
    import torch
    from transformers import AutoConfig, AutoProcessor, OmDetTurboForObjectDetection

    checkpoint = str(config["model_name"])
    revision = config.get("model_revision")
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
    ).to(device_name).eval()
    prompts = list(config["prompts"])

    def infer(image: Image.Image) -> list[RawDetection]:
        inputs = processor(images=image, text=prompts, return_tensors="pt")
        inputs = {name: value.to(device_name) for name, value in inputs.items()}
        with torch.inference_mode():
            outputs = model(**inputs)
        result = processor.post_process_grounded_object_detection(
            outputs,
            classes=prompts,
            target_sizes=[image.size[::-1]],
            score_threshold=float(config.get("score_threshold", 0.10)),
            nms_threshold=float(config.get("nms_iou_threshold", 0.3)),
        )[0]
        classes = result.get("classes", [])
        if hasattr(classes, "tolist"):
            classes = classes.tolist()
        detections: list[RawDetection] = []
        for index, (box_values, score_value) in enumerate(
            zip(
                result["boxes"].detach().cpu().tolist(),
                result["scores"].detach().cpu().tolist(),
            )
        ):
            clipped = _clip_box(box_values, image.width, image.height)
            if clipped is None:
                continue
            label_value = classes[index] if index < len(classes) else "photovoltaic"
            if isinstance(label_value, int) and 0 <= label_value < len(prompts):
                label_value = prompts[label_value]
            detections.append(
                RawDetection(clipped, float(score_value), str(label_value))
            )
        return sorted(
            detections,
            key=lambda item: item.score,
            reverse=True,
        )[: int(config.get("max_detections", 100))]

    def close() -> None:
        nonlocal model, processor
        del model
        del processor
        _release_torch()

    return infer, close


def _semantic_mask_detections(
    probability: np.ndarray,
    *,
    threshold: float,
    minimum_component_pixels: int,
    max_detections: int,
    output_label: str = "object",
) -> list[RawDetection]:
    """Convert one semantic probability surface into instance-like components."""
    from scipy.ndimage import find_objects, label

    foreground = np.asarray(probability, dtype=np.float32) >= threshold
    components, component_count = label(foreground)
    detections: list[tuple[int, RawDetection]] = []
    for component_index, slices in enumerate(
        find_objects(components, max_label=component_count),
        start=1,
    ):
        if slices is None:
            continue
        component_mask = components == component_index
        component_pixels = int(component_mask.sum())
        if component_pixels < minimum_component_pixels:
            continue
        y_slice, x_slice = slices
        detections.append(
            (
                component_pixels,
                RawDetection(
                    (
                        float(x_slice.start),
                        float(y_slice.start),
                        float(x_slice.stop),
                        float(y_slice.stop),
                    ),
                    float(np.asarray(probability)[component_mask].mean()),
                    output_label,
                    mask=component_mask,
                ),
            )
        )
    detections.sort(key=lambda item: (item[1].score, item[0]), reverse=True)
    return [item[1] for item in detections[:max_detections]]


def _hf_torchvision_deeplab_runner(
    config: dict[str, Any], device_name: str, model_cache: Path
) -> tuple[Callable[[Image.Image], list[RawDetection]], Callable[[], None]]:
    import torch
    from huggingface_hub import hf_hub_download
    from torchvision import transforms
    from torchvision.models.segmentation import deeplabv3_resnet101

    weights_path = hf_hub_download(
        repo_id=str(config["model_name"]),
        filename=str(config["weights_file"]),
        revision=config.get("model_revision"),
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
    model.eval().to(device_name)
    input_size = int(config.get("input_size_px", 400))
    preprocess = transforms.Compose(
        [
            transforms.Resize((input_size, input_size), antialias=True),
            transforms.ToTensor(),
            transforms.Normalize(
                mean=(0.485, 0.456, 0.406),
                std=(0.229, 0.224, 0.225),
            ),
        ]
    )

    def infer(image: Image.Image) -> list[RawDetection]:
        batch = preprocess(image.convert("RGB")).unsqueeze(0).to(device_name)
        with torch.inference_mode():
            probability = torch.sigmoid(model(batch)["out"][0, 0])
        probability_image = Image.fromarray(
            probability.detach().cpu().numpy().astype(np.float32),
            mode="F",
        ).resize(image.size, Image.Resampling.BILINEAR)
        return _semantic_mask_detections(
            np.asarray(probability_image, dtype=np.float32),
            threshold=float(config.get("mask_threshold", 0.5)),
            minimum_component_pixels=int(
                config.get("minimum_component_pixels", 8)
            ),
            max_detections=int(config.get("max_detections", 100)),
            output_label=str(config.get("output_label", "object")),
        )

    def close() -> None:
        nonlocal model
        del model
        _release_torch()

    return infer, close


def _runner_for(
    model_name: str,
    config: dict[str, Any],
    device_name: str,
    model_cache: Path,
) -> tuple[Callable[[Image.Image], list[RawDetection]], Callable[[], None]]:
    adapter = model_definition(model_name).adapter
    if adapter not in DETECTOR_ADAPTERS:
        raise ValueError(f"Unsupported inference adapter for {model_name}: {adapter}")
    runner = globals()[DETECTOR_ADAPTERS[adapter]]
    return runner(config, device_name, model_cache)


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


def _is_cuda_failure(error: BaseException) -> bool:
    message = str(error).lower()
    return any(
        marker in message
        for marker in (
            "cuda",
            "out of memory",
            "cublas",
            "same dtype",
            "float and half",
            "expected scalar type",
            "not implemented for 'half'",
        )
    )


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
