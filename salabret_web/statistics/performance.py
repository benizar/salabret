"""Historical run duration and model performance metadata."""

from __future__ import annotations

from typing import Any

from .values import _finite_number, _json_safe, _nonnegative_integer, _optional_text


_PROJECTION_SEED_COUNTS = (100, 1_000, 10_000, 25_000)


def _duration_projection(metadata: dict[str, Any]) -> dict[str, Any]:
    """Build an auditable linear projection from one completed run."""
    run = metadata.get("run", {})
    source = metadata.get("source", {})
    parcels = metadata.get("parcels", {})
    if not isinstance(run, dict):
        run = {}
    if not isinstance(source, dict):
        source = {}
    if not isinstance(parcels, dict):
        parcels = {}

    duration_s = _finite_number(run.get("duration_s"))
    seed_count = _nonnegative_integer(source.get("selected_seed_count"))
    analysis_unit_count = _nonnegative_integer(
        source.get("analysis_unit_count")
    )
    prepare_only = run.get("prepare_only")
    if not isinstance(prepare_only, bool):
        prepare_only = None
    request_interval_s = _finite_number(parcels.get("request_interval_s"))
    if request_interval_s is not None and request_interval_s < 0:
        request_interval_s = None
    raw_cache = parcels.get("cache", {})
    parcel_cache = {
        key: count
        for key in (
            "network_requests",
            "exact_cache_hits",
            "spatial_reuse_hits",
            "validated_responses",
        )
        if (count := _nonnegative_integer(
            raw_cache.get(key) if isinstance(raw_cache, dict) else None
        ))
        is not None
    }
    basis = {
        "duration_s": duration_s,
        "selected_seed_count": seed_count,
        "analysis_unit_count": analysis_unit_count,
        "prepare_only": prepare_only,
        "parcel_source": _optional_text(parcels.get("source")),
        "parcel_request_interval_s": request_interval_s,
        "parcel_cache": parcel_cache,
    }
    reason = None
    if _optional_text(run.get("completed_at")) is None:
        reason = "run_not_completed"
    elif duration_s is None or duration_s <= 0:
        reason = "duration_unavailable"
    elif seed_count is None or seed_count <= 0:
        reason = "seed_count_unavailable"

    seconds_per_seed = None
    presets: list[dict[str, int]] = []
    if reason is None and duration_s is not None and seed_count is not None:
        seconds_per_seed = duration_s / seed_count
        presets = [
            {
                "seed_count": target,
                "estimated_duration_s": round(target * seconds_per_seed),
            }
            for target in _PROJECTION_SEED_COUNTS
        ]
    return {
        "available": reason is None,
        "unavailable_reason": reason,
        "method": "linear_wall_time_per_selected_seed",
        "formula": "T(n) = n * D / N",
        "basis": basis,
        "seconds_per_seed": seconds_per_seed,
        "presets": presets,
    }


def _performance(metadata: dict[str, Any]) -> dict[str, Any]:
    raw_models = metadata.get("models", {})
    models: dict[str, Any] = {}
    if isinstance(raw_models, dict):
        ordered_models = sorted(
            raw_models.items(), key=lambda item: str(item[0])
        )
        for name, raw_model in ordered_models:
            if not isinstance(raw_model, dict):
                continue
            models[str(name)] = {
                str(key): _json_safe(value)
                for key, value in raw_model.items()
                if key
                in {
                    "status",
                    "device",
                    "time_s",
                    "model_name",
                    "model_revision",
                    "parameters",
                }
                or str(key).endswith("_count")
            }
    segmenter = metadata.get("segmenter", {})
    return {
        "models": models,
        "segmenter": _json_safe(segmenter) if isinstance(segmenter, dict) else {},
    }
