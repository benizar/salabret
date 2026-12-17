"""Describe native crop sizes and the actual model preprocessing dimensions."""

from __future__ import annotations

import math
from typing import Any, Mapping
from salabret_pipeline.model_catalog import (
    effective_model_settings,
    model_definition,
    normalize_crop_profiles,
)

from .results import _manifest_mapping


def _resampling_metadata(
    native_min_px: int,
    native_max_px: int,
    target_px: int,
) -> dict[str, Any]:
    """Describe resize direction and factors for one square crop range."""
    if native_min_px == native_max_px == target_px:
        return {"direction": "none", "factor": 1.0}
    if target_px >= native_max_px:
        return {
            "direction": "upscale",
            "factor_min": round(target_px / native_max_px, 4),
            "factor_max": round(target_px / native_min_px, 4),
        }
    if target_px <= native_min_px:
        return {
            "direction": "downscale",
            "factor_min": round(native_min_px / target_px, 4),
            "factor_max": round(native_max_px / target_px, 4),
        }
    return {
        "direction": "mixed",
        "upscale_factor_max": round(target_px / native_min_px, 4),
        "downscale_factor_max": round(native_max_px / target_px, 4),
    }


def _model_input_metadata(
    pipeline: Mapping[str, Any],
    model_names: tuple[str, ...] | list[str],
) -> list[dict[str, Any]]:
    """Resolve physical crops, native pixels, model input, and resampling."""
    resolution_m = float(
        _manifest_mapping(pipeline.get("imagery")).get("resolution_m")
    )
    if not math.isfinite(resolution_m) or resolution_m <= 0:
        raise ValueError("La resolució d'ortofoto no és vàlida")
    profiles = normalize_crop_profiles(pipeline, list(model_names))
    metadata: list[dict[str, Any]] = []
    for model_name, profile in profiles.items():
        definition = model_definition(model_name)
        parameters = effective_model_settings(pipeline, model_name)["parameters"]
        strategy = str(profile["strategy"])
        if strategy == "regular_grid":
            native_min_px = native_max_px = max(
                1,
                round(float(profile["size_m"]) / resolution_m),
            )
            native_crop: dict[str, Any] = {
                "mode": "fixed",
                "size_px": native_min_px,
                "size_m": float(profile["size_m"]),
                "overlap_m": float(profile["overlap_m"]),
                "rounding": "nearest",
            }
        else:
            native_min_px = max(
                1,
                math.ceil(float(profile["minimum_size_m"]) / resolution_m),
            )
            native_max_px = max(
                native_min_px,
                math.ceil(float(profile["maximum_size_m"]) / resolution_m),
            )
            native_crop = {
                "mode": "proposal_range",
                "minimum_size_px": native_min_px,
                "maximum_size_px": native_max_px,
                "minimum_size_m": float(profile["minimum_size_m"]),
                "maximum_size_m": float(profile["maximum_size_m"]),
                "padding_m": float(profile["padding_m"]),
                "rounding": "ceiling",
                "may_exceed_maximum_to_contain_proposal": True,
            }
        preprocessing = definition.input_preprocessing
        mode = str(preprocessing["mode"])
        if mode == "fixed_square_resize":
            target_px = int(preprocessing["size_px"])
            model_input = {
                "mode": mode,
                "width_px": target_px,
                "height_px": target_px,
            }
        elif mode == "square_resize":
            target_px = int(parameters[str(preprocessing["size_parameter"])])
            model_input = {
                "mode": mode,
                "width_px": target_px,
                "height_px": target_px,
            }
        else:
            shortest_px = int(
                parameters[str(preprocessing["shortest_edge_parameter"])]
            )
            longest_px = int(
                parameters[str(preprocessing["longest_edge_parameter"])]
            )
            target_px = shortest_px
            model_input = {
                "mode": mode,
                "shortest_edge_px": shortest_px,
                "longest_edge_limit_px": longest_px,
                "effective_square_width_px": shortest_px,
                "effective_square_height_px": shortest_px,
            }
        resampling = _resampling_metadata(
            native_min_px,
            native_max_px,
            target_px,
        )
        if strategy == "proposal_centered":
            resampling.update(
                {
                    "scope": "configured_profile_range",
                    "large_proposal_factor": "native_size_px / model_input_px",
                    "large_proposal_may_require_downscale": True,
                }
            )
        metadata.append(
            {
                "model": model_name,
                "label": definition.label,
                "imagery_resolution_m": resolution_m,
                "crop_strategy": strategy,
                "native_crop": native_crop,
                "model_input": model_input,
                "resampling": resampling,
            }
        )
    return metadata
