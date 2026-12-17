"""Find candidate buildings for seed context."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Iterable, Mapping
from pyproj import Transformer
from shapely.geometry import box, shape
from shapely.ops import transform as transform_geometry
from ..types import Building, Seed

from . import sources
from .sources import _geojson_features, _publish_cache_pair, _remove_cache_pair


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
        response = sources._http_session().get(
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
