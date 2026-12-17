"""YOLO adapters for text-conditioned boxes, specialized boxes and native masks."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable
import gc
import os

from PIL import Image

from ..model_cache import cache_downloaded_weights, verify_weights

from .device import _release_torch
from .pixels import RawDetection, _clip_box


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
    if expected_sha256 := config.get("weights_sha256"):
        verify_weights(weights_path, expected_sha256)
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
    if expected_sha256 := config.get('weights_sha256'):
        verify_weights(Path(weights_path), expected_sha256)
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
