"""Read and attribute neutral spatial context for a group of seeds."""

from __future__ import annotations

import hashlib
import json
import math
from datetime import date, datetime, time as datetime_time, timezone
from pathlib import Path
from typing import Any, Mapping
import fiona
import requests
import yaml
from pyproj import CRS, Transformer
from shapely import make_valid
from shapely.geometry import box, shape
from shapely.geometry.base import BaseGeometry
from shapely.ops import transform as transform_geometry
from urllib.parse import parse_qsl, urlsplit, urlunsplit
from ..types import Seed, SpatialContextFeature

from . import sources
from .sources import (
    _dataset_sha256,
    _geojson_features,
    _publish_cache_pair,
    _redacted_request_descriptor,
    _remove_cache_pair,
    _wfs_endpoint,
)


def _context_feature(
    raw_feature: Mapping[str, Any],
    *,
    index: int,
    source_crs: object,
    target_crs: str,
    source_name: str,
    id_attribute: str | None,
    seeds: tuple[Seed, ...],
    spatial_predicate: str,
) -> SpatialContextFeature | None:
    raw_geometry = raw_feature.get("geometry")
    if raw_geometry is None:
        return None
    geometry = make_valid(shape(raw_geometry))
    if geometry.is_empty:
        return None
    if CRS.from_user_input(source_crs) != CRS.from_user_input(target_crs):
        transformer = Transformer.from_crs(source_crs, target_crs, always_xy=True)
        geometry = transform_geometry(transformer.transform, geometry)
    properties = {
        str(key): _context_property(value)
        for key, value in dict(raw_feature.get("properties") or {}).items()
    }
    identifier = properties.get(id_attribute) if id_attribute else None
    if identifier in (None, ""):
        identifier = raw_feature.get("id", index)
    matching_seed_ids = tuple(
        seed.sample_id
        for seed in seeds
        if _matches_spatial_predicate(seed.point, geometry, spatial_predicate)
    )
    if not matching_seed_ids:
        return None
    return SpatialContextFeature(
        context_id=str(identifier),
        geometry=geometry,
        source_name=source_name,
        spatial_predicate=spatial_predicate,
        matching_seed_ids=matching_seed_ids,
        properties=properties,
    )


_SPATIAL_PREDICATES = frozenset({"intersects", "within", "touches", "covered_by"})


def _matches_spatial_predicate(
    seed_geometry: BaseGeometry,
    context_geometry: BaseGeometry,
    predicate: str,
) -> bool:
    """Evaluate an allowlisted predicate from the seed to a context geometry."""
    if predicate == "intersects":
        return bool(seed_geometry.intersects(context_geometry))
    if predicate == "within":
        return bool(seed_geometry.within(context_geometry))
    if predicate == "touches":
        return bool(seed_geometry.touches(context_geometry))
    if predicate == "covered_by":
        return bool(context_geometry.covers(seed_geometry))
    raise ValueError(f"Unsupported spatial context predicate: {predicate}")


def _context_property(value: object) -> str | int | float | bool | None:
    if value is None or isinstance(value, (str, int, bool)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, (date, datetime, datetime_time)):
        return value.isoformat()
    if isinstance(value, bytes):
        return value.hex()
    if isinstance(value, (list, tuple, dict)):
        return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    return str(value)


def fetch_spatial_context(
    seeds: tuple[Seed, ...],
    bounds: tuple[float, ...],
    config: Mapping[str, Any],
    sample_dir: Path,
    target_crs: str,
    *,
    overwrite: bool,
    source_fingerprint: str | None = None,
) -> tuple[list[SpatialContextFeature], dict[str, Any]]:
    """Load matching context geometries from a local or OGC vector source."""
    if not config.get("enabled", False):
        return [], {"enabled": False}
    name = str(config.get("name", "")).strip()
    if not name:
        raise ValueError("Spatial context requires a visible name")
    source = config.get("source")
    if not isinstance(source, Mapping):
        raise ValueError("Spatial context requires a source mapping")
    source_type = str(source.get("type", "")).strip().lower()
    if source_type not in {"local", "wfs", "ogc_api_features"}:
        raise ValueError(
            "Spatial context source type must be local, wfs, or ogc_api_features"
        )
    layer = str(source.get("layer", "")).strip()
    if source_type in {"local", "wfs"} and not layer:
        raise ValueError("Spatial context requires a source layer")
    spatial_predicate = str(config.get("spatial_predicate", "intersects")).lower()
    if spatial_predicate not in _SPATIAL_PREDICATES:
        raise ValueError(
            "Spatial context predicate must be intersects, within, touches, "
            "or covered_by"
        )
    buffer_m = float(config.get("buffer_m", 0))
    if not math.isfinite(buffer_m) or buffer_m < 0:
        raise ValueError("Spatial context buffer_m cannot be negative")
    query_geometry = box(*bounds).buffer(buffer_m)
    id_attribute_value = source.get("id_attribute")
    id_attribute = (
        str(id_attribute_value).strip() if id_attribute_value is not None else None
    )
    if id_attribute == "":
        id_attribute = None
    raw_features: list[Mapping[str, Any]]
    metadata: dict[str, Any] = {
        "enabled": True,
        "name": name,
        "buffer_m": buffer_m,
        "spatial_predicate": spatial_predicate,
        "source_type": source_type,
    }
    if layer:
        metadata["layer"] = layer
    if source_type == "local":
        path = Path(str(source.get("path", "")))
        if not path.is_file():
            raise FileNotFoundError(f"Spatial context dataset not found: {path}")
        with fiona.open(path, layer=layer) as collection:
            source_crs = collection.crs_wkt or collection.crs
            if not source_crs:
                raise ValueError("Spatial context dataset has no CRS")
            transformer = Transformer.from_crs(target_crs, source_crs, always_xy=True)
            source_query = transform_geometry(transformer.transform, query_geometry)
            raw_features = list(collection.filter(bbox=source_query.bounds))
        metadata.update(
            {
                "path": str(path),
                "sha256": source_fingerprint or _dataset_sha256(path),
                "source_crs": CRS.from_user_input(source_crs).to_string(),
            }
        )
    else:
        service_url = str(source.get("service_url", "")).strip()
        if not service_url:
            raise ValueError("Remote spatial context requires service_url")
        if source_type == "wfs":
            endpoint, preserved = _wfs_endpoint(service_url)
            params = {
                **preserved,
                "service": "WFS",
                "request": "GetFeature",
                "version": str(source.get("version", "2.0.0")),
                "typeNames": layer,
                "outputFormat": "application/json",
                "srsName": target_crs,
                "bbox": ",".join(
                    str(value) for value in (*query_geometry.bounds, target_crs)
                ),
            }
            source_crs = target_crs
        else:
            parsed = urlsplit(service_url)
            endpoint = urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", ""))
            preserved = {
                key: value
                for key, value in parse_qsl(parsed.query, keep_blank_values=True)
                if key.lower() not in {"bbox", "f", "limit", "filter", "filter-lang"}
            }
            to_wgs84 = Transformer.from_crs(target_crs, "EPSG:4326", always_xy=True)
            service_query = transform_geometry(to_wgs84.transform, query_geometry)
            params = {
                **preserved,
                "bbox": ",".join(str(value) for value in service_query.bounds),
                "f": "json",
                "limit": str(int(source.get("limit", 1000))),
            }
            context_filter = str(source.get("filter", "")).strip()
            if context_filter:
                params.update({"filter": context_filter, "filter-lang": "cql2-text"})
            source_crs = "EPSG:4326"
        request_bytes = json.dumps(
            {"service_url": endpoint, "params": params},
            ensure_ascii=False,
            sort_keys=True,
        ).encode("utf-8")
        request_hash = hashlib.sha256(request_bytes).hexdigest()
        cache_stem = f"spatial-context-{source_type}-{request_hash[:16]}"
        cache_path = sample_dir / f"{cache_stem}.json"
        metadata_path = sample_dir / f"{cache_stem}.yaml"
        source_label = f"Spatial context {source_type}"

        def parse_remote_data(
            value: object,
        ) -> tuple[list[SpatialContextFeature], object]:
            raw_remote_features = _geojson_features(value, source_label)
            response_crs: object = source_crs
            if isinstance(value, Mapping):
                crs_descriptor = value.get("crs")
                if isinstance(crs_descriptor, Mapping):
                    properties = crs_descriptor.get("properties")
                    if isinstance(properties, Mapping) and properties.get("name"):
                        response_crs = properties["name"]
            parsed_features = [
                feature
                for index, raw_feature in enumerate(raw_remote_features, start=1)
                if (
                    feature := _context_feature(
                        raw_feature,
                        index=index,
                        source_crs=response_crs,
                        target_crs=target_crs,
                        source_name=name,
                        id_attribute=id_attribute,
                        seeds=seeds,
                        spatial_predicate=spatial_predicate,
                    )
                )
                is not None
                and feature.geometry.intersects(query_geometry)
            ]
            return parsed_features, response_crs

        features: list[SpatialContextFeature] | None = None
        response_metadata: Mapping[str, Any] | None = None
        if cache_path.exists() and metadata_path.exists() and not overwrite:
            try:
                data = json.loads(cache_path.read_text(encoding="utf-8"))
                loaded_metadata = yaml.safe_load(
                    metadata_path.read_text(encoding="utf-8")
                )
                if not isinstance(loaded_metadata, Mapping):
                    raise ValueError("Spatial context cache metadata is invalid")
                features, source_crs = parse_remote_data(data)
                response_metadata = loaded_metadata
            except Exception:
                _remove_cache_pair(cache_path, metadata_path)
                features = None
        if features is None:
            response = sources._http_session().get(
                endpoint,
                params=params,
                timeout=float(source.get("timeout_s", 60)),
            )
            response.raise_for_status()
            try:
                data = response.json()
            except requests.JSONDecodeError as error:
                raise ValueError(
                    f"Spatial context {source_type} did not return GeoJSON"
                ) from error
            features, source_crs = parse_remote_data(data)
            response_metadata = {
                "request": _redacted_request_descriptor(endpoint, params),
                "retrieved_at": datetime.now(timezone.utc).isoformat(),
                "response_sha256": hashlib.sha256(response.content).hexdigest(),
                "etag": response.headers.get("ETag"),
                "last_modified": response.headers.get("Last-Modified"),
            }
            _publish_cache_pair(
                cache_path,
                json.dumps(data, ensure_ascii=False).encode("utf-8"),
                metadata_path,
                yaml.safe_dump(response_metadata, sort_keys=False).encode("utf-8"),
            )
        metadata.update(
            {
                "service_url": endpoint,
                **(
                    dict(response_metadata)
                    if isinstance(response_metadata, Mapping)
                    else {}
                ),
            }
        )
        metadata["feature_count"] = len(features)
        return features, metadata

    features = [
        feature
        for index, raw_feature in enumerate(raw_features, start=1)
        if (
            feature := _context_feature(
                raw_feature,
                index=index,
                source_crs=source_crs,
                target_crs=target_crs,
                source_name=name,
                id_attribute=id_attribute,
                seeds=seeds,
                spatial_predicate=spatial_predicate,
            )
        )
        is not None
        and feature.geometry.intersects(query_geometry)
    ]
    metadata["feature_count"] = len(features)
    return features, metadata
