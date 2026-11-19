"""Configuration normalization and imagery source construction."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import rasterio

from .base import ImagerySource
from .coord1k_wms import COORD1K_CRS, Coord1kWmsImagerySource
from .local import LocalImagerySource
from .mgrs_grid import Mgrs1kGrid
from .mgrs_wms import Mgrs1kWmsImagerySource
from .wms import WmsImagerySource


def normalize_imagery_config(config: dict[str, Any]) -> dict[str, Any]:
    """Validate imagery settings and one explicitly selected source."""
    normalized = dict(config)
    for key in ("crs", "resolution_m", "context_size_m"):
        if key not in config:
            raise ValueError(f"Imagery configuration is missing {key}")
    raw_minimum_coverage = config.get("minimum_coverage", 0.0)
    if isinstance(raw_minimum_coverage, bool):
        raise ValueError("Imagery minimum_coverage must be between 0 and 1")
    try:
        minimum_coverage = float(raw_minimum_coverage)
    except (TypeError, ValueError) as error:
        raise ValueError(
            "Imagery minimum_coverage must be between 0 and 1"
        ) from error
    if not math.isfinite(minimum_coverage) or not 0 <= minimum_coverage <= 1:
        raise ValueError("Imagery minimum_coverage must be between 0 and 1")
    normalized["minimum_coverage"] = minimum_coverage
    configured_sources = config.get("sources")
    if not isinstance(configured_sources, list) or not configured_sources:
        raise ValueError("Imagery sources must be a non-empty list")

    sources: list[dict[str, Any]] = []
    names: set[str] = set()
    for index, raw_source in enumerate(configured_sources, start=1):
        if not isinstance(raw_source, dict):
            raise ValueError("Each imagery source must be a mapping")
        source = dict(raw_source)
        source_type = str(source.get("type", "")).lower()
        if source_type not in {
            "mgrs_1k_wms",
            "coord_1k_wms",
            "geotiff_collection",
            "wms",
        }:
            raise ValueError(f"Unsupported imagery source type: {source_type}")
        name = str(source.get("name", f"{source_type}-{index}")).strip()
        if not name or name in names:
            raise ValueError(f"Imagery source name must be unique: {name!r}")
        names.add(name)
        source["name"] = name
        source["type"] = source_type
        if source_type in {"mgrs_1k_wms", "coord_1k_wms", "wms"}:
            if "service_url" not in source and "url" in source:
                source["service_url"] = source["url"]
            for key in ("service_url", "layer"):
                if not isinstance(source.get(key), str) or not source[key].strip():
                    raise ValueError(f"WMS imagery source requires {key}")
            source.setdefault("crs", config["crs"])
            source.setdefault("version", "1.3.0")
            source.setdefault("timeout_s", config.get("timeout_s", 120))
            source.setdefault("connect_timeout_s", 10)
            source.setdefault("read_timeout_s", source["timeout_s"])
            source.setdefault("request_interval_s", 1.0)
            source.setdefault("retry_total", 3)
            source.setdefault("retry_backoff_factor_s", 1.0)
            source.setdefault("retry_jitter_s", 0.5)
            source.setdefault("max_width_px", 4096)
            source.setdefault("max_height_px", 4096)
            source.setdefault("offline", False)
            source.setdefault("user_agent", "salabret/0.1")
            source.setdefault(
                "cache_revision",
                str(config.get("year", ""))
                if source_type in {"mgrs_1k_wms", "coord_1k_wms"}
                else "",
            )
            source.setdefault("styles", "")
            source.setdefault("image_format", "image/tiff")
            source.setdefault("transparent", True)
            for key in ("connect_timeout_s", "read_timeout_s"):
                value = float(source[key])
                if not math.isfinite(value) or value <= 0:
                    raise ValueError(f"WMS imagery source {key} must be positive")
                source[key] = value
            for key in (
                "request_interval_s",
                "retry_backoff_factor_s",
                "retry_jitter_s",
            ):
                value = float(source[key])
                if not math.isfinite(value) or value < 0:
                    raise ValueError(
                        f"WMS imagery source {key} cannot be negative"
                    )
                source[key] = value
            for key in ("retry_total", "max_width_px", "max_height_px"):
                raw_value = source[key]
                if isinstance(raw_value, bool):
                    raise ValueError(f"WMS imagery source {key} must be an integer")
                value = int(raw_value)
                minimum = 0 if key == "retry_total" else 1
                if value < minimum:
                    raise ValueError(
                        f"WMS imagery source {key} must be at least {minimum}"
                    )
                source[key] = value
            if not isinstance(source["offline"], bool):
                raise ValueError("WMS imagery source offline must be boolean")
            for key in (
                "user_agent",
                "cache_revision",
                "styles",
                "image_format",
            ):
                if not isinstance(source[key], str):
                    raise ValueError(f"WMS imagery source {key} must be a string")
                source[key] = source[key].strip()
            if not source["user_agent"]:
                raise ValueError("WMS imagery source user_agent cannot be blank")
            if not source["image_format"]:
                raise ValueError("WMS imagery source image_format cannot be blank")
            if not isinstance(source["transparent"], bool):
                raise ValueError("WMS imagery source transparent must be boolean")
            if source_type in {"mgrs_1k_wms", "coord_1k_wms"}:
                if source_type == "mgrs_1k_wms":
                    Mgrs1kGrid(source["crs"])
                elif rasterio.crs.CRS.from_user_input(source["crs"]) != COORD1K_CRS:
                    raise ValueError(
                        "COORD_1K WMS imagery requires source CRS EPSG:25831"
                    )
                cache_root = source.get("cache_root")
                if not isinstance(cache_root, str) or not cache_root.strip():
                    raise ValueError(
                        "Cached WMS imagery source requires cache_root"
                    )
                source["cache_root"] = cache_root.strip()
                tile_resolution_m = float(
                    source.get("tile_resolution_m", config["resolution_m"])
                )
                if not math.isfinite(tile_resolution_m) or tile_resolution_m <= 0:
                    raise ValueError(
                        "Cached WMS tile_resolution_m must be positive"
                    )
                source["tile_resolution_m"] = tile_resolution_m
        else:
            folders = source.get("folders", source.get("paths"))
            if folders is None and "path" in source:
                folders = [source["path"]]
            if not isinstance(folders, list) or not folders:
                raise ValueError(
                    "Local imagery source requires a non-empty folders list"
                )
            if "catalog_path" not in source:
                raise ValueError("Local imagery source requires catalog_path")
            source["folders"] = folders
            source.setdefault("resampling", "bilinear")
        sources.append(source)
    normalized["sources"] = sources
    selected_name = config.get("source")
    if not isinstance(selected_name, str) or not selected_name.strip():
        raise ValueError("Imagery source must select one configured source name")
    selected_name = selected_name.strip()
    if selected_name not in names:
        raise ValueError(
            f"Selected imagery source is not configured: {selected_name}"
        )
    normalized["source"] = selected_name
    return normalized


def build_imagery_source(
    config: dict[str, Any],
    *,
    base_dir: Path,
) -> ImagerySource:
    """Build only the explicitly selected imagery source."""
    selected = next(
        source
        for source in config["sources"]
        if source["name"] == config["source"]
    )
    if selected["type"] in {"mgrs_1k_wms", "coord_1k_wms"}:
        source_class = (
            Mgrs1kWmsImagerySource if selected["type"] == "mgrs_1k_wms"
            else Coord1kWmsImagerySource
        )
        return source_class(
            selected["name"],
            selected["service_url"],
            selected["layer"],
            _resolve_path(selected["cache_root"], base_dir),
            **({"crs": str(selected["crs"])}
               if selected["type"] == "mgrs_1k_wms" else {}),
            tile_resolution_m=float(selected["tile_resolution_m"]),
            version=str(selected["version"]),
            styles=str(selected["styles"]),
            image_format=str(selected["image_format"]),
            transparent=bool(selected["transparent"]),
            timeout_s=float(selected["timeout_s"]),
            connect_timeout_s=float(selected["connect_timeout_s"]),
            read_timeout_s=float(selected["read_timeout_s"]),
            request_interval_s=float(selected["request_interval_s"]),
            retry_total=int(selected["retry_total"]),
            retry_backoff_factor_s=float(selected["retry_backoff_factor_s"]),
            retry_jitter_s=float(selected["retry_jitter_s"]),
            max_width_px=int(selected["max_width_px"]),
            max_height_px=int(selected["max_height_px"]),
            offline=bool(selected["offline"]),
            user_agent=str(selected["user_agent"]),
            cache_revision=str(selected["cache_revision"]),
        )
    if selected["type"] == "wms":
        return WmsImagerySource(
            selected["name"],
            selected["service_url"],
            selected["layer"],
            selected["crs"],
            version=str(selected["version"]),
            timeout_s=float(selected["timeout_s"]),
            connect_timeout_s=float(selected["connect_timeout_s"]),
            read_timeout_s=float(selected["read_timeout_s"]),
            request_interval_s=float(selected["request_interval_s"]),
            retry_total=int(selected["retry_total"]),
            retry_backoff_factor_s=float(selected["retry_backoff_factor_s"]),
            retry_jitter_s=float(selected["retry_jitter_s"]),
            max_width_px=int(selected["max_width_px"]),
            max_height_px=int(selected["max_height_px"]),
            offline=bool(selected["offline"]),
            user_agent=str(selected["user_agent"]),
            cache_revision=str(selected["cache_revision"]),
            styles=str(selected["styles"]),
            image_format=str(selected["image_format"]),
            transparent=bool(selected["transparent"]),
        )
    folders = [
        _resolve_path(folder, base_dir) for folder in selected["folders"]
    ]
    return LocalImagerySource(
        selected["name"],
        folders,
        _resolve_path(selected["catalog_path"], base_dir),
        resampling=str(selected["resampling"]),
    )


def _resolve_path(value: str | Path, base_dir: Path) -> Path:
    path = Path(value)
    return path if path.is_absolute() else base_dir / path
