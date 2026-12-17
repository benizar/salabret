"""Configure imagery, parcel extents and optional spatial inputs."""

from __future__ import annotations

from typing import Any, Mapping

from .fields import _integer, _number, _text, _url, _year_or_edition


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
            payload, "parcel_query_buffer_m", default=10, minimum=0 if source == 'disabled' else 0.000001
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


def _configure_inputs(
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
