"""Hugging Face transformer adapters for text-conditioned box evidence."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from PIL import Image

from .device import _release_torch
from .pixels import RawDetection, _clip_box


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
