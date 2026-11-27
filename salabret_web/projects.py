"""Safe project creation and preflight checks for the web control plane."""

from __future__ import annotations

from copy import deepcopy
import math
import os
import shutil
from pathlib import Path
from statistics import median
from typing import Any, Mapping
from urllib.parse import urlparse
from uuid import uuid4

import fiona
import yaml
from salabret_pipeline.imagery.catalog import RasterCatalog
from salabret_pipeline.imagery.dependencies import raster_dependencies

from salabret_pipeline.model_catalog import (
    effective_model_settings,
    list_model_definitions,
    model_definition,
    normalize_crop_profiles,
    normalize_model_settings,
    normalize_model_roles,
    normalize_vocabulary,
    project_model_names,
)
from salabret_pipeline.preparation import load_seed_candidates, select_seeds
from salabret_pipeline.project import (
    ProjectContext,
    ProjectLayout,
    RunSpec,
    initialize_project,
    list_projects,
    normalize_operators,
    run_operators,
)
from salabret_pipeline.filters import (
    format_attribute_filter,
    normalize_attribute_filters,
)
from salabret_pipeline.project_test import (
    MANAGED_RUN_OUTPUTS,
    is_completed_project_manifest,
)




def _text(payload: Mapping[str, Any], name: str, *, required: bool = True) -> str:
    value = str(payload.get(name, "")).strip()
    if required and not value:
        raise ValueError(f"Project field '{name}' is required")
    return value


def _url(value: str, name: str) -> str:
    parsed = urlparse(value)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError(f"Project field '{name}' must be an HTTP(S) URL")
    return value


def _integer(
    payload: Mapping[str, Any],
    name: str,
    *,
    minimum: int | None = None,
    maximum: int | None = None,
) -> int:
    try:
        value = int(payload[name])
    except (KeyError, TypeError, ValueError) as error:
        raise ValueError(f"Project field '{name}' must be an integer") from error
    if minimum is not None and value < minimum:
        raise ValueError(f"Project field '{name}' must be at least {minimum}")
    if maximum is not None and value > maximum:
        raise ValueError(f"Project field '{name}' must be at most {maximum}")
    return value


def _number(
    payload: Mapping[str, Any],
    name: str,
    *,
    default: float,
    minimum: float | None = None,
    maximum: float | None = None,
) -> float:
    raw_value = payload.get(name, default)
    try:
        value = float(raw_value)
    except (TypeError, ValueError) as error:
        raise ValueError(f"Project field '{name}' must be a number") from error
    if minimum is not None and value < minimum:
        raise ValueError(f"Project field '{name}' must be at least {minimum}")
    if maximum is not None and value > maximum:
        raise ValueError(f"Project field '{name}' must be at most {maximum}")
    return value


def _year_or_edition(payload: Mapping[str, Any], name: str) -> int | str:
    raw_value = payload.get(name)
    if isinstance(raw_value, bool) or raw_value is None:
        raise ValueError(f"Project field '{name}' requires a date or edition")
    value = str(raw_value).strip()
    if not value:
        raise ValueError(f"Project field '{name}' requires a date or edition")
    if value.isdigit():
        year = int(value)
        if not 1900 <= year <= 2100:
            raise ValueError(
                f"Project field '{name}' year must be between 1900 and 2100"
            )
        return year
    if len(value) > 100:
        raise ValueError(f"Project field '{name}' edition is too long")
    return value


def _lines(
    payload: Mapping[str, Any],
    name: str,
    defaults: list[str],
) -> list[str]:
    raw_values = payload.get(name)
    if raw_values in (None, "", []):
        return list(defaults)
    if isinstance(raw_values, str):
        raw_values = raw_values.splitlines()
    if not isinstance(raw_values, list):
        raise ValueError(f"Project field '{name}' must be a list or text lines")
    values = [str(value).strip() for value in raw_values if str(value).strip()]
    return values


def _configure_imagery(
    config: dict[str, Any],
    payload: Mapping[str, Any],
) -> None:
    pipeline = config["pipeline"]
    existing_imagery = pipeline.get("imagery", {})
    existing_imagery = (
        dict(existing_imagery) if isinstance(existing_imagery, Mapping) else {}
    )
    existing_source = next(
        (
            value
            for value in existing_imagery.get("sources", [])
            if isinstance(value, Mapping)
            and value.get("name") == existing_imagery.get("source")
        ),
        {},
    )
    imagery_type = _text(payload, "imagery_type")
    name = _text(payload, "imagery_name", required=False) or "project-imagery"
    crs = _text(payload, "imagery_crs")
    imagery: dict[str, Any] = {
        **{
            key: value
            for key, value in existing_imagery.items()
            if key != "sources"
        },
        "provider": _text(payload, "imagery_provider"),
        "product": _text(payload, "imagery_product"),
        "year": _year_or_edition(payload, "imagery_year"),
        "attribution": _text(payload, "imagery_attribution"),
        "license": _text(payload, "imagery_license"),
        "source": name,
        "crs": crs,
        "resolution_m": _number(
            payload,
            "resolution_m",
            default=0,
            minimum=0.000001,
        ),
        "context_size_m": _number(
            payload,
            "context_size_m",
            default=128,
            minimum=0.000001,
        ),
        "minimum_coverage": _number(
            payload,
            "minimum_coverage",
            default=0.99,
            minimum=0,
            maximum=1,
        ),
    }
    if imagery_type in {"mgrs_1k_wms", "coord_1k_wms", "wms"}:
        service_url = _url(_text(payload, "wms_url"), "wms_url")
        layer = _text(payload, "wms_layer")
        version = _text(payload, "wms_version", required=False) or "1.3.0"
        wms_source = (
            dict(existing_source)
            if existing_source.get("type") == imagery_type
            else {}
        )
        wms_source.update(
            {
                "type": imagery_type,
                "name": name,
                "service_url": service_url,
                "layer": layer,
                "crs": crs,
                "version": version,
                "timeout_s": wms_source.get("timeout_s", 120),
                "connect_timeout_s": wms_source.get("connect_timeout_s", 10),
                "read_timeout_s": wms_source.get("read_timeout_s", 120),
                "request_interval_s": wms_source.get("request_interval_s", 1.0),
                "retry_total": wms_source.get("retry_total", 3),
                "retry_backoff_factor_s": wms_source.get(
                    "retry_backoff_factor_s", 1.0
                ),
                "retry_jitter_s": wms_source.get("retry_jitter_s", 0.5),
                "max_width_px": wms_source.get("max_width_px", 4096),
                "max_height_px": wms_source.get("max_height_px", 4096),
                "offline": wms_source.get("offline", False),
                "user_agent": wms_source.get("user_agent", "salabret/0.1"),
                **(
                    {
                        "cache_root": "repository://sandbox/imagery-cache",
                        "tile_resolution_m": imagery["resolution_m"],
                        "cache_revision": str(imagery["year"]),
                    }
                    if imagery_type in {"mgrs_1k_wms", "coord_1k_wms"}
                    else {}
                ),
            }
        )
        imagery["sources"] = [wms_source]
        config["review"]["wms"] = {
            "url": service_url,
            "layers": layer,
            "version": version,
            "attribution": imagery["attribution"],
        }
    elif imagery_type == "geotiff_collection":
        raw_folders = payload.get("imagery_folders", [])
        if isinstance(raw_folders, str):
            raw_folders = raw_folders.splitlines()
        if not isinstance(raw_folders, list):
            raise ValueError("imagery_folders must be a list or text lines")
        folders = [str(value).strip() for value in raw_folders if str(value).strip()]
        if not folders:
            raise ValueError("Local imagery requires at least one raster file or folder")
        local_source = (
            dict(existing_source)
            if existing_source.get("type") == "geotiff_collection"
            else {}
        )
        local_source.update(
            {
                "type": "geotiff_collection",
                "name": name,
                "folders": folders,
                "catalog_path": local_source.get(
                    "catalog_path", "sandbox/cache/imagery-index.sqlite"
                ),
            }
        )
        imagery["sources"] = [local_source]
        config["review"]["wms"] = {}
    else:
        raise ValueError(
            "imagery_type must be mgrs_1k_wms, coord_1k_wms, wms, "
            "or geotiff_collection"
        )
    pipeline["imagery"] = imagery


def _configure_parcels(
    config: dict[str, Any],
    payload: Mapping[str, Any],
) -> None:
    source = _text(payload, "parcel_source", required=False) or "wfs"
    existing = config["pipeline"].get("parcels", {})
    existing = dict(existing) if isinstance(existing, Mapping) else {}
    existing_source = (
        "disabled"
        if not existing.get("enabled", False)
        else "local" if existing.get("path") else "wfs"
    )
    common: dict[str, Any] = {
        **(existing if existing_source == source else {}),
        "enabled": source != "disabled",
        "query_buffer_m": _number(
            payload, "parcel_query_buffer_m", default=10, minimum=0
        ),
        "context_margin_m": _number(
            payload, "context_margin_m", default=16, minimum=0
        ),
        "max_context_width_px": _integer(
            payload, "max_context_width_px", minimum=1
        ) if payload.get("max_context_width_px") not in (None, "") else 4096,
        "max_context_height_px": _integer(
            payload, "max_context_height_px", minimum=1
        ) if payload.get("max_context_height_px") not in (None, "") else 4096,
        "name": _text(payload, "context_name", required=False)
        or str(existing.get("name", "Entorn d'agrupació")),
        "attribution": _text(
            payload,
            "parcel_attribution",
            required=False,
        ) or str(existing.get("attribution", "")),
        "license": _text(payload, "parcel_license", required=False)
        or str(existing.get("license", "")),
    }
    spatial_predicate = _text(
        payload, "parcel_spatial_predicate", required=False
    )
    if spatial_predicate:
        if spatial_predicate not in {
            "intersects",
            "within",
            "touches",
            "covered_by",
        }:
            raise ValueError("Unsupported parcel_spatial_predicate")
        common["spatial_predicate"] = spatial_predicate
    if source == "wfs":
        common.update(
            {
                "cache_dir": str(
                    existing.get("cache_dir", "sandbox/parcel-cache")
                ),
                "service_url": _url(
                    _text(payload, "parcel_url"),
                    "parcel_url",
                ),
                "type_name": _text(payload, "parcel_layer"),
                "timeout_s": 60,
                "request_interval_s": 1.0,
            }
        )
    elif source == "local":
        common.pop("cache_dir", None)
        common.update(
            {
                "path": _text(payload, "parcel_path"),
                "layer": _text(payload, "parcel_layer"),
                "id_attribute": _text(payload, "parcel_id_attribute"),
                "crs": _text(payload, "parcel_crs", required=False)
                or config["pipeline"]["imagery"]["crs"],
            }
        )
    elif source != "disabled":
        raise ValueError("parcel_source must be wfs, local, or disabled")
    config["pipeline"]["parcels"] = common


def _configure_buildings(
    config: dict[str, Any],
    payload: Mapping[str, Any],
) -> None:
    source = _text(payload, "building_source", required=False) or "disabled"
    existing = config["pipeline"].get("buildings", {})
    existing = dict(existing) if isinstance(existing, Mapping) else {}
    existing_source = (
        "ogc_api_features"
        if existing.get("enabled", False) and existing.get("collection_url")
        else "disabled"
    )
    buildings: dict[str, Any] = {
        **(existing if existing_source == source else {}),
        "enabled": source != "disabled",
        "filter": _text(payload, "building_filter", required=False),
        "search_radius_m": _number(
            payload, "building_search_radius_m", default=50, minimum=0
        ),
        "max_candidates": (
            _integer(payload, "building_max_candidates", minimum=1)
            if payload.get("building_max_candidates") not in (None, "")
            else 3
        ),
        "timeout_s": 60,
    }
    if source == "ogc_api_features":
        buildings["collection_url"] = _url(
            _text(payload, "building_url"),
            "building_url",
        )
    elif source != "disabled":
        raise ValueError("building_source must be ogc_api_features or disabled")
    config["pipeline"]["buildings"] = buildings


def _configure_spatial_context(
    config: dict[str, Any],
    payload: Mapping[str, Any],
) -> None:
    existing = config["pipeline"].get("spatial_context", {})
    existing = dict(existing) if isinstance(existing, Mapping) else {}
    raw_enabled = payload.get("context_enabled", existing.get("enabled", False))
    if not isinstance(raw_enabled, bool):
        raise ValueError("Project field 'context_enabled' must be boolean")
    enabled = raw_enabled
    existing_source = existing.get("source", {})
    existing_source = (
        dict(existing_source) if isinstance(existing_source, Mapping) else {}
    )
    requested_source_type = (
        _text(payload, "context_source_type", required=False)
        or str(existing_source.get("type", "local"))
    ).lower()
    source_type = (
        str(existing_source.get("type", "local"))
        if requested_source_type in {
            "disabled",
            "cadastre_parcels",
            "cadastral_wfs",
            "extent_wfs",
            "extent_local",
        }
        else requested_source_type
    )
    if source_type not in {"local", "wfs", "ogc_api_features"}:
        raise ValueError(
            "context_source_type must be local, wfs, or ogc_api_features"
        )
    name = _text(payload, "context_name", required=False) or str(
        existing.get("name", "Entorn")
    )
    requested_layer = _text(payload, "context_layer", required=False)
    layer = (
        ""
        if source_type == "ogc_api_features" and not requested_layer
        else requested_layer or str(existing_source.get("layer", "context"))
    )
    if enabled and not name:
        raise ValueError("Enabled spatial context requires a name")
    if enabled and source_type in {"local", "wfs"} and not layer:
        raise ValueError("Enabled local or WFS spatial context requires a layer")
    spatial_predicate = (
        _text(payload, "context_spatial_predicate", required=False)
        or str(existing.get("spatial_predicate", "intersects"))
    ).lower()
    if spatial_predicate not in {"intersects", "within", "touches", "covered_by"}:
        raise ValueError(
            "context_spatial_predicate must be intersects, within, touches, "
            "or covered_by"
        )
    context_config: dict[str, Any] = {
        **existing,
        "enabled": enabled,
        "name": name,
        "spatial_predicate": spatial_predicate,
        "buffer_m": _number(
            payload,
            "context_buffer_m",
            default=float(existing.get("buffer_m", 0)),
            minimum=0,
        ),
    }
    source: dict[str, Any] = {
        **(existing_source if existing_source.get("type") == source_type else {}),
        "type": source_type,
    }
    if layer:
        source["layer"] = layer
    else:
        source.pop("layer", None)
    id_attribute = _text(payload, "context_id_attribute", required=False)
    if id_attribute:
        source["id_attribute"] = id_attribute
    else:
        source.pop("id_attribute", None)
    attribution = _text(payload, "context_attribution", required=False)
    license_name = _text(payload, "context_license", required=False)
    if attribution:
        source["attribution"] = attribution
    else:
        source.pop("attribution", None)
    if license_name:
        source["license"] = license_name
    else:
        source.pop("license", None)
    if source_type == "local":
        source["path"] = _text(payload, "context_path", required=False) or str(
            existing_source.get("path", "data/context/context.gpkg")
        )
        if enabled and not source["path"]:
            raise ValueError("Enabled local spatial context requires a path")
        source.pop("service_url", None)
    else:
        service_url = _text(payload, "context_service_url", required=False)
        source["service_url"] = (
            _url(service_url, "context_service_url")
            if service_url
            else str(existing_source.get("service_url", ""))
        )
        if enabled and not source["service_url"]:
            raise ValueError("Enabled remote spatial context requires a service URL")
        if source_type == "wfs":
            source.setdefault("version", "2.0.0")
            source.pop("filter", None)
        else:
            source.pop("version", None)
            context_filter = _text(payload, "context_filter", required=False)
            if context_filter:
                source["filter"] = context_filter
            else:
                source.pop("filter", None)
            source.setdefault("limit", 1000)
        source.setdefault("timeout_s", 60)
        source.pop("path", None)
    context_config["source"] = source
    config["pipeline"]["spatial_context"] = context_config


def _configure_context_limits(
    config: dict[str, Any],
    payload: Mapping[str, Any],
) -> None:
    existing = config["pipeline"].get("context_limits", {})
    existing = dict(existing) if isinstance(existing, Mapping) else {}
    config["pipeline"]["context_limits"] = {
        "max_context_width_px": (
            _integer(payload, "max_context_width_px", minimum=1)
            if payload.get("max_context_width_px") not in (None, "")
            else int(existing.get("max_context_width_px", 4096))
        ),
        "max_context_height_px": (
            _integer(payload, "max_context_height_px", minimum=1)
            if payload.get("max_context_height_px") not in (None, "")
            else int(existing.get("max_context_height_px", 4096))
        ),
    }


def _configure_models(config: dict[str, Any], payload: Mapping[str, Any]) -> None:
    raw_proposal_models = payload.get("proposal_models")
    if raw_proposal_models is None:
        proposal_model = _text(payload, "proposal_model", required=False)
        proposal_models = [proposal_model] if proposal_model else [
            str(name) for name in payload.get("models", [])
            if "proposal" in model_definition(str(name)).roles
        ]
    elif isinstance(raw_proposal_models, list):
        proposal_models = list(
            dict.fromkeys(
                str(value).strip()
                for value in raw_proposal_models
                if str(value).strip()
            )
        )
    else:
        raise ValueError("proposal_models must be a list")
    if not proposal_models:
        raise ValueError("At least one proposal model is required")
    for proposal_model in proposal_models:
        if "proposal" not in model_definition(proposal_model).roles:
            raise ValueError(f"Model {proposal_model} cannot generate proposals")
    raw_models = payload.get("models", proposal_models)
    if not isinstance(raw_models, list):
        raise ValueError("models must be a list")
    models = [str(value).strip() for value in raw_models if str(value).strip()]
    unsupported = sorted(set(models) - project_model_names())
    if unsupported:
        raise ValueError(f"Unsupported project models: {', '.join(unsupported)}")
    proposal_set = set(proposal_models)
    evidence_models = [name for name in models if name not in proposal_set]
    for model_name in evidence_models:
        if "evidence" not in model_definition(model_name).roles:
            raise ValueError(f"Model {model_name} cannot be used as evidence")
    config["pipeline"]["models"] = [*proposal_models, *evidence_models]
    current_vocabulary = config["pipeline"].get("vocabulary", {})
    positive_labels = list(current_vocabulary.get("positive_labels", []))
    negative_labels = list(current_vocabulary.get("negative_labels", []))
    raw_vocabulary = payload.get("vocabulary")
    if isinstance(raw_vocabulary, Mapping):
        vocabulary = {
            "positive_labels": _lines(
                raw_vocabulary,
                "positive_labels",
                positive_labels,
            ),
            "negative_labels": _lines(
                raw_vocabulary,
                "negative_labels",
                negative_labels,
            ),
        }
    else:
        vocabulary = {
            "positive_labels": _lines(
                payload,
                "validator_positive_labels",
                positive_labels,
            ),
            "negative_labels": _lines(
                payload,
                "validator_negative_labels",
                negative_labels,
            ),
        }
    raw_settings = payload.get("model_settings", {})
    if not isinstance(raw_settings, Mapping):
        raise ValueError("model_settings must be an object")
    model_settings: dict[str, Any] = {}
    for model_name, raw_model_settings in raw_settings.items():
        if isinstance(raw_model_settings, Mapping):
            model_settings[str(model_name)] = {
                key: value
                for key, value in raw_model_settings.items()
                if key != "vocabulary"
            }
        else:
            model_settings[str(model_name)] = raw_model_settings
    config["pipeline"]["vocabulary"] = vocabulary
    config["pipeline"]["model_settings"] = model_settings
    config["pipeline"]["vocabulary"] = normalize_vocabulary(config["pipeline"])
    config["pipeline"]["model_settings"] = normalize_model_settings(
        config["pipeline"]
    )
    config["pipeline"]["proposal_validation"] = {"enabled": False}
    config["pipeline"]["agreement"].update(
        {
            "strategy": "proposal_support",
            "min_models": 2 if len(config["pipeline"]["models"]) > 1 else 1,
        }
    )
    config["pipeline"]["model_roles"] = {
        "proposal": proposal_models,
        "validator": [],
        "evidence": evidence_models,
    }


def _configure_execution(config: dict[str, Any], payload: Mapping[str, Any]) -> None:
    """Persist the single project's selection and execution controls."""
    mode = _text(payload, "selection_mode", required=False) or "all"
    if mode not in {"all", "count", "fids"}:
        raise ValueError("selection_mode must be all, count, or fids")
    raw_fids = payload.get("source_fids", [])
    if isinstance(raw_fids, str):
        raw_fids = [value.strip() for value in raw_fids.split(",") if value.strip()]
    if not isinstance(raw_fids, list):
        raise ValueError("source_fids must be a list or comma-separated text")
    source_fids = [int(value) for value in raw_fids] if mode == "fids" else []
    raw_filters = payload.get("source_filters", {})
    if not isinstance(raw_filters, Mapping):
        raise ValueError("source_filters must be an object")
    count = (
        _integer(payload, "count", minimum=1)
        if mode == "count"
        else None
    )
    strategy = _text(payload, "selection_strategy", required=False) or "source_order"
    if strategy not in {"source_order", "maximin", "random"}:
        raise ValueError(f"Unsupported selection strategy: {strategy}")
    stratify_by = _text(payload, "stratify_by", required=False) or None
    if stratify_by is not None and (mode != "count" or strategy != "random"):
        raise ValueError(
            "Stratified selection requires a finite count and random strategy"
        )
    config["selection"] = {
        "count": count,
        "strategy": strategy,
        "stratify_by": stratify_by,
        "random_seed": _integer(payload, "random_seed")
        if payload.get("random_seed") not in (None, "")
        else 0,
        "source_fids": source_fids,
        "filters": normalize_attribute_filters(raw_filters),
    }
    raw_operators = payload.get("operators")
    if raw_operators is None and "operators" not in payload:
        legacy_operator = payload.get("operator")
        raw_operators = [] if legacy_operator in (None, "") else [legacy_operator]
    if not isinstance(raw_operators, (list, tuple)):
        raise ValueError("Project field 'operators' must be a list")
    operators = normalize_operators(raw_operators)
    config["run"] = {
        "device": _text(payload, "device", required=False) or "auto",
        "operators": list(operators),
        "prepare_only": bool(payload.get("prepare_only", False)),
        "visual_limit": _integer(payload, "visual_limit", minimum=0)
        if payload.get("visual_limit") not in (None, "")
        else 50,
    }


def _apply_project_payload(
    config: dict[str, Any],
    payload: Mapping[str, Any],
) -> None:
    effective_payload = dict(payload)
    context_source_type = str(
        effective_payload.get("context_source_type", "")
    ).strip().lower()
    preserve_legacy = effective_payload.get("preserve_legacy_context", False)
    if not isinstance(preserve_legacy, bool):
        raise ValueError("Project field 'preserve_legacy_context' must be boolean")
    if context_source_type in {
        "cadastre_parcels",
        "cadastral_wfs",
        "extent_wfs",
        "extent_local",
    }:
        parcel_source = "local" if context_source_type == "extent_local" else "wfs"
        effective_payload.update(
            {
                "context_enabled": False,
                "parcel_source": parcel_source,
                "parcel_layer": _text(effective_payload, "context_layer"),
                "parcel_query_buffer_m": effective_payload.get(
                    "context_buffer_m",
                    10,
                ),
                "context_margin_m": effective_payload.get("context_margin_m", 16),
                "parcel_attribution": effective_payload.get(
                    "context_attribution", ""
                ),
                "parcel_license": effective_payload.get("context_license", ""),
                "parcel_spatial_predicate": effective_payload.get(
                    "context_spatial_predicate", "intersects"
                ),
            }
        )
        if parcel_source == "local":
            effective_payload.update(
                {
                    "parcel_path": _text(effective_payload, "context_path"),
                    "parcel_id_attribute": _text(
                        effective_payload,
                        "context_id_attribute",
                    ),
                }
            )
        else:
            effective_payload["parcel_url"] = _text(
                effective_payload,
                "context_service_url",
            )
    elif context_source_type in {
        "disabled",
        "local",
        "wfs",
        "ogc_api_features",
    } and not preserve_legacy:
        effective_payload.setdefault("parcel_source", "disabled")
        effective_payload.setdefault("building_source", "disabled")

    config["project"]["name"] = _text(effective_payload, "name")
    config["project"]["description"] = _text(
        effective_payload,
        "description",
        required=False,
    )
    config["pipeline"]["source"] = {
        "path": _text(effective_payload, "source_path"),
        "layer": _text(effective_payload, "source_layer"),
        "crs": _text(effective_payload, "source_crs"),
    }
    _configure_imagery(config, effective_payload)
    if "parcel_source" in effective_payload:
        _configure_parcels(config, effective_payload)
    _configure_buildings(config, effective_payload)
    _configure_spatial_context(config, effective_payload)
    _configure_context_limits(config, effective_payload)
    _configure_models(config, effective_payload)
    _configure_execution(config, effective_payload)


def create_project(projects_root: Path, payload: Mapping[str, Any]) -> ProjectContext:
    """Atomically create and validate a project from allowlisted web fields."""
    slug = _text(payload, "slug")
    name = _text(payload, "name")
    root = Path(projects_root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    destination = root / slug
    if destination.exists():
        raise FileExistsError(f"Project already exists: {slug}")
    staging_root = root / f".create-{uuid4().hex}"
    try:
        context = initialize_project(
            slug,
            projects_root=staging_root,
            name=name,
            imagery_source=str(payload.get("imagery_type", "wms")),
        )
        config = context.config
        _apply_project_payload(config, payload)
        validated = ProjectContext(ProjectLayout(staging_root, slug), config)
        with validated.layout.config_path.open("w", encoding="utf-8") as stream:
            yaml.safe_dump(config, stream, sort_keys=False, allow_unicode=True)
        os.replace(validated.root, destination)
    finally:
        shutil.rmtree(staging_root, ignore_errors=True)
    return ProjectContext.load(slug, projects_root=root)


def clone_project(
    context: ProjectContext,
    projects_root: Path,
    payload: Mapping[str, Any],
) -> ProjectContext:
    """Clone one saved configuration into a new project without managed data."""
    slug = _text(payload, "slug")
    name = _text(payload, "name")
    description = _text(payload, "description", required=False)
    root = Path(projects_root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    destination = root / slug
    if destination.exists():
        raise FileExistsError(f"Project already exists: {slug}")
    staging_root = root / f".clone-{uuid4().hex}"
    try:
        imagery = context.pipeline_config["imagery"]
        selected_imagery = next(
            source
            for source in imagery["sources"]
            if source["name"] == imagery["source"]
        )
        cloned = initialize_project(
            slug,
            projects_root=staging_root,
            name=name,
            imagery_source=str(selected_imagery["type"]),
        )
        config = deepcopy(context.config)
        config["project"]["slug"] = slug
        config["project"]["name"] = name
        config["project"]["description"] = description
        run = config.get("run", {})
        if not isinstance(run, Mapping):
            raise ValueError("Project run configuration must be a mapping")
        config["run"] = {
            **{
                str(key): value
                for key, value in run.items()
                if key not in {"operator", "operators", "overwrite"}
            },
            "operators": list(run_operators(run)),
        }
        validated = ProjectContext(cloned.layout, config)
        with validated.layout.config_path.open("w", encoding="utf-8") as stream:
            yaml.safe_dump(config, stream, sort_keys=False, allow_unicode=True)
        os.replace(validated.root, destination)
    finally:
        shutil.rmtree(staging_root, ignore_errors=True)
    return ProjectContext.load(slug, projects_root=root)


def update_project(
    context: ProjectContext,
    payload: Mapping[str, Any],
) -> ProjectContext:
    """Atomically replace every web-editable project setting."""
    payload_slug = _text(payload, "slug", required=False)
    if payload_slug and payload_slug != context.project_slug:
        raise ValueError("Project slug cannot be changed")
    validated = preview_project(context, payload)
    config = validated.config
    temporary = context.layout.config_path.with_name(f".project-{uuid4().hex}.yaml")
    try:
        with temporary.open("w", encoding="utf-8") as stream:
            yaml.safe_dump(config, stream, sort_keys=False, allow_unicode=True)
        os.replace(temporary, context.layout.config_path)
    finally:
        temporary.unlink(missing_ok=True)
    return ProjectContext.load(
        context.project_slug,
        projects_root=context.layout.projects_root,
    )


def preview_project(
    context: ProjectContext,
    payload: Mapping[str, Any],
) -> ProjectContext:
    """Validate a web draft against one project without writing it."""
    payload_slug = _text(payload, "slug", required=False)
    if payload_slug and payload_slug != context.project_slug:
        raise ValueError("Project slug cannot be changed")
    config = deepcopy(context.config)
    _apply_project_payload(config, payload)
    return ProjectContext(context.layout, config)


def preflight_new_project_draft(
    projects_root: Path,
    payload: Mapping[str, Any],
) -> dict[str, Any]:
    """Preflight a new web project in disposable managed storage."""
    slug = _text(payload, "slug")
    name = _text(payload, "name")
    root = Path(projects_root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    if (root / slug).exists():
        raise FileExistsError(f"Project already exists: {slug}")
    staging_root = root / f".preview-{uuid4().hex}"
    try:
        context = initialize_project(
            slug,
            projects_root=staging_root,
            name=name,
            imagery_source=str(payload.get("imagery_type", "wms")),
        )
        config = context.config
        _apply_project_payload(config, payload)
        draft = ProjectContext(ProjectLayout(root, slug), config)
        return preflight_project(draft, RunSpec.from_config(draft.config))
    finally:
        shutil.rmtree(staging_root, ignore_errors=True)


def delete_project(projects_root: Path, slug: str) -> None:
    """Delete one managed project directory after validating its boundary."""
    layout = ProjectLayout(projects_root, slug)
    if not layout.root.exists() or not layout.config_path.is_file():
        raise FileNotFoundError(f"Project not found: {slug}")
    if layout.root.is_symlink():
        raise ValueError("Refusing to delete a symlinked project directory")
    tombstone = layout.projects_root / f".delete-{uuid4().hex}"
    os.replace(layout.root, tombstone)
    shutil.rmtree(tombstone)


def project_descriptor(context: ProjectContext) -> dict[str, Any]:
    """Return safe project metadata and configured execution defaults."""
    pipeline = context.pipeline_config
    imagery = pipeline.get("imagery", {})
    selected_source = next(
        (
            source
            for source in imagery.get("sources", [])
            if source.get("name") == imagery.get("source")
        ),
        {},
    )
    model_roles = normalize_model_roles(pipeline)
    vocabulary = normalize_vocabulary(pipeline)
    model_settings = normalize_model_settings(pipeline)
    proposal_validation = pipeline.get("proposal_validation", {})
    parcels = pipeline.get("parcels", {})
    spatial_context = pipeline.get("spatial_context", {})
    spatial_source = (
        spatial_context.get("source", {})
        if isinstance(spatial_context, Mapping)
        else {}
    )
    if isinstance(spatial_context, Mapping) and spatial_context.get("enabled"):
        context_source_type = (
            spatial_source.get("type", "local")
            if isinstance(spatial_source, Mapping)
            else "local"
        )
    elif isinstance(parcels, Mapping) and parcels.get("enabled"):
        if parcels.get("path") and parcels.get("layer"):
            context_source_type = "extent_local"
        elif parcels.get("service_url") and parcels.get("type_name"):
            context_source_type = "extent_wfs"
        else:
            context_source_type = "disabled"
    else:
        context_source_type = "disabled"
    run = context.config.get("run", {})
    if not isinstance(run, Mapping):
        raise ValueError("Project run configuration must be a mapping")
    canonical_run = {
        **{
            str(key): value
            for key, value in run.items()
            if key not in {"operator", "operators", "overwrite"}
        },
        "operators": list(run_operators(run)),
    }
    return {
        "slug": context.project_slug,
        "name": context.config["project"].get("name"),
        "description": context.config["project"].get("description"),
        "source": pipeline.get("source", {}),
        "imagery": {
            "provider": imagery.get("provider"),
            "product": imagery.get("product"),
            "year": imagery.get("year"),
            "source": imagery.get("source"),
            "source_type": selected_source.get("type"),
            "crs": imagery.get("crs"),
            "resolution_m": imagery.get("resolution_m"),
            "context_size_m": imagery.get("context_size_m"),
            "minimum_coverage": imagery.get("minimum_coverage"),
            "attribution": imagery.get("attribution"),
            "license": imagery.get("license"),
            "service_url": selected_source.get("service_url"),
            "layer": selected_source.get("layer"),
            "version": selected_source.get("version"),
            "folders": selected_source.get("folders", []),
        },
        "parcels": parcels,
        "buildings": pipeline.get("buildings", {}),
        "spatial_context": spatial_context,
        "context_source_type": context_source_type,
        "context_limits": pipeline.get("context_limits", {}),
        "crop_profiles": normalize_crop_profiles(
            pipeline, list(pipeline.get("models", []))
        ),
        "models": pipeline.get("models", []),
        "model_roles": model_roles,
        "vocabulary": vocabulary,
        "model_settings": model_settings,
        "effective_model_settings": {
            definition.name: effective_model_settings(pipeline, definition.name)
            for definition in list_model_definitions()
        },
        "proposal_validation": dict(proposal_validation)
        if isinstance(proposal_validation, Mapping)
        else {},
        "automatic_review": bool(
            pipeline.get("proposal_validation", {}).get("enabled", False)
        ),
        "selection": context.config.get("selection", {}),
        "run": canonical_run,
        "configuration_sha256": context.config_sha256,
    }


def model_catalog_descriptors() -> list[dict[str, object]]:
    """Return proposal and consensus capabilities exposed by the workbench."""
    validation_only = {
        "clear_proposal_score",
        "validator_score_threshold",
        "minimum_positive_score",
        "minimum_positive_negative_ratio",
    }
    descriptors: list[dict[str, object]] = []
    for definition in list_model_definitions():
        descriptor = definition.as_dict()
        descriptor["roles"] = [
            role for role in definition.roles if role != "validator"
        ]
        descriptor["configurable_parameters"] = {
            key: value
            for key, value in definition.configurable_parameters.items()
            if key not in validation_only
        }
        descriptor["defaults"] = {
            key: value
            for key, value in definition.defaults.items()
            if key not in validation_only
        }
        descriptors.append(descriptor)
    return descriptors


def list_project_descriptors(projects_root: Path) -> list[dict[str, Any]]:
    """List valid projects while omitting invalid directories."""
    descriptors = []
    for slug in list_projects(projects_root):
        try:
            descriptors.append(
                project_descriptor(
                    ProjectContext.load(slug, projects_root=projects_root)
                )
            )
        except (OSError, ValueError):
            continue
    return descriptors


def _manifest_mapping(value: object) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _runtime_metadata(
    value: object,
    *,
    fields: frozenset[str],
    include_counts: bool = False,
) -> dict[str, Any]:
    """Return an allowlisted JSON-safe subset of runtime manifest metadata."""
    return {
        str(key): item
        for key, item in _manifest_mapping(value).items()
        if (
            str(key) in fields
            or (include_counts and str(key).endswith("_count"))
        )
        and (
            item is None
            or isinstance(item, (bool, int, str))
            or (isinstance(item, float) and math.isfinite(item))
        )
    }


def _hardware_runtime_metadata(value: object) -> dict[str, Any]:
    """Return safe scalar and per-GPU hardware fields for the web API."""
    metadata = _runtime_metadata(
        value,
        fields=frozenset(
            {
                "platform",
                "machine",
                "processor",
                "cpu_model",
                "python_version",
                "system_ram_bytes",
                "physical_cpu_count",
                "physical_core_count",
                "logical_cpu_count",
                "device_requested",
                "torch_version",
                "cuda_available",
                "cuda_device_count",
                "cuda_device",
                "peak_process_memory_bytes",
            }
        ),
    )
    gpus = _manifest_mapping(value).get("gpus", [])
    if isinstance(gpus, list):
        safe_gpus = [
            _runtime_metadata(
                gpu,
                fields=frozenset(
                    {
                        "index",
                        "name",
                        "total_vram_bytes",
                        "peak_memory_allocated_bytes",
                        "peak_memory_reserved_bytes",
                    }
                ),
            )
            for gpu in gpus
            if isinstance(gpu, Mapping)
        ]
        metadata["gpus"] = safe_gpus
    return metadata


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


def project_outputs_exist(context: ProjectContext) -> bool:
    """Return whether the project's single managed execution has artifacts."""
    output_dir = context.configured_path("output_dir")
    return any((output_dir / name).exists() for name in MANAGED_RUN_OUTPUTS)


def project_execution(context: ProjectContext) -> dict[str, Any] | None:
    """Describe the project's single managed execution without exposing paths."""
    output_dir = context.configured_path("output_dir")
    manifest_path = output_dir / "run.yaml"
    workspace_path = output_dir / "review.gpkg"
    if not project_outputs_exist(context):
        return None
    malformed = False
    manifest: dict[str, Any] = {}
    if manifest_path.is_file():
        try:
            with manifest_path.open(encoding="utf-8") as stream:
                loaded = yaml.safe_load(stream) or {}
            if not isinstance(loaded, Mapping):
                raise ValueError("run manifest must be a mapping")
            manifest = dict(loaded)
        except (
            OSError,
            UnicodeError,
            RecursionError,
            ValueError,
            yaml.YAMLError,
        ):
            malformed = True
    run = _manifest_mapping(manifest.get("run"))
    source = _manifest_mapping(manifest.get("source"))
    imagery = _manifest_mapping(manifest.get("imagery"))
    parcels = _manifest_mapping(manifest.get("parcels"))
    spatial_context = _manifest_mapping(manifest.get("spatial_context"))
    outputs = _manifest_mapping(manifest.get("outputs"))
    counts = _manifest_mapping(outputs.get("counts"))
    models = _manifest_mapping(manifest.get("models"))
    hardware = _hardware_runtime_metadata(manifest.get("hardware"))
    segmenter = _runtime_metadata(
        manifest.get("segmenter"),
        fields=frozenset(
            {
                "status",
                "reason",
                "candidate_policy",
                "device",
                "model_name",
                "time_s",
            }
        ),
        include_counts=True,
    )
    try:
        operators = list(run_operators(run))
    except ValueError:
        operators = []
        malformed = True
    completed = is_completed_project_manifest(manifest)
    if (
        manifest_path.is_file()
        and "completed_at" in run
        and not completed
    ):
        malformed = True
    recorded_hash = run.get("project_config_sha256")
    stale = bool(
        completed
        and recorded_hash
        and recorded_hash != context.config_sha256
    )
    reviewable = (
        completed
        and workspace_path.is_file()
        and not malformed
        and not stale
    )
    if malformed:
        state = "invalid"
    elif not completed:
        state = "incomplete"
    elif stale:
        state = "stale"
    elif reviewable:
        state = "reviewable"
    elif bool(run.get("prepare_only")):
        state = "prepared"
    else:
        state = "completed"
    return {
        "state": state,
        "reviewable": reviewable,
        "stale": stale,
        "created_at": run.get("created_at"),
        "started_at": run.get("started_at"),
        "completed_at": run.get("completed_at"),
        "duration_s": run.get("duration_s"),
        "operators": operators,
        "device": run.get("device_requested"),
        "models": list(run.get("models_requested", []))
        if isinstance(run.get("models_requested", []), list)
        else [],
        "prepare_only": bool(run.get("prepare_only", False)),
        "selection": {
            "count": source.get("selection_count"),
            "strategy": source.get("selection_strategy"),
            "stratify_by": source.get("stratify_by"),
            "filters": _manifest_mapping(source.get("filters")),
            "selected_seed_count": source.get("selected_seed_count"),
            "analysis_unit_count": source.get("analysis_unit_count"),
        },
        "imagery": {
            "provider": imagery.get("provider"),
            "product": imagery.get("product"),
            "year": imagery.get("year"),
            "source": imagery.get("source"),
        },
        "context": {
            "enabled": bool(spatial_context.get("enabled", False)),
            "name": spatial_context.get("name"),
            "source": _manifest_mapping(spatial_context.get("source")).get("type"),
            "feature_count": spatial_context.get("feature_count"),
            "parcels_enabled": bool(parcels.get("enabled", False)),
            "parcel_source": parcels.get("source"),
        },
        "counts": counts,
        "hardware": hardware,
        "model_results": {
            str(name): _runtime_metadata(
                metadata,
                fields=frozenset({"status", "device", "time_s"}),
                include_counts=True,
            )
            for name, metadata in models.items()
        },
        "segmenter": segmenter,
    }


def _positive_number(value: object) -> float | None:
    """Return one finite positive number without accepting booleans."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) and number > 0 else None


def _positive_integer(value: object) -> int | None:
    """Return one positive integer without coercing malformed manifest data."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        return None
    return value


def _comparable_run_rates(
    projects_root: Path,
    *,
    model_names: tuple[str, ...],
    device: str,
    prepare_only: bool,
    project_config_sha256: str,
) -> list[float]:
    """Read rates from comparable project runs and exact-config calibrations."""
    try:
        project_dirs = sorted(projects_root.iterdir(), key=lambda path: path.name)
    except OSError:
        return []
    requested_models = frozenset(model_names)
    rates: list[float] = []
    for project_dir in project_dirs:
        if project_dir.is_symlink() or not project_dir.is_dir():
            continue
        config_path = project_dir / "project.yaml"
        if config_path.is_symlink() or not config_path.is_file():
            continue
        manifest_paths = [project_dir / "dist" / "run.yaml"]
        test_root = project_dir / "sandbox" / "tests"
        if test_root.is_dir() and not test_root.is_symlink():
            try:
                test_dirs = sorted(test_root.iterdir(), key=lambda path: path.name)
            except OSError:
                test_dirs = []
            manifest_paths.extend(
                test_dir / "run.yaml"
                for test_dir in test_dirs
                if test_dir.is_dir() and not test_dir.is_symlink()
            )
        for manifest_path in manifest_paths:
            if (
                manifest_path.parent.is_symlink()
                or manifest_path.is_symlink()
                or not manifest_path.is_file()
            ):
                continue
            try:
                with manifest_path.open(encoding="utf-8") as stream:
                    loaded = yaml.safe_load(stream)
            except (OSError, UnicodeError, RecursionError, yaml.YAMLError):
                continue
            if not isinstance(loaded, Mapping):
                continue
            run = _manifest_mapping(loaded.get("run"))
            source = _manifest_mapping(loaded.get("source"))
            completed_at = run.get("completed_at")
            models = run.get("models_requested")
            manifest_prepare_only = run.get("prepare_only", False)
            run_kind = run.get("run_kind", "project")
            if (
                not isinstance(completed_at, str)
                or not completed_at.strip()
                or not isinstance(models, list)
                or any(not isinstance(name, str) for name in models)
                or frozenset(models) != requested_models
                or run.get("device_requested") != device
                or not isinstance(manifest_prepare_only, bool)
                or manifest_prepare_only != prepare_only
                or run_kind not in {"project", "project_test"}
                or (
                    run_kind == "project_test"
                    and run.get("project_config_sha256")
                    != project_config_sha256
                )
            ):
                continue
            duration_s = _positive_number(run.get("duration_s"))
            seed_count = _positive_integer(source.get("selected_seed_count"))
            if duration_s is None or seed_count is None:
                continue
            rates.append(duration_s / seed_count)
    return rates


def _remote_pacing_budget(
    pipeline: Mapping[str, Any],
    selected_seed_count: int,
) -> dict[str, Any]:
    """Describe worst-case base pacing before spatial WFS cache reuse."""
    services: list[dict[str, Any]] = []
    parcels = pipeline.get("parcels")
    if isinstance(parcels, Mapping):
        service_url = parcels.get("service_url")
        interval_s = _positive_number(parcels.get("request_interval_s"))
        is_remote_wfs = (
            parcels.get("enabled") is True
            and parcels.get("path") is None
            and isinstance(service_url, str)
            and bool(service_url.strip())
        )
        if is_remote_wfs and interval_s is not None and selected_seed_count > 0:
            services.append(
                {
                    "service": "parcel_wfs",
                    "request_count_ceiling": selected_seed_count,
                    "request_interval_s": interval_s,
                    "maximum_base_pacing_s": round(
                        selected_seed_count * interval_s,
                        2,
                    ),
                    "basis": "one_request_per_seed_without_spatial_reuse",
                }
            )
    maximum_base_pacing_s = round(
        sum(service["maximum_base_pacing_s"] for service in services),
        2,
    )
    return {
        "status": "available" if services else "not_applicable",
        "maximum_base_pacing_s": maximum_base_pacing_s,
        "pacing_ceiling_only": True,
        "cache_assumption": "cold",
        "spatial_reuse": True,
        "services": services,
        "excludes": [
            "network_transfer_and_server_response_time",
            "retries_and_backoff",
            "remote_requests_without_a_deterministic_preflight_count",
            "model_loading_and_inference_time",
            "local_processing_and_output_time",
        ],
    }


def _duration_ca(seconds: float) -> str:
    """Format a duration compactly for a Catalan explanatory message."""
    total_seconds = max(0, round(seconds))
    hours, remainder = divmod(total_seconds, 3600)
    minutes, remaining_seconds = divmod(remainder, 60)
    parts = []
    if hours:
        parts.append(f"{hours} h")
    if minutes:
        parts.append(f"{minutes} min")
    if remaining_seconds or not parts:
        parts.append(f"{remaining_seconds} s")
    return " ".join(parts)


def _execution_estimate(
    context: ProjectContext,
    pipeline: Mapping[str, Any],
    spec: RunSpec,
    selected_seed_count: int,
) -> dict[str, Any]:
    """Build an honest historical projection and remote pacing budget."""
    rates = _comparable_run_rates(
        context.layout.projects_root,
        model_names=spec.model_names,
        device=spec.device,
        prepare_only=spec.prepare_only,
        project_config_sha256=context.config_sha256,
    )
    remote_pacing = _remote_pacing_budget(pipeline, selected_seed_count)
    assumptions = [
        "Només es comparen execucions completades amb el mateix conjunt de "
        "models, dispositiu sol·licitat i mode de preparació; les calibracions "
        "de test exigeixen exactament la configuració actual.",
        "La projecció central usa la mediana dels segons per llavor; el rang usa "
        "les taxes mínima i màxima observades i no és un interval estadístic.",
        "Les diferències de maquinari, memòria cau, dades, xarxa i càrrega dels "
        "serveis entre execucions no estan controlades.",
        "El pressupost remot és el màxim de pauses base si cap parcel·la WFS es "
        "reutilitza; la cache espacial pot reduir-lo. Exclou transferència, "
        "resposta, reintents, models i processament local.",
    ]
    estimate: dict[str, Any] = {
        "method": "historical_per_seed",
        "status": "unavailable_no_comparable_runs",
        "selected_seed_count": selected_seed_count,
        "estimated_duration_s": None,
        "estimated_duration_range_s": None,
        "historical_projection_s": None,
        "historical_rate_s_per_seed": None,
        "comparable_run_count": len(rates),
        "remote_pacing": remote_pacing,
        "assumptions": assumptions,
        "message_ca": (
            "No hi ha execucions comparables; no es pot estimar honestament "
            "la durada total."
        ),
    }
    if selected_seed_count < 1:
        estimate["status"] = "unavailable_no_selected_seeds"
        estimate["message_ca"] = (
            "No hi ha llavors seleccionades; no es pot estimar la durada."
        )
        return estimate
    if not rates:
        if remote_pacing["status"] == "available":
            pacing_s = float(remote_pacing["maximum_base_pacing_s"])
            estimate["message_ca"] = (
                "No hi ha execucions comparables per estimar el total. Amb la "
                "memòria cau freda i sense cap reutilització espacial, les pauses "
                f"WFS sumarien com a màxim {_duration_ca(pacing_s)}; no és una "
                "estimació del temps total."
            )
        return estimate

    central_rate = median(rates)
    minimum_rate = min(rates)
    maximum_rate = max(rates)
    historical_central = central_rate * selected_seed_count
    historical_minimum = minimum_rate * selected_seed_count
    historical_maximum = maximum_rate * selected_seed_count
    estimated_duration = historical_central
    estimated_minimum = historical_minimum
    estimated_maximum = historical_maximum
    comparable_label = (
        "1 execució comparable"
        if len(rates) == 1
        else f"{len(rates)} execucions comparables"
    )
    estimate.update(
        {
            "status": "available",
            "estimated_duration_s": round(estimated_duration, 2),
            "estimated_duration_range_s": {
                "minimum": round(estimated_minimum, 2),
                "maximum": round(estimated_maximum, 2),
                "basis": "minimum_and_maximum_observed_per_seed_rates",
            },
            "historical_projection_s": {
                "central": round(historical_central, 2),
                "minimum": round(historical_minimum, 2),
                "maximum": round(historical_maximum, 2),
            },
            "historical_rate_s_per_seed": {
                "central": round(central_rate, 6),
                "minimum_observed": round(minimum_rate, 6),
                "maximum_observed": round(maximum_rate, 6),
                "central_method": "median",
            },
            "message_ca": (
                f"Estimació de {_duration_ca(estimated_duration)} basada en "
                f"{comparable_label}; rang observat de "
                f"{_duration_ca(estimated_minimum)} a "
                f"{_duration_ca(estimated_maximum)}."
            ),
        }
    )
    return estimate


def preflight_project(context: ProjectContext, spec: RunSpec) -> dict[str, Any]:
    """Check inputs and effective run settings without starting remote work."""
    checks: list[dict[str, str]] = []
    pipeline = context.pipeline_config
    source = pipeline["source"]
    try:
        source_path = context.resolve_input_path(source["path"])
        diagnostics: dict[str, Any] = {}
        candidates = load_seed_candidates(
            source_path,
            str(source["layer"]),
            source_crs=str(source["crs"]),
            target_crs=str(pipeline["imagery"]["crs"]),
            stratify_by=spec.stratify_by,
            attribute_filters=dict(spec.source_filters),
            diagnostics=diagnostics,
        )
        checks.append(
            {
                "name": "seed_layer",
                "status": "ok",
                "message": (
                    f"{source['layer']} · {len(candidates)} punts vàlids · "
                    f"{source['crs']}"
                ),
            }
        )
    except (OSError, ValueError, KeyError) as error:
        candidates = []
        checks.append(
            {"name": "seed_layer", "status": "error", "message": str(error)}
        )
    try:
        if not candidates:
            raise ValueError(
                "La capa de punts no està disponible o no conté geometries vàlides"
            )
        selected = select_seeds(
            candidates,
            count=spec.count,
            source_fids=spec.source_fids,
            strategy=spec.selection_strategy,
            random_seed=spec.random_seed,
            stratify_by=spec.stratify_by,
        )
        if not selected:
            raise ValueError("La selecció no conté cap punt vàlid")
        strategy_labels = {
            "source_order": "ordre de la font",
            "maximin": "màxima separació",
            "random": "aleatòria reproduïble",
        }
        checks.append(
            {
                "name": "selection",
                "status": "ok",
                "message": (
                    f"{len(selected)} seleccionades · "
                    f"{strategy_labels[spec.selection_strategy]} · "
                    + (
                        f"repartides per {spec.stratify_by} · "
                        if spec.stratify_by
                        else ""
                    )
                    + (
                        ", ".join(
                            format_attribute_filter(name, value)
                            for name, value in spec.source_filters
                        )
                        if spec.source_filters
                        else "sense filtre d'atributs"
                    )
                ),
            }
        )
    except (OSError, ValueError, KeyError) as error:
        selected = []
        checks.append(
            {"name": "selection", "status": "error", "message": str(error)}
        )
    imagery = pipeline["imagery"]
    imagery_source = next(
        (
            value
            for value in imagery.get("sources", [])
            if value.get("name") == imagery.get("source")
        ),
        None,
    )
    if imagery_source is None:
        checks.append(
            {
                "name": "imagery",
                "status": "error",
                "message": "La font d'ortofoto seleccionada no està configurada",
            }
        )
    elif imagery_source.get("type") == "geotiff_collection":
        imagery_error = None
        try:
            rasters = RasterCatalog.discover(
                context.resolve_input_path(value)
                for value in imagery_source.get("folders", [])
            )
            for raster in rasters:
                raster_dependencies(raster)
            raster_count = len(rasters)
        except (OSError, ValueError) as error:
            raster_count = 0
            imagery_error = str(error)
        checks.append(
            {
                "name": "imagery",
                "status": "ok" if raster_count else "error",
                "message": imagery_error or f"{raster_count} ràsters locals trobats",
            }
        )
    else:
        checks.append(
            {
                "name": "imagery",
                "status": "warning",
                "message": (
                    "Preflight fora de línia, sense consulta de xarxa: "
                    f"capa {imagery_source.get('layer', 'no configurada')} · "
                    f"{imagery.get('resolution_m', '?')} m/px · cobertura mínima "
                    f"{imagery.get('minimum_coverage', '?')} configurats. La "
                    "cobertura real es valida durant la preparació; qualsevol "
                    "error atura l'execució sense font alternativa."
                ),
            }
        )
    context_messages: list[str] = []
    context_errors: list[str] = []
    parcels = pipeline.get("parcels", {})
    if isinstance(parcels, Mapping) and parcels.get("enabled"):
        if parcels.get("service_url") and parcels.get("type_name"):
            context_messages.append(
                f"geometries WFS d’agrupació/extensió {parcels['type_name']}"
            )
        elif parcels.get("path") and parcels.get("layer"):
            try:
                parcel_path = context.resolve_input_path(parcels["path"])
                with fiona.open(
                    parcel_path,
                    layer=str(parcels["layer"]),
                ) as layer:
                    source_crs = layer.crs_wkt or layer.crs
                    if not source_crs:
                        raise ValueError(
                            f"La font parcel·lària local no té CRS: {parcel_path}"
                        )
                    geometry = str(layer.schema.get("geometry", ""))
                    geometry_type = geometry.removeprefix("3D ")
                    if geometry_type not in {"Polygon", "MultiPolygon"}:
                        raise ValueError(
                            "La capa parcel·lària local ha de tenir geometria "
                            f"poligonal, no {geometry or 'desconeguda'}"
                        )
                    crs_label = layer.crs.to_string()
                context_messages.append(
                    "geometries locals d’agrupació/extensió "
                    f"{parcels['layer']} · {geometry} · {crs_label}"
                )
            except (OSError, ValueError) as error:
                context_errors.append(str(error))
        else:
            context_errors.append(
                "falta la font o la capa d’agrupació/extensió"
            )
    buildings = pipeline.get("buildings", {})
    if isinstance(buildings, Mapping) and buildings.get("enabled"):
        if buildings.get("collection_url"):
            context_messages.append("API d'edificis candidats")
        else:
            context_errors.append("falta l'URL de la col·lecció d'edificis")
    spatial_context = pipeline.get("spatial_context", {})
    if isinstance(spatial_context, Mapping) and spatial_context.get("enabled"):
        source = spatial_context.get("source", {})
        if not isinstance(source, Mapping):
            context_errors.append("falta la font d'entorn")
        elif source.get("type") == "local":
            if source.get("path") and source.get("layer"):
                try:
                    context_path = context.resolve_input_path(source["path"])
                    with fiona.open(context_path, layer=str(source["layer"])) as layer:
                        geometry = layer.schema.get("geometry", "geometria")
                    context_messages.append(
                        f"{spatial_context.get('name', 'entorn')} local · "
                        f"{source['layer']} · {geometry}"
                    )
                except (OSError, ValueError) as error:
                    context_errors.append(str(error))
            else:
                context_errors.append("falta el fitxer o la capa d'entorn")
        elif source.get("type") == "wfs":
            if source.get("service_url") and source.get("layer"):
                context_messages.append(
                    f"{spatial_context.get('name', 'entorn')} WFS · {source['layer']}"
                )
            else:
                context_errors.append("falta l'URL WFS o la capa d'entorn")
        elif source.get("type") == "ogc_api_features":
            if source.get("service_url"):
                context_messages.append(
                    f"{spatial_context.get('name', 'entorn')} · OGC API Features"
                )
            else:
                context_errors.append("falta l'URL de la col·lecció d'entorn")
        else:
            context_errors.append("el tipus de font d'entorn no és vàlid")
    checks.append(
        {
            "name": "geometric_context",
            "status": "error" if context_errors else "ok",
            "message": "; ".join(context_errors or context_messages)
            or "només context fix al voltant del punt",
        }
    )
    model_inputs: list[dict[str, Any]] = []
    resolution = imagery.get("resolution_m")
    try:
        resolution_m = float(resolution)
        if resolution_m <= 0:
            raise ValueError("La resolució d'ortofoto no és vàlida")
        profiles = normalize_crop_profiles(pipeline, list(spec.model_names))
        model_inputs = _model_input_metadata(pipeline, list(spec.model_names))
        descriptions = []
        for model_name, profile in profiles.items():
            if profile["strategy"] == "regular_grid":
                descriptions.append(
                    f"{model_name}: {profile['size_m']:g} m, "
                    f"solapament {profile['overlap_m']:g} m"
                )
            else:
                descriptions.append(
                    f"{model_name}: propostes {profile['minimum_size_m']:g}-"
                    f"{profile['maximum_size_m']:g} m, marge "
                    f"{profile['padding_m']:g} m"
                )
        checks.append(
            {
                "name": "crops",
                "status": "ok",
                "message": "; ".join(descriptions) or "sense models seleccionats",
            }
        )
    except (KeyError, TypeError, ValueError) as error:
        checks.append({"name": "crops", "status": "error", "message": str(error)})
    unsupported_models = sorted(set(spec.model_names) - project_model_names())
    role_errors: list[str] = []
    configured_roles: dict[str, list[str]] = {
        "proposal": [],
        "validator": [],
        "evidence": [],
    }
    if not unsupported_models:
        try:
            configured_roles = normalize_model_roles(pipeline)
            missing_proposals = sorted(
                set(configured_roles["proposal"]).difference(spec.model_names)
            )
            if missing_proposals:
                role_errors.append(
                    "falten generadors de propostes: "
                    f"{', '.join(missing_proposals)}"
                )
            for model_name in spec.model_names:
                if (
                    model_name not in configured_roles["proposal"]
                    and "evidence" not in model_definition(model_name).roles
                ):
                    role_errors.append(
                        f"{model_name} no admet el rol d'evidència"
                    )
        except ValueError as error:
            role_errors.append(str(error))
    if unsupported_models:
        checks.append(
            {
                "name": "models",
                "status": "error",
                "message": (
                    f"Models no compatibles: {', '.join(unsupported_models)}"
                ),
            }
        )
    elif not spec.model_names or role_errors:
        checks.append(
            {
                "name": "models",
                "status": "error",
                "message": "; ".join(role_errors)
                if role_errors
                else "No hi ha models seleccionats",
            }
        )
    else:
        evidence_names = [
            name
            for name in spec.model_names
            if name not in configured_roles["proposal"]
        ]
        model_input_labels: list[str] = []
        for model_name in spec.model_names:
            definition = model_definition(model_name)
            preprocessing = definition.input_preprocessing
            try:
                parameters = effective_model_settings(pipeline, model_name)[
                    "parameters"
                ]
            except (TypeError, ValueError):
                model_input_labels.append(
                    f"{definition.label}: entrada no vàlida"
                )
                continue
            if preprocessing["mode"] == "fixed_square_resize":
                target = f"{preprocessing['size_px']} px"
            elif preprocessing["mode"] == "square_resize":
                target = f"{parameters[str(preprocessing['size_parameter'])]} px"
            else:
                shortest = parameters[str(preprocessing["shortest_edge_parameter"])]
                longest = parameters[str(preprocessing["longest_edge_parameter"])]
                target = f"costat curt {shortest} px, màxim {longest} px"
            model_input_labels.append(
                f"{definition.label} → {target}"
            )
        checks.append(
            {
                "name": "models",
                "status": "ok",
                "message": (
                    f"proposta: {', '.join(configured_roles['proposal'])} · "
                    f"evidència: {', '.join(evidence_names) or 'cap'} · "
                    f"entrada: {'; '.join(model_input_labels)}"
                ),
            }
        )
    vocabulary_errors: list[str] = []
    zero_shot_models = [
        name
        for name in dict.fromkeys(spec.model_names)
        if not unsupported_models and model_definition(name).supports_vocabulary
    ]
    try:
        vocabulary = normalize_vocabulary(pipeline)
        normalize_model_settings(pipeline)
        for model_name in zero_shot_models:
            effective_model_settings(pipeline, model_name)
        if zero_shot_models and not vocabulary["positive_labels"]:
            raise ValueError("Selected zero-shot models require positive vocabulary labels")
    except (OSError, TypeError, ValueError) as error:
        vocabulary = {"positive_labels": [], "negative_labels": []}
        vocabulary_errors.append(str(error))
    checks.append(
        {
            "name": "vocabulary",
            "status": "error" if vocabulary_errors else "ok",
            "message": "; ".join(vocabulary_errors)
            if vocabulary_errors
            else (
                f"{len(vocabulary['positive_labels'])} "
                f"senyal{'s' if len(vocabulary['positive_labels']) != 1 else ''} · "
                f"{len(vocabulary['negative_labels'])} "
                f"confusor{'s' if len(vocabulary['negative_labels']) != 1 else ''} · "
                f"{len(zero_shot_models)} "
                f"model{'s' if len(zero_shot_models) != 1 else ''} zero-shot"
            ),
        }
    )
    if spec.device == "cuda":
        try:
            import torch

            cuda_available = bool(torch.cuda.is_available())
        except ImportError:
            cuda_available = False
        checks.append(
            {
                "name": "device",
                "status": "ok" if cuda_available else "error",
                "message": (
                    "CUDA disponible" if cuda_available else "CUDA no disponible"
                ),
            }
        )
    else:
        checks.append(
            {"name": "device", "status": "ok", "message": spec.device}
        )
    execution = project_execution(context)
    execution_state = execution["state"] if execution is not None else None
    recoverable = execution_state in {"incomplete", "invalid"}
    if recoverable:
        output_status = "warning"
        output_message = (
            "Execució interrompuda o invàlida recuperable: en tornar a "
            "executar es netejaran només els resultats gestionats de dist; "
            "es conservaran les memòries cau de preparació i d'ortofoto."
        )
    elif execution is not None:
        output_status = "error"
        output_message = (
            "Ja hi ha un resultat immutable; duplica el projecte per "
            "executar una altra configuració"
        )
    else:
        output_status = "ok"
        output_message = "Directori de resultats disponible"
    checks.append(
        {
            "name": "output",
            "status": output_status,
            "message": output_message,
        }
    )
    return {
        "ready": not any(check["status"] == "error" for check in checks),
        "selected_seed_count": len(selected),
        "execution_estimate": _execution_estimate(
            context,
            pipeline,
            spec,
            len(selected),
        ),
        "model_inputs": model_inputs,
        "checks": checks,
    }
