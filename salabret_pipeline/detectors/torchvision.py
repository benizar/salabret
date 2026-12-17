"""Semantic-segmentation adapter and connected component extraction."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from PIL import Image
import numpy as np

from .device import _release_torch
from .pixels import RawDetection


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
