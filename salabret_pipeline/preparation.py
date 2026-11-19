"""Reference selection, ICGC downloads, and deterministic chip creation."""

from __future__ import annotations

import hashlib
import json
import math
import random
import time
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import dataclass
from datetime import date, datetime, time as datetime_time, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterable, Mapping
from xml.etree import ElementTree

import fiona
import numpy as np
import rasterio
import requests
import yaml
from pyproj import CRS, Transformer
from rasterio.transform import array_bounds
from rasterio.windows import Window
from requests.adapters import HTTPAdapter
from shapely import STRtree, make_valid
from shapely.geometry import Point, Polygon, box, mapping, shape
from shapely.geometry.base import BaseGeometry
from shapely.ops import transform as transform_geometry, unary_union
from urllib.parse import parse_qsl, urlsplit, urlunsplit
from urllib3.util.retry import Retry

from .config import project_path, project_relative_path, validate_seed_priority
from .filters import matches_attribute_filter, normalize_attribute_filters
from .imagery import (
    Coord1kWmsImagerySource,
    ImagerySource,
    RasterGrid,
    WmsImagerySource,
    build_imagery_source,
    materialize_context,
    normalize_imagery_config,
)
from .imagery.wms import redact_url
from .model_catalog import model_definition, normalize_crop_profiles
from .types import (
    Building,
    Chip,
    Parcel,
    PreparedSample,
    Seed,
    SpatialContextFeature,
)

if TYPE_CHECKING:
    from .project import ProjectContext


def sha256_file(path: Path) -> str:
    """Calculate a file SHA-256 without loading the whole file into memory."""
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _dataset_files(path: Path) -> tuple[Path, ...]:
    if path.suffix.lower() != ".shp":
        return (path,)
    supported_suffixes = {
        ".shp",
        ".shx",
        ".dbf",
        ".prj",
        ".cpg",
        ".qpj",
        ".sbn",
        ".sbx",
    }
    sidecars = {
        candidate
        for candidate in path.parent.iterdir()
        if candidate.is_file()
        and candidate.stem.casefold() == path.stem.casefold()
        and candidate.suffix.lower() in supported_suffixes
    }
    sidecars.add(path)
    return tuple(
        sorted(sidecars, key=lambda candidate: candidate.name.casefold())
    )


def _dataset_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    for asset in _dataset_files(path):
        digest.update(asset.name.encode("utf-8"))
        digest.update(bytes.fromhex(sha256_file(asset)))
    return digest.hexdigest()


def load_seed_candidates(
    path: Path,
    layer: str,
    *,
    source_crs: str,
    target_crs: str,
    reliability_attribute: str | None = None,
    stratify_by: str | None = None,
    attribute_filters: Mapping[str, object] | None = None,
    diagnostics: dict[str, Any] | None = None,
) -> list[Seed]:
    """Load filtered seeds transformed from an explicit source CRS."""
    candidates: list[Seed] = []
    configured_source_crs = CRS.from_user_input(source_crs)
    configured_target_crs = CRS.from_user_input(target_crs)
    filters = normalize_attribute_filters(attribute_filters)
    filtered_feature_count = 0
    valid_geometry_count = 0
    coordinate_fids: dict[tuple[int, int], list[int]] = {}
    coordinate_transformer = (
        Transformer.from_crs(
            configured_source_crs,
            configured_target_crs,
            always_xy=True,
        )
        if configured_source_crs != configured_target_crs
        else None
    )
    with fiona.open(path, layer=layer) as source:
        embedded_crs_value = source.crs_wkt or source.crs
        if embedded_crs_value:
            embedded_crs = CRS.from_user_input(embedded_crs_value)
            if embedded_crs != configured_source_crs:
                raise ValueError(
                    "Configured seed source CRS does not match the dataset: "
                    f"{configured_source_crs.to_string()} != "
                    f"{embedded_crs.to_string()}"
                )
        if (
            reliability_attribute is not None
            and reliability_attribute not in source.schema["properties"]
        ):
            raise ValueError(
                "Seed reliability attribute not found: "
                f"{reliability_attribute}"
            )
        if stratify_by is not None and stratify_by not in source.schema["properties"]:
            raise ValueError(f"Seed stratification attribute not found: {stratify_by}")
        missing_filters = sorted(
            set(filters).difference(source.schema["properties"])
        )
        if missing_filters:
            raise ValueError(
                "Seed filter attributes not found: "
                f"{', '.join(missing_filters)}"
            )
        for feature in source:
            if any(
                not matches_attribute_filter(
                    feature["properties"].get(name),
                    expression,
                )
                for name, expression in filters.items()
            ):
                continue
            filtered_feature_count += 1
            if feature["geometry"] is None:
                continue
            geometry = shape(feature["geometry"])
            if geometry.is_empty or not geometry.is_valid:
                continue
            if coordinate_transformer is not None:
                geometry = transform_geometry(
                    coordinate_transformer.transform,
                    geometry,
                )
                if geometry.is_empty or not geometry.is_valid:
                    continue
            if geometry.geom_type == "Point":
                point = geometry
            elif geometry.geom_type == "MultiPoint" and len(geometry.geoms) > 0:
                point = geometry.geoms[0]
            else:
                continue
            if not math.isfinite(point.x) or not math.isfinite(point.y):
                continue
            source_fid = int(feature.id)
            valid_geometry_count += 1
            reliability: float | None = None
            if reliability_attribute is not None:
                raw_reliability = feature["properties"].get(
                    reliability_attribute
                )
                if raw_reliability is not None:
                    reliability = float(raw_reliability)
                    if (
                        not math.isfinite(reliability)
                        or not 0.0 <= reliability <= 1.0
                    ):
                        raise ValueError(
                            "Seed reliability must be between 0 and 1: "
                            f"FID {source_fid} has {raw_reliability!r}"
                        )
            seed = Seed(
                sample_id=f"seed-{source_fid:06d}",
                source_fid=source_fid,
                point=Point(float(point.x), float(point.y)),
                priority_reliability=reliability,
                selection_stratum=(
                    feature["properties"].get(stratify_by)
                    if stratify_by is not None
                    else None
                ),
            )
            key = (round(point.x * 1000), round(point.y * 1000))
            coordinate_fids.setdefault(key, []).append(source_fid)
            candidates.append(seed)
    if diagnostics is not None:
        diagnostics.update(
            {
                "filtered_feature_count": filtered_feature_count,
                "valid_geometry_count": valid_geometry_count,
                "geometry_duplicate_groups": [
                    {
                        "source_fids": sorted(source_fids),
                    }
                    for source_fids in coordinate_fids.values()
                    if len(source_fids) > 1
                ],
            }
        )
    return sorted(candidates, key=lambda item: item.source_fid)


def stratified_random_select(
    candidates: list[Seed],
    count: int,
    random_seed: int,
) -> list[Seed]:
    """Select a balanced, nested random sequence across source strata."""
    buckets: dict[tuple[str, object], list[Seed]] = {}
    for seed in candidates:
        value = seed.selection_stratum
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError(
                f"Seed stratification value must be finite: FID {seed.source_fid}"
            )
        if value is not None and not isinstance(value, (str, int, float, bool)):
            raise ValueError(
                "Seed stratification values must be scalar: "
                f"FID {seed.source_fid} has {value!r}"
            )
        key = (type(value).__name__, value)
        buckets.setdefault(key, []).append(seed)

    generator = random.Random(random_seed)
    keys = list(buckets)
    generator.shuffle(keys)
    for bucket in buckets.values():
        generator.shuffle(bucket)

    selected: list[Seed] = []
    positions = {key: 0 for key in keys}
    while len(selected) < min(count, len(candidates)):
        progressed = False
        for key in keys:
            position = positions[key]
            bucket = buckets[key]
            if position >= len(bucket):
                continue
            selected.append(bucket[position])
            positions[key] = position + 1
            progressed = True
            if len(selected) >= count:
                break
        if not progressed:
            break
    return selected


def maximin_select(candidates: list[Seed], count: int) -> list[Seed]:
    """Select a nested, spatially dispersed sequence using geometry only."""
    if count < 1:
        return []
    if count >= len(candidates):
        return candidates.copy()

    coordinates = np.asarray(
        [
            (round(seed.point.x * 1000), round(seed.point.y * 1000))
            for seed in candidates
        ],
        dtype=np.int64,
    )
    fids = np.asarray([seed.source_fid for seed in candidates], dtype=np.int64)
    median = np.median(coordinates, axis=0)
    centre_distances = np.sum((coordinates - median) ** 2, axis=1)
    first_candidates = np.flatnonzero(centre_distances == centre_distances.min())
    first = int(first_candidates[np.argmin(fids[first_candidates])])

    selected = [first]
    available = np.ones(len(candidates), dtype=bool)
    available[first] = False
    nearest = np.sum((coordinates - coordinates[first]) ** 2, axis=1)
    while len(selected) < count:
        maximum = nearest[available].max()
        possible = np.flatnonzero(available & (nearest == maximum))
        chosen = int(possible[np.argmin(fids[possible])])
        selected.append(chosen)
        available[chosen] = False
        distances = np.sum((coordinates - coordinates[chosen]) ** 2, axis=1)
        nearest = np.minimum(nearest, distances)
    return [candidates[index] for index in selected]


def select_seeds(
    candidates: list[Seed],
    *,
    count: int | None,
    source_fids: Iterable[int] | None = None,
    fill_requested: bool = False,
    strategy: str = "maximin",
    random_seed: int = 0,
    stratify_by: str | None = None,
) -> list[Seed]:
    """Select all, explicit, spatially dispersed, or seeded-random seeds."""
    requested = list(source_fids or [])
    if not requested:
        if count is None:
            return candidates.copy()
        if strategy == "source_order":
            return candidates[:count]
        if strategy == "maximin":
            return maximin_select(candidates, count)
        if strategy == "random":
            if stratify_by is not None:
                return stratified_random_select(candidates, count, random_seed)
            shuffled = candidates.copy()
            random.Random(random_seed).shuffle(shuffled)
            return shuffled[:count]
        raise ValueError(f"Unsupported selection strategy: {strategy}")
    by_fid = {seed.source_fid: seed for seed in candidates}
    missing = [fid for fid in requested if fid not in by_fid]
    if missing:
        raise ValueError(f"Source FIDs not found or have null geometry: {missing}")
    limit = len(requested) if count is None else count
    selected = [by_fid[fid] for fid in requested[:limit]]
    if count is None or not fill_requested or len(selected) >= count:
        return selected
    selected_fids = {seed.source_fid for seed in selected}
    remaining = [
        seed for seed in candidates if seed.source_fid not in selected_fids
    ]
    return [
        *selected,
        *maximin_select(remaining, count - len(selected)),
    ]


def _http_session(
    *,
    retry_total: int = 3,
    backoff_factor: float = 1.0,
) -> requests.Session:
    if (
        isinstance(retry_total, bool)
        or not isinstance(retry_total, int)
        or retry_total < 0
    ):
        raise ValueError("HTTP retry_total must be a non-negative integer")
    if not math.isfinite(backoff_factor) or backoff_factor < 0:
        raise ValueError("HTTP retry backoff_factor cannot be negative")
    retry = Retry(
        total=retry_total,
        backoff_factor=backoff_factor,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=("GET",),
    )
    session = requests.Session()
    session.mount("https://", HTTPAdapter(max_retries=retry))
    session.headers["User-Agent"] = "salabret/0.1"
    return session


def _wfs_endpoint(value: str) -> tuple[str, dict[str, str]]:
    parsed = urlsplit(value)
    controlled = {
        "service",
        "request",
        "version",
        "typenames",
        "typename",
        "outputformat",
        "srsname",
        "bbox",
    }
    preserved = {
        key: item
        for key, item in parse_qsl(parsed.query, keep_blank_values=True)
        if key.lower() not in controlled
    }
    endpoint = urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", ""))
    return endpoint, preserved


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


def _redacted_request_descriptor(
    endpoint: str,
    params: Mapping[str, str],
) -> dict[str, object]:
    secret_fragments = ("token", "key", "secret", "password", "signature")
    return {
        "service_url": endpoint,
        "params": {
            key: (
                "<redacted>"
                if any(fragment in key.lower() for fragment in secret_fragments)
                else value
            )
            for key, value in params.items()
        },
    }


def _geojson_features(
    data: object,
    source_name: str,
) -> list[Mapping[str, Any]]:
    if not isinstance(data, Mapping):
        raise ValueError(
            f"{source_name} response is not a GeoJSON FeatureCollection"
        )
    if data.get("type") != "FeatureCollection":
        raise ValueError(
            f"{source_name} response is not a GeoJSON FeatureCollection"
        )
    features = data.get("features")
    if not isinstance(features, list) or any(
        not isinstance(feature, Mapping) for feature in features
    ):
        raise ValueError(
            f"{source_name} response is not a GeoJSON FeatureCollection"
        )
    return features


def _remove_cache_pair(cache_path: Path, descriptor_path: Path) -> None:
    cache_path.unlink(missing_ok=True)
    descriptor_path.unlink(missing_ok=True)


def _publish_cache_pair(
    cache_path: Path,
    cache_content: bytes,
    descriptor_path: Path,
    descriptor_content: bytes,
) -> None:
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    temporary_cache = cache_path.with_name(f"{cache_path.name}.part")
    temporary_descriptor = descriptor_path.with_name(
        f"{descriptor_path.name}.part"
    )
    try:
        temporary_cache.write_bytes(cache_content)
        temporary_descriptor.write_bytes(descriptor_content)
        temporary_cache.replace(cache_path)
        temporary_descriptor.replace(descriptor_path)
    finally:
        temporary_cache.unlink(missing_ok=True)
        temporary_descriptor.unlink(missing_ok=True)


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
            response = _http_session().get(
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


def aligned_context_bounds(point: Point, size_m: float, resolution_m: float) -> tuple[float, ...]:
    """Build a square context aligned to the requested raster resolution."""
    pixels = round(size_m / resolution_m)
    exact_size = pixels * resolution_m
    minx = math.floor((point.x - exact_size / 2) / resolution_m) * resolution_m
    miny = math.floor((point.y - exact_size / 2) / resolution_m) * resolution_m
    return minx, miny, minx + exact_size, miny + exact_size


def adaptive_context_bounds(
    seed: Seed,
    imagery_config: Mapping[str, Any],
    parcel: Parcel | None,
    parcel_config: Mapping[str, Any],
    *,
    additional_seeds: Iterable[Seed] = (),
    additional_geometries: Iterable[BaseGeometry] = (),
) -> tuple[float, float, float, float]:
    """Cover the minimum seed context and complete parcel/building extents."""
    resolution = float(imagery_config["resolution_m"])
    seed_bounds = [
        aligned_context_bounds(
            source_seed.point,
            float(imagery_config["context_size_m"]),
            resolution,
        )
        for source_seed in (seed, *additional_seeds)
    ]
    minimum_bounds = (
        min(bounds[0] for bounds in seed_bounds),
        min(bounds[1] for bounds in seed_bounds),
        max(bounds[2] for bounds in seed_bounds),
        max(bounds[3] for bounds in seed_bounds),
    )
    extent_geometries = [
        geometry
        for geometry in (
            *([parcel.geometry] if parcel is not None else []),
            *additional_geometries,
        )
        if not geometry.is_empty
    ]
    if not extent_geometries:
        return minimum_bounds

    margin = float(parcel_config.get("context_margin_m", 0))
    if not math.isfinite(margin) or margin < 0:
        raise ValueError("Cadastral parcel context_margin_m cannot be negative")
    extent = unary_union(extent_geometries)
    extent_bounds = extent.buffer(margin).bounds
    combined = (
        min(minimum_bounds[0], extent_bounds[0]),
        min(minimum_bounds[1], extent_bounds[1]),
        max(minimum_bounds[2], extent_bounds[2]),
        max(minimum_bounds[3], extent_bounds[3]),
    )
    bounds = (
        math.floor(combined[0] / resolution) * resolution,
        math.floor(combined[1] / resolution) * resolution,
        math.ceil(combined[2] / resolution) * resolution,
        math.ceil(combined[3] / resolution) * resolution,
    )
    grid = RasterGrid.from_bounds(
        bounds,
        crs=str(imagery_config["crs"]),
        resolution=resolution,
    )
    max_width = int(parcel_config.get("max_context_width_px", 4096))
    max_height = int(parcel_config.get("max_context_height_px", 4096))
    if max_width <= 0 or max_height <= 0:
        raise ValueError("Cadastral parcel context pixel limits must be positive")
    if grid.width > max_width or grid.height > max_height:
        extent_id = parcel.parcel_id if parcel is not None else "building"
        raise ValueError(
            f"Analysis extent {extent_id} requires a "
            f"{grid.width} x {grid.height} px context, above the configured "
            f"limit of {max_width} x {max_height} px; the extent was not clipped"
        )
    return bounds


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _gml_ring(element: ElementTree.Element) -> list[tuple[float, float]]:
    pos_list = next(
        (
            candidate
            for candidate in element.iter()
            if _local_name(candidate.tag) == "posList" and candidate.text
        ),
        None,
    )
    coordinates: list[tuple[float, float]] = []
    if pos_list is not None:
        values = [float(value) for value in pos_list.text.split()]
        dimension = int(pos_list.attrib.get("srsDimension", 2))
        if dimension < 2 or len(values) % dimension:
            raise ValueError("Invalid GML posList in cadastral parcel response")
        coordinates = [
            (values[index], values[index + 1])
            for index in range(0, len(values), dimension)
        ]
    else:
        positions = [
            candidate.text
            for candidate in element.iter()
            if _local_name(candidate.tag) == "pos" and candidate.text
        ]
        for position in positions:
            values = [float(value) for value in position.split()]
            if len(values) < 2:
                raise ValueError("Invalid GML position in cadastral parcel response")
            coordinates.append((values[0], values[1]))
    if coordinates and coordinates[0] != coordinates[-1]:
        coordinates.append(coordinates[0])
    return coordinates


def _polygonal_geometry(geometry: BaseGeometry) -> BaseGeometry:
    valid = make_valid(geometry)
    if valid.geom_type in {"Polygon", "MultiPolygon"}:
        return valid
    polygons = [
        part
        for part in getattr(valid, "geoms", ())
        if part.geom_type in {"Polygon", "MultiPolygon"}
    ]
    return unary_union(polygons) if polygons else Polygon()


def _parse_cadastral_parcels(
    content: bytes,
    seed: Seed,
    config: Mapping[str, Any],
) -> list[Parcel]:
    try:
        root = ElementTree.fromstring(content)
    except ElementTree.ParseError as error:
        raise ValueError("Cadastre WFS returned invalid XML") from error
    exception = next(
        (
            element.text.strip()
            for element in root.iter()
            if _local_name(element.tag)
            in {"Exception", "ExceptionText", "ServiceException"}
            and element.text
            and element.text.strip()
        ),
        None,
    )
    if exception:
        raise RuntimeError(f"Cadastre WFS error: {exception}")
    if _local_name(root.tag) != "FeatureCollection":
        raise ValueError("Cadastre WFS response is not a FeatureCollection")

    spatial_predicate = str(config.get("spatial_predicate", "covered_by")).lower()
    if spatial_predicate not in _SPATIAL_PREDICATES:
        raise ValueError(f"Unsupported cadastral predicate: {spatial_predicate}")
    parcels: list[Parcel] = []
    for index, feature in enumerate(root.iter()):
        if _local_name(feature.tag) != "CadastralParcel":
            continue
        polygons: list[BaseGeometry] = []
        for polygon_element in feature.iter():
            if _local_name(polygon_element.tag) not in {"Polygon", "PolygonPatch"}:
                continue
            exterior_element = next(
                (
                    element
                    for element in polygon_element
                    if _local_name(element.tag) == "exterior"
                ),
                None,
            )
            if exterior_element is None:
                continue
            exterior = _gml_ring(exterior_element)
            interiors = [
                _gml_ring(element)
                for element in polygon_element
                if _local_name(element.tag) == "interior"
            ]
            if len(exterior) >= 4:
                polygons.append(
                    Polygon(exterior, [ring for ring in interiors if len(ring) >= 4])
                )
        if not polygons:
            continue
        geometry = _polygonal_geometry(unary_union(polygons))
        if geometry.is_empty:
            continue
        properties = {
            _local_name(element.tag): element.text.strip()
            for element in feature.iter()
            if element.text and not list(element) and element.text.strip()
        }
        identifier = str(
            properties.get("nationalCadastralReference")
            or properties.get("localId")
            or feature.attrib.get("{http://www.opengis.net/gml/3.2}id")
            or index
        )
        parcels.append(
            Parcel(
                parcel_id=identifier,
                geometry=geometry,
                contains_seed=_matches_spatial_predicate(
                    seed.point, geometry, spatial_predicate
                ),
                properties={
                    "national_cadastral_reference": properties.get(
                        "nationalCadastralReference"
                    ),
                    "label": properties.get("label"),
                    "attribution": config.get(
                        "attribution", "Dirección General del Catastro"
                    ),
                    "license": config.get("license", "CC-BY-4.0"),
                },
            )
        )
    return parcels


def _select_cadastral_parcel(
    candidates: Iterable[Parcel],
    seed: Seed,
    query_buffer: float,
    *,
    require_match: bool = False,
) -> Parcel | None:
    ordered = sorted(
        candidates,
        key=lambda parcel: (
            not parcel.contains_seed,
            seed.point.distance(parcel.geometry),
            parcel.geometry.area,
            parcel.parcel_id,
        ),
    )
    if not ordered:
        return None
    selected = ordered[0]
    if require_match and not selected.contains_seed:
        return None
    if (
        not selected.contains_seed
        and seed.point.distance(selected.geometry) > query_buffer
    ):
        return None
    return selected


@dataclass(frozen=True)
class _CadastralWfsResponse:
    content: bytes
    response_request: dict[str, Any]
    source_sample_id: str
    response_sha256: str
    retrieved_at: str | None


class _CadastralParcelReuseIndex:
    """Map validated WFS parcel responses to every selected seed they cover."""

    def __init__(
        self,
        seeds: Iterable[Seed],
        parcel_config: Mapping[str, Any],
    ) -> None:
        self.seeds = tuple(seeds)
        self.parcel_config = parcel_config
        self.tree = STRtree([seed.point for seed in self.seeds])
        self.responses_by_seed: dict[str, list[_CadastralWfsResponse]] = {}
        self.registered_responses: set[tuple[str, str]] = set()
        self.registered_seed_responses: set[tuple[str, str, str]] = set()
        self.network_requests = 0
        self.exact_cache_hits = 0
        self.spatial_reuse_hits = 0

    def register(self, response: _CadastralWfsResponse) -> None:
        """Index one validated response for all selected seeds inside its parcels."""
        request_key = json.dumps(
            response.response_request,
            sort_keys=True,
            separators=(",", ":"),
        )
        response_key = (response.response_sha256, request_key)
        if response_key in self.registered_responses:
            return
        self.registered_responses.add(response_key)
        source_seed = next(
            (
                seed
                for seed in self.seeds
                if seed.sample_id == response.source_sample_id
            ),
            self.seeds[0],
        )
        parcels = _parse_cadastral_parcels(
            response.content,
            source_seed,
            self.parcel_config,
        )
        predicate = str(
            self.parcel_config.get("spatial_predicate", "covered_by")
        ).lower()
        for parcel in parcels:
            for raw_index in self.tree.query(parcel.geometry):
                seed = self.seeds[int(raw_index)]
                if not _matches_spatial_predicate(
                    seed.point,
                    parcel.geometry,
                    predicate,
                ):
                    continue
                seed_response_key = (
                    seed.sample_id,
                    response.response_sha256,
                    request_key,
                )
                if seed_response_key in self.registered_seed_responses:
                    continue
                self.registered_seed_responses.add(seed_response_key)
                self.responses_by_seed.setdefault(seed.sample_id, []).append(
                    response
                )

    def containing_response(
        self,
        seed: Seed,
    ) -> tuple[_CadastralWfsResponse, Parcel] | None:
        """Return the best known response containing one selected seed."""
        matches: list[tuple[Parcel, _CadastralWfsResponse]] = []
        for response in self.responses_by_seed.get(seed.sample_id, []):
            for parcel in _parse_cadastral_parcels(
                response.content,
                seed,
                self.parcel_config,
            ):
                if parcel.contains_seed:
                    matches.append((parcel, response))
        if not matches:
            return None
        parcel, response = min(
            matches,
            key=lambda item: (
                seed.point.distance(item[0].geometry),
                item[0].geometry.area,
                item[0].parcel_id,
                item[1].response_sha256,
            ),
        )
        return response, parcel

    def manifest(self) -> dict[str, int]:
        """Return WFS lookup counters suitable for the run manifest."""
        return {
            "network_requests": self.network_requests,
            "exact_cache_hits": self.exact_cache_hits,
            "spatial_reuse_hits": self.spatial_reuse_hits,
            "validated_responses": len(self.registered_responses),
        }


def _cadastral_cache_metadata(
    value: object,
) -> tuple[dict[str, Any], _CadastralWfsResponse] | None:
    if not isinstance(value, Mapping):
        return None
    if value.get("schema_version") != 2:
        request = dict(value)
        return request, _CadastralWfsResponse(
            content=b"",
            response_request=request,
            source_sample_id="",
            response_sha256="",
            retrieved_at=None,
        )
    lookup_request = value.get("lookup_request")
    response_request = value.get("response_request")
    source_sample_id = value.get("response_source_sample_id")
    response_sha256 = value.get("response_sha256")
    retrieved_at = value.get("retrieved_at")
    if (
        not isinstance(lookup_request, Mapping)
        or not isinstance(response_request, Mapping)
        or not isinstance(source_sample_id, str)
        or not source_sample_id
        or not isinstance(response_sha256, str)
        or len(response_sha256) != 64
        or (retrieved_at is not None and not isinstance(retrieved_at, str))
    ):
        return None
    return dict(lookup_request), _CadastralWfsResponse(
        content=b"",
        response_request=dict(response_request),
        source_sample_id=source_sample_id,
        response_sha256=response_sha256,
        retrieved_at=retrieved_at,
    )


def _publish_cadastral_cache(
    cache_path: Path,
    request_path: Path,
    content: bytes,
    *,
    lookup_request: Mapping[str, Any],
    response: _CadastralWfsResponse,
    cache_origin: str,
) -> None:
    metadata = {
        "schema_version": 2,
        "lookup_request": dict(lookup_request),
        "response_request": response.response_request,
        "response_source_sample_id": response.source_sample_id,
        "cache_origin": cache_origin,
        "response_sha256": response.response_sha256,
        "retrieved_at": response.retrieved_at,
    }
    _publish_cache_pair(
        cache_path,
        content,
        request_path,
        json.dumps(metadata, ensure_ascii=False, indent=2).encode("utf-8"),
    )


def _load_local_cadastral_parcel(
    seed: Seed,
    parcel_config: Mapping[str, Any],
    target_crs: str,
    query_buffer: float,
) -> Parcel | None:
    path = Path(str(parcel_config["path"]))
    layer = parcel_config.get("layer")
    id_attribute = str(parcel_config.get("id_attribute", "parcel_id"))
    spatial_predicate = str(
        parcel_config.get("spatial_predicate", "covered_by")
    ).lower()
    if spatial_predicate not in _SPATIAL_PREDICATES:
        raise ValueError(f"Unsupported cadastral predicate: {spatial_predicate}")
    candidates: list[Parcel] = []
    with fiona.open(path, layer=str(layer) if layer is not None else None) as source:
        if id_attribute not in source.schema["properties"]:
            raise ValueError(
                f"Local cadastral ID attribute not found: {id_attribute}"
            )
        source_crs_value = source.crs_wkt or source.crs
        if not source_crs_value:
            raise ValueError(f"Local cadastral source has no CRS: {path}")
        source_crs = CRS.from_user_input(source_crs_value)
        target = CRS.from_user_input(target_crs)
        to_source = (
            Transformer.from_crs(target, source_crs, always_xy=True)
            if target != source_crs
            else None
        )
        to_target = (
            Transformer.from_crs(source_crs, target, always_xy=True)
            if target != source_crs
            else None
        )
        query_geometry = seed.point.buffer(query_buffer)
        if to_source is not None:
            query_geometry = transform_geometry(
                to_source.transform,
                query_geometry,
            )
        for feature in source.filter(bbox=query_geometry.bounds):
            if feature["geometry"] is None:
                continue
            geometry = shape(feature["geometry"])
            if to_target is not None:
                geometry = transform_geometry(to_target.transform, geometry)
            geometry = _polygonal_geometry(geometry)
            if geometry.is_empty:
                continue
            properties = dict(feature["properties"])
            identifier = properties.get(id_attribute)
            if identifier is None or not str(identifier).strip():
                raise ValueError(
                    f"Local cadastral ID cannot be blank: {id_attribute}"
                )
            candidates.append(
                Parcel(
                    parcel_id=str(identifier),
                    geometry=geometry,
                    contains_seed=_matches_spatial_predicate(
                        seed.point, geometry, spatial_predicate
                    ),
                    properties={
                        id_attribute: identifier,
                        "attribution": parcel_config.get(
                            "attribution", "Local cadastral snapshot"
                        ),
                        "license": parcel_config.get("license"),
                    },
                )
            )
    return _select_cadastral_parcel(
        candidates,
        seed,
        query_buffer,
        require_match="spatial_predicate" in parcel_config,
    )


def fetch_cadastral_parcel(
    seed: Seed,
    parcel_config: Mapping[str, Any],
    sample_dir: Path,
    target_crs: str,
    *,
    overwrite: bool = False,
    reuse_index: _CadastralParcelReuseIndex | None = None,
) -> Parcel | None:
    """Fetch and select the cadastral parcel containing one search seed."""
    enabled = parcel_config.get("enabled", False)
    if not isinstance(enabled, bool):
        raise ValueError("Cadastral parcel acquisition enabled must be a boolean")
    if not enabled:
        return None
    target = CRS.from_user_input(target_crs)
    epsg = target.to_epsg()
    if not target.is_projected or epsg is None:
        raise ValueError("Cadastral parcels require a projected EPSG target CRS")
    query_buffer = float(parcel_config.get("query_buffer_m", 5))
    if not math.isfinite(query_buffer) or query_buffer <= 0:
        raise ValueError("Cadastral parcel query_buffer_m must be positive")
    if parcel_config.get("path") is not None:
        return _load_local_cadastral_parcel(
            seed,
            parcel_config,
            target_crs,
            query_buffer,
        )
    service_url = parcel_config.get("service_url")
    if not isinstance(service_url, str) or not service_url.strip():
        raise ValueError("Cadastral parcel service_url must be a non-empty string")
    type_name = str(parcel_config.get("type_name", "cp:CadastralParcel"))
    srs_name = f"EPSG::{epsg}"
    params = {
        "service": "WFS",
        "version": "2.0.0",
        "request": "GetFeature",
        "typeNames": type_name,
        "srsName": srs_name,
        "bbox": ",".join(
            str(value)
            for value in (
                seed.point.x - query_buffer,
                seed.point.y - query_buffer,
                seed.point.x + query_buffer,
                seed.point.y + query_buffer,
            )
        ),
    }
    request_descriptor = {"service_url": service_url, "params": params}
    sample_dir.mkdir(parents=True, exist_ok=True)
    cache_path = sample_dir / "parcel-wfs.gml"
    request_path = sample_dir / "parcel-wfs-request.json"
    try:
        cached_metadata = (
            json.loads(request_path.read_text(encoding="utf-8"))
            if request_path.exists()
            else None
        )
    except (OSError, UnicodeError, json.JSONDecodeError):
        cached_metadata = None
        _remove_cache_pair(cache_path, request_path)
    parsed_metadata = _cadastral_cache_metadata(cached_metadata)
    candidates: list[Parcel] | None = None
    if (
        cache_path.exists()
        and parsed_metadata is not None
        and parsed_metadata[0] == request_descriptor
        and not overwrite
    ):
        try:
            content = cache_path.read_bytes()
            cached_response = parsed_metadata[1]
            content_sha256 = hashlib.sha256(content).hexdigest()
            if (
                cached_response.response_sha256
                and cached_response.response_sha256 != content_sha256
            ):
                raise ValueError("Cadastral parcel cache checksum is invalid")
            cached_response = _CadastralWfsResponse(
                content=content,
                response_request=cached_response.response_request,
                source_sample_id=(
                    cached_response.source_sample_id or seed.sample_id
                ),
                response_sha256=content_sha256,
                retrieved_at=cached_response.retrieved_at,
            )
            candidates = _parse_cadastral_parcels(content, seed, parcel_config)
            if reuse_index is not None:
                reuse_index.exact_cache_hits += 1
                reuse_index.register(cached_response)
        except (OSError, RuntimeError, ValueError):
            _remove_cache_pair(cache_path, request_path)
            candidates = None
    if candidates is None and reuse_index is not None:
        reused = reuse_index.containing_response(seed)
        if reused is not None:
            response, parcel = reused
            _publish_cadastral_cache(
                cache_path,
                request_path,
                response.content,
                lookup_request=request_descriptor,
                response=response,
                cache_origin="spatial_reuse",
            )
            reuse_index.spatial_reuse_hits += 1
            return parcel
    if candidates is None:
        request_interval = float(parcel_config.get("request_interval_s", 0))
        if not math.isfinite(request_interval) or request_interval < 0:
            raise ValueError(
                "Cadastral parcel request_interval_s cannot be negative"
            )
        if request_interval:
            time.sleep(request_interval)
        retry_total = parcel_config.get("retry_total", 3)
        if isinstance(retry_total, bool) or not isinstance(retry_total, int):
            raise ValueError("Cadastral parcel retry_total must be an integer")
        retry_backoff = float(parcel_config.get("retry_backoff_factor_s", 1.0))
        response = _http_session(
            retry_total=retry_total,
            backoff_factor=retry_backoff,
        ).get(
            service_url,
            params=params,
            timeout=float(parcel_config.get("timeout_s", 60)),
        )
        response.raise_for_status()
        content = response.content
        candidates = _parse_cadastral_parcels(content, seed, parcel_config)
        cached_response = _CadastralWfsResponse(
            content=content,
            response_request=request_descriptor,
            source_sample_id=seed.sample_id,
            response_sha256=hashlib.sha256(content).hexdigest(),
            retrieved_at=datetime.now(timezone.utc).isoformat(),
        )
        _publish_cadastral_cache(
            cache_path,
            request_path,
            content,
            lookup_request=request_descriptor,
            response=cached_response,
            cache_origin="network",
        )
        if reuse_index is not None:
            reuse_index.network_requests += 1
            reuse_index.register(cached_response)

    return _select_cadastral_parcel(
        candidates,
        seed,
        query_buffer,
        require_match="spatial_predicate" in parcel_config,
    )


def fetch_context_ortho(
    seed: Seed,
    imagery_config: dict[str, Any],
    sample_dir: Path,
    *,
    overwrite: bool = False,
    base_dir: Path | None = None,
    source: ImagerySource | None = None,
    normalized_config: dict[str, Any] | None = None,
    refresh_source: bool = True,
    bounds: tuple[float, float, float, float] | None = None,
) -> tuple[Path, dict[str, Any]]:
    """Materialize one native-resolution context from configured imagery."""
    sample_dir.mkdir(parents=True, exist_ok=True)
    output_path = sample_dir / "context.tif"
    metadata_path = sample_dir / "context.yaml"
    normalized = normalized_config or normalize_imagery_config(imagery_config)
    minimum_coverage = float(normalized["minimum_coverage"])
    resolution = float(normalized["resolution_m"])
    target_bounds = bounds or aligned_context_bounds(
        seed.point, float(normalized["context_size_m"]), resolution
    )
    grid = RasterGrid.from_bounds(
        target_bounds,
        crs=normalized["crs"],
        resolution=resolution,
    )
    legacy_expected = {
        "service_url": (
            redact_url(str(normalized["service_url"]))
            if normalized.get("service_url") is not None
            else None
        ),
        "layer": normalized.get("layer"),
        "crs": grid.crs.to_string(),
        "resolution_m": resolution,
        "bounds": list(grid.bounds),
        "width": grid.width,
        "height": grid.height,
    }
    if (
        "sources" not in imagery_config
        and output_path.exists()
        and metadata_path.exists()
        and not overwrite
    ):
        with metadata_path.open(encoding="utf-8") as stream:
            stored = yaml.safe_load(stream) or {}
        if all(
            stored.get(key) == value
            for key, value in legacy_expected.items()
        ):
            _validate_context(output_path, legacy_expected)
            coverage_fraction = _context_coverage(output_path)
            if coverage_fraction < minimum_coverage:
                raise RuntimeError(
                    "Insufficient imagery coverage: "
                    f"{coverage_fraction:.6f} is below the configured minimum "
                    f"of {minimum_coverage:.6f}"
                )
            return output_path, stored

    imagery_source = source
    if imagery_source is None:
        imagery_source = build_imagery_source(
            normalized,
            base_dir=base_dir or project_path("."),
        )
        refresh_source = False
    provenance = {
        key: normalized[key]
        for key in (
            "provider",
            "product",
            "year",
            "attribution",
            "license",
            "published_at",
            "terms_url",
        )
        if key in normalized
    }
    if "sources" not in imagery_config:
        provenance.update(
            {
                "service_url": redact_url(str(normalized["service_url"])),
                "layer": normalized["layer"],
            }
        )
    return materialize_context(
        imagery_source,
        grid,
        output_path,
        metadata_path,
        overwrite=overwrite,
        metadata=provenance,
        minimum_coverage=minimum_coverage,
        refresh_source=refresh_source,
    )


def _validate_context(path: Path, expected: dict[str, Any]) -> None:
    with rasterio.open(path) as dataset:
        if dataset.width != expected["width"] or dataset.height != expected["height"]:
            raise ValueError(f"Unexpected raster dimensions in {path}")
        if dataset.count < 3:
            raise ValueError(f"Expected RGB imagery in {path}")
        if dataset.crs is None or dataset.crs.to_string() != expected["crs"]:
            raise ValueError(f"Unexpected or missing CRS in {path}: {dataset.crs}")
        if not np.isclose(abs(dataset.transform.a), expected["resolution_m"]):
            raise ValueError(f"Unexpected raster resolution in {path}")


def _context_coverage(path: Path) -> float:
    with rasterio.open(path) as dataset:
        valid_pixels = int(np.count_nonzero(dataset.dataset_mask()))
        return valid_pixels / (dataset.width * dataset.height)


def fetch_candidate_buildings(
    seed: Seed,
    context_bounds: tuple[float, float, float, float],
    building_config: dict[str, Any],
    sample_dir: Path,
    target_crs: str,
    *,
    seeds: Iterable[Seed] | None = None,
    overwrite: bool = False,
) -> list[Building]:
    """Query building polygons and rank them against all represented seeds."""
    enabled = building_config.get("enabled", False)
    if not isinstance(enabled, bool):
        raise ValueError("Building acquisition enabled must be a boolean")
    if not enabled:
        return []
    sample_dir.mkdir(parents=True, exist_ok=True)
    cache_path = sample_dir / "buildings-api.json"
    request_path = sample_dir / "buildings-api-request.json"
    radius = float(building_config.get("search_radius_m", 50))
    if not math.isfinite(radius) or radius < 0:
        raise ValueError("Building search_radius_m cannot be negative")
    source_seeds = tuple(seeds or (seed,))
    seed_minx = min(item.point.x for item in source_seeds)
    seed_miny = min(item.point.y for item in source_seeds)
    seed_maxx = max(item.point.x for item in source_seeds)
    seed_maxy = max(item.point.y for item in source_seeds)
    query_bounds = (
        max(context_bounds[0], seed_minx - radius),
        max(context_bounds[1], seed_miny - radius),
        min(context_bounds[2], seed_maxx + radius),
        min(context_bounds[3], seed_maxy + radius),
    )
    to_wgs84 = Transformer.from_crs(target_crs, "EPSG:4326", always_xy=True)
    west, south = to_wgs84.transform(query_bounds[0], query_bounds[1])
    east, north = to_wgs84.transform(query_bounds[2], query_bounds[3])
    params = {
        "bbox": f"{west},{south},{east},{north}",
        "filter": building_config.get("filter", "tipus='edi'"),
        "filter-lang": "cql2-text",
        "f": "json",
        "limit": 1000,
    }
    request_descriptor = {
        "collection_url": building_config["collection_url"],
        "params": params,
    }
    to_target = Transformer.from_crs("EPSG:4326", target_crs, always_xy=True)
    context = box(*context_bounds)

    def parse_buildings(value: object) -> list[Building]:
        raw_features = _geojson_features(value, "Building API")
        parsed: list[Building] = []
        for index, feature in enumerate(raw_features):
            geometry = transform_geometry(
                to_target.transform,
                shape(feature["geometry"]),
            )
            if (
                geometry.is_empty
                or not geometry.is_valid
                or not geometry.intersects(context)
            ):
                continue
            distance = min(
                float(source_seed.point.distance(geometry))
                for source_seed in source_seeds
            )
            if distance > radius:
                continue
            properties = feature.get("properties") or {}
            if not isinstance(properties, Mapping):
                raise ValueError(
                    "Building API feature properties must be an object"
                )
            identifier = properties.get("id") or feature.get("id") or index
            parsed.append(
                Building(
                    building_id=f"icgc-{identifier}",
                    geometry=geometry,
                    distance_m=distance,
                    contains_seed=any(
                        geometry.covers(source_seed.point)
                        for source_seed in source_seeds
                    ),
                    properties={
                        "tipus": properties.get("tipus"),
                        "estat": properties.get("estat"),
                        "altura": properties.get("altura"),
                    },
                )
            )
        parsed.sort(
            key=lambda item: (
                not item.contains_seed,
                item.distance_m,
                item.geometry.area,
                item.building_id,
            )
        )
        return parsed

    try:
        cached_request = (
            json.loads(request_path.read_text(encoding="utf-8"))
            if request_path.exists()
            else None
        )
    except (OSError, UnicodeError, json.JSONDecodeError):
        cached_request = None
        _remove_cache_pair(cache_path, request_path)
    data: object | None = None
    candidates: list[Building] | None = None
    if cache_path.exists() and cached_request == request_descriptor and not overwrite:
        try:
            data = json.loads(cache_path.read_text(encoding="utf-8"))
            candidates = parse_buildings(data)
        except Exception:
            _remove_cache_pair(cache_path, request_path)
            data = None
    if candidates is None:
        response = _http_session().get(
            building_config["collection_url"],
            params=params,
            timeout=float(building_config.get("timeout_s", 60)),
        )
        response.raise_for_status()
        data = response.json()
        candidates = parse_buildings(data)
        _publish_cache_pair(
            cache_path,
            json.dumps(data, ensure_ascii=False).encode("utf-8"),
            request_path,
            json.dumps(
                request_descriptor,
                ensure_ascii=False,
                indent=2,
            ).encode("utf-8"),
        )
    return candidates[: int(building_config.get("max_candidates", 3))]


def _grid_offsets(total_px: int, tile_px: int, overlap_px: int) -> list[int]:
    """Return edge-anchored offsets whose windows cover an entire dimension."""
    tile_px = min(tile_px, total_px)
    if tile_px == total_px:
        return [0]
    stride = tile_px - overlap_px
    if stride <= 0:
        raise ValueError("Chip overlap must be smaller than chip size")
    final_offset = total_px - tile_px
    offsets = list(range(0, final_offset + 1, stride))
    if offsets[-1] != final_offset:
        offsets.append(final_offset)
    return offsets


def create_context_chips(
    sample: Seed,
    context_path: Path,
    chip_config: dict[str, Any],
    sample_dir: Path,
    *,
    sample_id: str | None = None,
    model_name: str | None = None,
    overwrite: bool = False,
) -> list[Chip]:
    """Tile the complete context with overlapping native-resolution chips."""
    if chip_config.get("strategy", "regular_grid") != "regular_grid":
        raise ValueError(f"Unsupported chip strategy: {chip_config['strategy']}")
    size_m = float(chip_config["size_m"])
    overlap_m = float(chip_config.get("overlap_m", 0))
    if size_m <= 0 or overlap_m < 0 or overlap_m >= size_m:
        raise ValueError("Chip size must be positive and overlap must be in [0, size)")

    chips_dir = (
        sample_dir / "crops" / model_name
        if model_name is not None
        else sample_dir / "chips"
    )
    chips_dir.mkdir(parents=True, exist_ok=True)
    chips: list[Chip] = []
    with rasterio.open(context_path) as source:
        resolution_x = abs(float(source.transform.a))
        resolution_y = abs(float(source.transform.e))
        tile_width = min(source.width, max(1, round(size_m / resolution_x)))
        tile_height = min(source.height, max(1, round(size_m / resolution_y)))
        overlap_width = round(overlap_m / resolution_x)
        overlap_height = round(overlap_m / resolution_y)
        column_offsets = _grid_offsets(source.width, tile_width, overlap_width)
        row_offsets = _grid_offsets(source.height, tile_height, overlap_height)

        for row_index, row_offset in enumerate(row_offsets, start=1):
            for column_index, column_offset in enumerate(column_offsets, start=1):
                chip_id = (
                    f"{model_name}-r{row_index:02d}-c{column_index:02d}"
                    if model_name is not None
                    else f"chip-r{row_index:02d}-c{column_index:02d}"
                )
                output_path = chips_dir / f"{chip_id}.tif"
                window = Window(
                    column_offset,
                    row_offset,
                    tile_width,
                    tile_height,
                )
                transform = source.window_transform(window)
                needs_write = overwrite or not output_path.exists()
                if not needs_write:
                    with rasterio.open(output_path) as existing:
                        needs_write = (
                            existing.width != tile_width
                            or existing.height != tile_height
                            or existing.transform != transform
                            or existing.crs != source.crs
                        )
                if needs_write:
                    data = source.read(window=window)
                    profile = source.profile.copy()
                    profile.update(
                        width=tile_width,
                        height=tile_height,
                        transform=transform,
                        compress="deflate",
                        predictor=2,
                    )
                    with rasterio.open(output_path, "w", **profile) as destination:
                        destination.write(data)
                west, south, east, north = array_bounds(
                    tile_height,
                    tile_width,
                    transform,
                )
                chips.append(
                    Chip(
                        chip_id=chip_id,
                        sample_id=sample_id or sample.sample_id,
                        building_id="context-grid",
                        path=output_path,
                        geometry=box(west, south, east, north),
                        transform=transform,
                        width=tile_width,
                        height=tile_height,
                        model_name=model_name,
                    )
                )
    return chips


@dataclass(frozen=True)
class _SeedResolution:
    seed: Seed
    parcel: Parcel | None
    fallback_buildings: tuple[Building, ...]


@dataclass(frozen=True)
class _AnalysisGroup:
    analysis_id: str
    grouping_type: str
    grouping_id: str
    seeds: tuple[Seed, ...]
    parcel: Parcel | None
    context_parcels: tuple[Parcel, ...]
    fallback_building: Building | None


@dataclass(frozen=True)
class _AnalysisPreparation:
    group: _AnalysisGroup
    sample_dir: Path
    buildings: tuple[Building, ...]
    spatial_features: tuple[SpatialContextFeature, ...]
    context_bounds: tuple[float, float, float, float]


def _stable_analysis_id(grouping_type: str, grouping_id: str) -> str:
    if grouping_type == "seed":
        return grouping_id
    digest = hashlib.sha256(grouping_id.encode("utf-8")).hexdigest()[:16]
    return f"{grouping_type}-{digest}"


def _analysis_groups(
    resolutions: Iterable[_SeedResolution],
) -> list[_AnalysisGroup]:
    grouped: dict[tuple[str, str], list[_SeedResolution]] = {}
    for resolution in resolutions:
        containing_building = next(
            (
                building
                for building in resolution.fallback_buildings
                if building.contains_seed
            ),
            None,
        )
        if resolution.parcel is not None and resolution.parcel.contains_seed:
            key = ("parcel", resolution.parcel.parcel_id)
        elif containing_building is not None:
            key = ("building", containing_building.building_id)
        else:
            key = ("seed", resolution.seed.sample_id)
        grouped.setdefault(key, []).append(resolution)

    analysis_groups: list[_AnalysisGroup] = []
    for (grouping_type, grouping_id), members in grouped.items():
        ordered = sorted(members, key=lambda item: item.seed.source_fid)
        seeds = tuple(item.seed for item in ordered)
        parcels = [item.parcel for item in ordered if item.parcel is not None]
        if grouping_type == "parcel":
            parcels = [
                item for item in parcels if item.parcel_id == grouping_id
            ]
        parcels_by_id: dict[str, list[Parcel]] = {}
        for item in parcels:
            parcels_by_id.setdefault(item.parcel_id, []).append(item)
        context_parcels = tuple(
            Parcel(
                parcel_id=parcel_id,
                geometry=unary_union(
                    [item.geometry for item in parcel_group]
                ),
                contains_seed=(
                    all(
                        any(
                            item.geometry.covers(seed.point)
                            for item in parcel_group
                        )
                        for seed in seeds
                    )
                    if grouping_type == "parcel"
                    else any(
                        item.geometry.covers(seed.point)
                        for item in parcel_group
                        for seed in seeds
                    )
                ),
                properties=dict(parcel_group[0].properties),
            )
            for parcel_id, parcel_group in parcels_by_id.items()
        )
        parcel = (
            context_parcels[0]
            if len(context_parcels) == 1
            else None
        )
        fallback_building = None
        if grouping_type == "building":
            fallback_building = next(
                building
                for item in ordered
                for building in item.fallback_buildings
                if building.building_id == grouping_id
            )
        analysis_groups.append(
            _AnalysisGroup(
                analysis_id=_stable_analysis_id(grouping_type, grouping_id),
                grouping_type=grouping_type,
                grouping_id=grouping_id,
                seeds=seeds,
                parcel=parcel,
                context_parcels=context_parcels,
                fallback_building=fallback_building,
            )
        )
    return analysis_groups


def prepare_samples(
    config: dict[str, Any],
    *,
    count: int | None,
    source_fids: Iterable[int] | None = None,
    source_filters: Mapping[str, object] | None = None,
    selection_strategy: str = "maximin",
    random_seed: int = 0,
    stratify_by: str | None = None,
    fill_source_fids: bool = False,
    model_names: Iterable[str] | None = None,
    overwrite: bool = False,
    context: ProjectContext | None = None,
) -> tuple[list[PreparedSample], dict[str, Any]]:
    """Select source seeds and materialize all cached project inputs."""
    if context is None:
        resolve_input_path = project_path
        resolve_output_path = project_path
        imagery_root = project_path(".")
    else:
        resolve_input_path = context.resolve_input_path
        resolve_output_path = context.resolve_path
        imagery_root = context.root
    relative_output_path = (
        context.relative_path if context is not None else project_relative_path
    )
    portable_input_path = (
        context.portable_input_path
        if context is not None
        else project_relative_path
    )
    selected_model_names = tuple(
        dict.fromkeys(
            str(value)
            for value in (
                model_names if model_names is not None else config.get("models", [])
            )
        )
    )
    specialized_model_names = tuple(
        name
        for name in selected_model_names
        if model_definition(name).kind == "specialized"
    )
    crop_profiles = normalize_crop_profiles(config, list(specialized_model_names))
    source_config = config["source"]
    priority_config = validate_seed_priority(
        config.get("seed_priority", {})
    )
    reliability_attribute = (
        priority_config["reliability_attribute"]
        if priority_config["strategy"] == "seed_distance"
        else None
    )
    source_crs = source_config.get("crs")
    if not isinstance(source_crs, str) or not source_crs.strip():
        raise ValueError("Seed source CRS must be a non-empty string")
    target_crs = config["imagery"]["crs"]
    source_path = resolve_input_path(source_config["path"])
    source_diagnostics: dict[str, Any] = {}
    candidates = load_seed_candidates(
        source_path,
        source_config["layer"],
        source_crs=source_crs,
        target_crs=target_crs,
        reliability_attribute=reliability_attribute,
        stratify_by=stratify_by,
        attribute_filters=source_filters,
        diagnostics=source_diagnostics,
    )
    seeds = select_seeds(
        candidates,
        count=count,
        source_fids=source_fids,
        fill_requested=fill_source_fids,
        strategy=selection_strategy,
        random_seed=random_seed,
        stratify_by=stratify_by,
    )
    cache_root = resolve_output_path(config["paths"]["cache_dir"])
    cache_root.mkdir(parents=True, exist_ok=True)
    parcel_config = deepcopy(config.get("parcels", {}))
    if parcel_config.get("path") is not None:
        parcel_config["path"] = str(
            resolve_input_path(parcel_config["path"])
        )
    building_config = deepcopy(config.get("buildings", {"enabled": False}))
    spatial_context_config = deepcopy(
        config.get("spatial_context", {"enabled": False})
    )
    context_limits = config.get("context_limits", {})
    if not isinstance(context_limits, Mapping):
        raise ValueError("Pipeline context_limits must be a mapping")
    for key in ("max_context_width_px", "max_context_height_px"):
        if key in context_limits:
            parcel_config[key] = context_limits[key]
    spatial_source = spatial_context_config.get("source", {})
    if isinstance(spatial_source, dict) and spatial_source.get("path") is not None:
        spatial_source["path"] = str(resolve_input_path(spatial_source["path"]))
    spatial_context_fingerprint = None
    if (
        spatial_context_config.get("enabled", False)
        and isinstance(spatial_source, Mapping)
        and spatial_source.get("type") == "local"
        and spatial_source.get("path")
    ):
        spatial_context_fingerprint = _dataset_sha256(
            Path(str(spatial_source["path"]))
        )
    imagery_config = deepcopy(config["imagery"])
    if context is not None:
        if "path" in imagery_config:
            imagery_config["path"] = str(
                context.resolve_input_path(imagery_config["path"])
            )
        for imagery_source in imagery_config.get("sources", []):
            if not isinstance(imagery_source, dict):
                continue
            if isinstance(imagery_source.get("folders"), list):
                imagery_source["folders"] = [
                    str(context.resolve_input_path(folder))
                    for folder in imagery_source["folders"]
                ]
            if "catalog_path" in imagery_source:
                imagery_source["catalog_path"] = str(
                    context.resolve_path(imagery_source["catalog_path"])
                )
            if "cache_root" in imagery_source:
                imagery_source["cache_root"] = str(
                    context.resolve_shared_cache_path(imagery_source["cache_root"])
                )
    normalized_imagery_config = normalize_imagery_config(imagery_config)
    regular_crop_sizes = [
        float(profile["size_m"])
        for profile in crop_profiles.values()
        if profile["strategy"] == "regular_grid"
    ]
    if regular_crop_sizes:
        normalized_imagery_config["context_size_m"] = max(
            float(normalized_imagery_config["context_size_m"]),
            *regular_crop_sizes,
        )
    imagery_source = build_imagery_source(
        normalized_imagery_config,
        base_dir=imagery_root,
    )
    parcel_reuse_index = (
        _CadastralParcelReuseIndex(seeds, parcel_config)
        if parcel_config.get("enabled") is True
        and parcel_config.get("path") is None
        else None
    )
    parcel_lookup_root = cache_root / "lookups"
    if parcel_reuse_index is not None and parcel_config.get("cache_dir"):
        parcel_lookup_root = resolve_output_path(
            str(parcel_config["cache_dir"])
        ) / "lookups"
    seed_resolutions: list[_SeedResolution] = []
    for seed in seeds:
        lookup_dir = parcel_lookup_root / seed.sample_id
        parcel = fetch_cadastral_parcel(
            seed,
            parcel_config,
            lookup_dir,
            target_crs,
            overwrite=overwrite,
            reuse_index=parcel_reuse_index,
        )
        fallback_buildings: tuple[Building, ...] = ()
        if parcel is None or not parcel.contains_seed:
            seed_context_bounds = aligned_context_bounds(
                seed.point,
                float(normalized_imagery_config["context_size_m"]),
                float(normalized_imagery_config["resolution_m"]),
            )
            fallback_buildings = tuple(
                fetch_candidate_buildings(
                    seed,
                    seed_context_bounds,
                    building_config,
                    lookup_dir,
                    target_crs,
                    overwrite=overwrite,
                )
            )
        seed_resolutions.append(
            _SeedResolution(
                seed=seed,
                parcel=parcel,
                fallback_buildings=fallback_buildings,
            )
        )

    prepared: list[PreparedSample] = []
    sample_imagery: list[dict[str, Any]] = []
    sample_spatial_context: list[dict[str, Any]] = []
    analysis_preparations: list[_AnalysisPreparation] = []
    for group in _analysis_groups(seed_resolutions):
        seed = group.seeds[0]
        sample_dir = cache_root / group.analysis_id
        initial_geometries = tuple(
            parcel.geometry
            for parcel in group.context_parcels
            if parcel is not group.parcel
        ) + (
            (group.fallback_building.geometry,)
            if group.fallback_building is not None
            else ()
        )
        building_search_bounds = adaptive_context_bounds(
            seed,
            normalized_imagery_config,
            group.parcel,
            parcel_config,
            additional_seeds=group.seeds[1:],
            additional_geometries=initial_geometries,
        )
        buildings = fetch_candidate_buildings(
            seed,
            building_search_bounds,
            building_config,
            sample_dir,
            target_crs,
            seeds=group.seeds,
            overwrite=overwrite,
        )
        spatial_features, spatial_metadata = fetch_spatial_context(
            group.seeds,
            building_search_bounds,
            spatial_context_config,
            sample_dir,
            target_crs,
            overwrite=overwrite,
            source_fingerprint=spatial_context_fingerprint,
        )
        sample_spatial_context.append(spatial_metadata)
        context_bounds = adaptive_context_bounds(
            seed,
            normalized_imagery_config,
            group.parcel,
            parcel_config,
            additional_seeds=group.seeds[1:],
            additional_geometries=initial_geometries
            + tuple(building.geometry for building in buildings),
        )
        analysis_preparations.append(
            _AnalysisPreparation(
                group=group,
                sample_dir=sample_dir,
                buildings=tuple(buildings),
                spatial_features=tuple(spatial_features),
                context_bounds=context_bounds,
            )
        )

    def download_context(
        item: _AnalysisPreparation,
    ) -> tuple[Path, dict[str, Any]]:
        return fetch_context_ortho(
            item.group.seeds[0],
            imagery_config,
            item.sample_dir,
            overwrite=overwrite,
            base_dir=imagery_root,
            source=imagery_source,
            normalized_config=normalized_imagery_config,
            refresh_source=False,
            bounds=item.context_bounds,
        )

    def downloaded_contexts(
    ) -> Iterable[tuple[_AnalysisPreparation, Path, dict[str, Any]]]:
        if isinstance(
            imagery_source, (Coord1kWmsImagerySource, WmsImagerySource)
        ) and len(analysis_preparations) > 1:
            with ThreadPoolExecutor(
                max_workers=1,
                thread_name_prefix="salabret-wms",
            ) as executor:
                future = executor.submit(
                    download_context, analysis_preparations[0]
                )
                for index, item in enumerate(analysis_preparations):
                    context_path, context_metadata = future.result()
                    if index + 1 < len(analysis_preparations):
                        future = executor.submit(
                            download_context, analysis_preparations[index + 1]
                        )
                    yield item, context_path, context_metadata
            return
        for item in analysis_preparations:
            context_path, context_metadata = download_context(item)
            yield item, context_path, context_metadata

    for item, context_path, context_metadata in downloaded_contexts():
        group = item.group
        seed = group.seeds[0]
        sample_dir = item.sample_dir
        context_bounds = tuple(context_metadata["bounds"])
        chips_by_model = {
            model_name: tuple(
                create_context_chips(
                    seed,
                    context_path,
                    crop_profiles[model_name],
                    sample_dir,
                    sample_id=group.analysis_id,
                    model_name=model_name,
                    overwrite=overwrite,
                )
            )
            for model_name in specialized_model_names
        }
        chips = tuple(
            chip
            for model_name in specialized_model_names
            for chip in chips_by_model[model_name]
        )
        contributors = []
        for raw_contributor in context_metadata.get("contributors", []):
            contributor = dict(raw_contributor)
            if context is not None and contributor.get("asset") is not None:
                contributor["asset"] = context.portable_input_path(
                    contributor["asset"]
                )
            contributors.append(contributor)
        sample_imagery.append(
            {
                "source_name": context_metadata.get("source", {}).get("name"),
                "contributors": contributors,
                "coverage": context_metadata.get("coverage", {}),
            }
        )
        prepared.append(
            PreparedSample(
                seed=seed,
                context_path=context_path,
                context_geometry=box(*context_bounds),
                buildings=item.buildings,
                chips=chips,
                chips_by_model=chips_by_model,
                parcel=group.parcel,
                seeds=group.seeds,
                analysis_id=group.analysis_id,
                grouping_type=group.grouping_type,
                grouping_id=group.grouping_id,
                parcels=group.context_parcels,
                spatial_context=item.spatial_features,
            )
        )

    parcel_manifest: dict[str, Any] = {
        "enabled": bool(parcel_config.get("enabled", False)),
    }
    if parcel_manifest["enabled"] and parcel_config.get("path") is not None:
        parcel_path = Path(str(parcel_config["path"]))
        parcel_layer = parcel_config.get("layer")
        with fiona.open(
            parcel_path,
            layer=str(parcel_layer) if parcel_layer is not None else None,
        ) as parcel_source:
            parcel_source_crs = parcel_source.crs_wkt or parcel_source.crs
        parcel_manifest.update(
            {
                "source": "local_snapshot",
                "path": portable_input_path(parcel_path),
                "layer": parcel_layer,
                "id_attribute": parcel_config.get(
                    "id_attribute", "parcel_id"
                ),
                "crs": (
                    CRS.from_user_input(parcel_source_crs).to_string()
                    if parcel_source_crs
                    else None
                ),
                "sha256": _dataset_sha256(parcel_path),
                "files": [
                    {
                        "path": portable_input_path(asset),
                        "sha256": sha256_file(asset),
                    }
                    for asset in _dataset_files(parcel_path)
                ],
            }
        )
    elif parcel_manifest["enabled"]:
        parcel_manifest.update(
            {
                "source": "wfs",
                "service_url": parcel_config.get("service_url"),
                "type_name": parcel_config.get(
                    "type_name", "cp:CadastralParcel"
                ),
                "crs": CRS.from_user_input(target_crs).to_string(),
                "cache_dir": parcel_config.get("cache_dir"),
                "cache": (
                    parcel_reuse_index.manifest()
                    if parcel_reuse_index is not None
                    else {}
                ),
            }
        )
    if parcel_manifest["enabled"]:
        parcel_manifest.update(
            {
                key: parcel_config[key]
                for key in (
                    "query_buffer_m",
                    "spatial_predicate",
                    "context_margin_m",
                    "max_context_width_px",
                    "max_context_height_px",
                    "timeout_s",
                    "request_interval_s",
                    "retry_total",
                    "retry_backoff_factor_s",
                    "attribution",
                    "license",
                )
                if key in parcel_config
            }
        )

    spatial_context_manifest: dict[str, Any] = {
        "enabled": bool(spatial_context_config.get("enabled", False)),
    }
    if spatial_context_manifest["enabled"]:
        source = spatial_context_config.get("source", {})
        spatial_context_manifest.update(
            {
                "name": spatial_context_config.get("name"),
                "buffer_m": spatial_context_config.get("buffer_m", 0),
                "spatial_predicate": spatial_context_config.get(
                    "spatial_predicate", "intersects"
                ),
                "source": {
                    key: (
                        portable_input_path(value)
                        if key == "path"
                        else _wfs_endpoint(str(value))[0]
                        if key == "service_url"
                        else value
                    )
                    for key, value in source.items()
                },
                "feature_count": sum(
                    len(item.spatial_context) for item in prepared
                ),
                "queries": [
                    {
                        **query,
                        **(
                            {"path": portable_input_path(query["path"])}
                            if query.get("path") is not None
                            else {}
                        ),
                    }
                    for query in sample_spatial_context
                ],
            }
        )

    stratum_values: list[str | int | float | bool | None] = []
    stratum_keys: set[tuple[str, object]] = set()
    for candidate in candidates:
        value = candidate.selection_stratum
        key = (type(value).__name__, value)
        if key not in stratum_keys:
            stratum_keys.add(key)
            stratum_values.append(value)

    manifest = {
        "source": {
            "path": portable_input_path(source_path),
            "layer": source_config["layer"],
            "source_crs": CRS.from_user_input(source_crs).to_string(),
            "target_crs": CRS.from_user_input(target_crs).to_string(),
            "sha256": _dataset_sha256(source_path),
            "attributes_used": (
                list(
                    dict.fromkeys(
                        [
                            *(
                                [reliability_attribute]
                                if reliability_attribute is not None
                                else []
                            ),
                            *(source_filters or {}).keys(),
                            *([stratify_by] if stratify_by is not None else []),
                        ]
                    )
                )
            ),
            "filters": dict(source_filters or {}),
            "selection_strategy": (
                "explicit_fids" if list(source_fids or []) else (
                    "all" if count is None else selection_strategy
                )
            ),
            "selection_count": count,
            "random_seed": random_seed if selection_strategy == "random" else None,
            "stratify_by": stratify_by,
            "stratification": (
                {
                    "attribute": stratify_by,
                    "allocation": "balanced_round_robin",
                    "strata": [
                        {
                            "value": value,
                            "candidate_count": sum(
                                seed.selection_stratum == value for seed in candidates
                            ),
                            "selected_count": sum(
                                seed.selection_stratum == value for seed in seeds
                            ),
                        }
                        for value in stratum_values
                    ],
                }
                if stratify_by is not None
                else None
            ),
            **source_diagnostics,
            "candidate_count": len(candidates),
            "unique_coordinate_count": len(
                {
                    (
                        round(seed.point.x * 1000),
                        round(seed.point.y * 1000),
                    )
                    for seed in candidates
                }
            ),
            "selected_seed_count": len(seeds),
            "analysis_unit_count": len(prepared),
        },
        "parcels": parcel_manifest,
        "spatial_context": spatial_context_manifest,
        "crop_profiles": crop_profiles,
        "samples": [
            {
                "sample_id": item.sample_id,
                "source_fid": item.seed.source_fid,
                "source_fids": [
                    seed.source_fid for seed in item.source_seeds
                ],
                "source_seed_ids": list(item.source_seed_ids),
                "point": [item.seed.point.x, item.seed.point.y],
                "points": [
                    [seed.point.x, seed.point.y]
                    for seed in item.source_seeds
                ],
                "priority_reliability": item.seed.priority_reliability,
                "priority_reliabilities": {
                    seed.sample_id: seed.priority_reliability
                    for seed in item.source_seeds
                },
                "selection_strata": {
                    seed.sample_id: seed.selection_stratum
                    for seed in item.source_seeds
                },
                "grouping_type": item.grouping_type,
                "grouping_id": item.grouping_id,
                "context_path": relative_output_path(item.context_path),
                "context_bounds": list(item.context_geometry.bounds),
                "context_extent": (
                    "cadastral_parcel"
                    if item.context_parcels
                    else "candidate_building"
                    if item.grouping_type == "building"
                    else "seed_context"
                ),
                "parcel_id": (
                    item.parcel.parcel_id if item.parcel is not None else None
                ),
                "parcel_ids": [
                    parcel.parcel_id for parcel in item.context_parcels
                ],
                "imagery": imagery,
                "building_count": len(item.buildings),
                "spatial_context_count": len(item.spatial_context),
                "chip_count": len(item.chips),
                "crops": {
                    model_name: {
                        "count": len(model_chips),
                        "coverage_fraction": round(
                            unary_union(
                                [chip.geometry for chip in model_chips]
                            )
                            .intersection(item.context_geometry)
                            .area
                            / item.context_geometry.area,
                            6,
                        ),
                    }
                    for model_name, model_chips in item.chips_by_model.items()
                },
                "chip_coverage_fraction": round(
                    (
                        unary_union([chip.geometry for chip in item.chips])
                        .intersection(item.context_geometry)
                        .area
                        / item.context_geometry.area
                        if item.chips
                        else 0.0
                    ),
                    6,
                ),
            }
            for item, imagery in zip(prepared, sample_imagery, strict=True)
        ],
    }
    return prepared, manifest


def prepared_samples_to_geojson(
    samples: list[PreparedSample],
    crs: str,
) -> dict[str, Any]:
    """Create a projected GeoJSON-like collection for local inspection."""
    features = []
    for sample in samples:
        for seed in sample.source_seeds:
            features.append(
                {
                    "type": "Feature",
                    "geometry": mapping(seed.point),
                    "properties": {
                        "feature_type": "origin",
                        "sample_id": sample.sample_id,
                        "source_seed_id": seed.sample_id,
                        "source_fid": seed.source_fid,
                    },
                }
            )
        for parcel in sample.context_parcels:
            features.append(
                {
                    "type": "Feature",
                    "geometry": mapping(parcel.geometry),
                    "properties": {
                        "feature_type": "cadastral_parcel",
                        "sample_id": sample.sample_id,
                        "parcel_id": parcel.parcel_id,
                        "contains_seed": parcel.contains_seed,
                        "source_seed_ids": list(sample.source_seed_ids),
                    },
                }
            )
        for building in sample.buildings:
            features.append(
                {
                    "type": "Feature",
                    "geometry": mapping(building.geometry),
                    "properties": {
                        "feature_type": "building",
                        "sample_id": sample.sample_id,
                        "building_id": building.building_id,
                        "distance_m": building.distance_m,
                        "contains_seed": building.contains_seed,
                        "source_seed_ids": list(sample.source_seed_ids),
                    },
                }
            )
        for context_feature in sample.spatial_context:
            features.append(
                {
                    "type": "Feature",
                    "geometry": mapping(context_feature.geometry),
                    "properties": {
                        **context_feature.properties,
                        "feature_type": "spatial_context",
                        "sample_id": sample.sample_id,
                        "context_id": context_feature.context_id,
                        "source_name": context_feature.source_name,
                        "spatial_predicate": context_feature.spatial_predicate,
                        "matching_seed_ids": list(
                            context_feature.matching_seed_ids
                        ),
                        "source_seed_ids": list(sample.source_seed_ids),
                    },
                }
            )
        for chip in sample.chips:
            features.append(
                {
                    "type": "Feature",
                    "geometry": mapping(chip.geometry),
                    "properties": {
                        "feature_type": "chip",
                        "sample_id": chip.sample_id,
                        "chip_id": chip.chip_id,
                        "building_id": chip.building_id,
                        "model": chip.model_name,
                        "source_seed_ids": list(sample.source_seed_ids),
                    },
                }
            )
    return {
        "type": "FeatureCollection",
        "name": "project_inputs",
        "crs": {"type": "name", "properties": {"name": crs}},
        "features": features,
    }
