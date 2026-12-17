"""Load LangSAM lazily and apply prompts sequentially to each patch."""

from __future__ import annotations

import logging

import numpy as np
from affine import Affine
from PIL import Image

from .raster_tiles import create_patches, nms_polygons, pixel_masks_to_polygons
from .settings import NMS_IOU_THRESHOLD, PV_PROMPTS, SUBTILE_OVERLAP_PX, SUBTILE_SIZE_PX

log = logging.getLogger(__name__)


_MODEL_CACHE = {}


def get_model() -> "LangSAM":  # noqa: F821
    """Load LangSAM once and reuse across tiles."""
    if "model" not in _MODEL_CACHE:
        log.info("Loading LangSAM model...")
        from lang_sam import LangSAM
        _MODEL_CACHE["model"] = LangSAM()
        log.info("LangSAM model loaded.")
    return _MODEL_CACHE["model"]


def clear_gpu_cache():
    """Release GPU memory between tiles."""
    try:
        import torch
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
            torch.cuda.synchronize()
    except ImportError:
        pass


def run_langsam_on_image(
    pil_image: Image.Image,
    transform: Affine,
    box_threshold: float,
    text_threshold: float,
) -> list[dict]:
    """
    Run LangSAM on a single image (may be a sub-tile).

    Returns list of dicts:
        {"polygon": Shapely Polygon, "score": float, "prompt": str}
    """
    model = get_model()
    all_results: list = []

    for prompt in PV_PROMPTS:
        results = model.predict(
            [pil_image], [prompt],
            box_threshold=box_threshold,
            text_threshold=text_threshold,
        )
        for result in results:
            masks = result.get("masks")
            scores = result.get("scores")
            if masks is None or len(masks) == 0:
                continue
            masks_np = np.asarray(masks, dtype=bool)
            polys = pixel_masks_to_polygons(masks_np, transform)
            for k, poly in enumerate(polys):
                score = scores[k] if scores is not None and k < len(scores) else 1.0
                all_results.append({
                    "polygon": poly,
                    "score": float(score),
                    "prompt": prompt,
                })

    return all_results


def run_langsam(
    pil_image: Image.Image,
    transform: Affine,
    box_threshold: float = 0.40,
    text_threshold: float = 0.30,
    use_tiling: bool = True,
    subtile_size: int = SUBTILE_SIZE_PX,
    subtile_overlap: int = SUBTILE_OVERLAP_PX,
) -> list[dict]:
    """
    Run LangSAM with sub-tiling and NMS.

    If use_tiling is True and the image is larger than subtile_size,
    splits into overlapping patches, runs inference on each, and merges
    with NMS. Otherwise runs on the full image.

    Returns list of dicts:
        {"polygon": Shapely Polygon, "score": float, "prompt": str}
    """
    img_w, img_h = pil_image.size

    if not use_tiling or (img_w <= subtile_size and img_h <= subtile_size):
        return run_langsam_on_image(pil_image, transform, box_threshold, text_threshold)

    # Split into sub-tiles
    patches = create_patches(pil_image, subtile_size, subtile_overlap)
    log.info(f"Image {img_w}x{img_h} split into {len(patches)} sub-tiles ({subtile_size}px, {subtile_overlap}px overlap)")

    all_patch_results = []
    for patch_info in patches:
        patch_img = patch_info["patch"]
        px, py = patch_info["offset_x"], patch_info["offset_y"]

        # Compute transform for this patch's pixel space
        # Each patch is in its own pixel coords; we track offset for merging
        patch_transform = transform * Affine.translation(px, py)

        results = run_langsam_on_image(patch_img, patch_transform, box_threshold, text_threshold)
        for r in results:
            r["offset_x"] = 0  # already in geo coords via patch_transform
            r["offset_y"] = 0

        all_patch_results.extend(results)

    if not all_patch_results:
        return []

    # NMS dedup across patches
    polys = [r["polygon"] for r in all_patch_results]
    scores = [r["score"] for r in all_patch_results]
    kept_polys, kept_scores = nms_polygons(polys, scores, NMS_IOU_THRESHOLD)

    merged = []
    for p, s in zip(kept_polys, kept_scores):
        # Find the original prompt for this score
        prompt = "unknown"
        for r in all_patch_results:
            if abs(r["score"] - s) < 1e-6 and r["polygon"].equals(p):
                prompt = r["prompt"]
                break
        merged.append({"polygon": p, "score": s, "prompt": prompt})

    log.info(f"NMS: {len(all_patch_results)} raw -> {len(merged)} deduplicated")
    return merged
