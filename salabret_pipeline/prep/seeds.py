"""Read, filter and deterministically select seed features."""

from __future__ import annotations

import math
import random
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping
import fiona
import numpy as np
from pyproj import CRS, Transformer
from pyproj.exceptions import ProjError
from shapely.geometry import Point, shape
from ..filters import matches_attribute_filter, normalize_attribute_filters
from ..region import SelectionRegion
from ..types import Seed


def iter_seed_candidates(
    path: Path,
    layer: str,
    *,
    source_crs: str,
    target_crs: str,
    reliability_attribute: str | None = None,
    stratify_by: str | None = None,
    attribute_filters: Mapping[str, object] | None = None,
    region: SelectionRegion | None = None,
    diagnostics: dict[str, Any] | None = None,
) -> Iterator[Seed]:
    """Stream eligible geometries; counting a draft doesn't need an in-memory cohort."""
    eligible_count = 0
    configured_source_crs = CRS.from_user_input(source_crs)
    configured_target_crs = CRS.from_user_input(target_crs)
    region_crs = CRS.from_user_input(region.crs) if region else None
    region_transformer = None
    if region_crs and region_crs not in (configured_source_crs, configured_target_crs):
        try:
            region_transformer = Transformer.from_crs(configured_source_crs, region_crs, always_xy=True)
        except ProjError as error:
            raise ValueError(f'No es poden transformar les llavors al CRS de la regió: {region_crs}.') from error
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
        features = (source.filter(bbox=region.bbox) if region and region_crs == configured_source_crs
                    and diagnostics is None else source)
        for feature in features:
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
            if geometry.geom_type == "Point":
                point = geometry
            elif geometry.geom_type == "MultiPoint" and len(geometry.geoms) > 0:
                point = geometry.geoms[0]
            else:
                continue
            sx, sy = point.x, point.y
            x, y = coordinate_transformer.transform(sx, sy) if coordinate_transformer else (sx, sy)
            if not (math.isfinite(x) and math.isfinite(y)):
                continue
            valid_geometry_count += 1
            if region:
                # Test the point in the rectangle's own axes. Transforming just
                # the rectangle's corners would change its shape in another CRS.
                rx, ry = region_transformer.transform(sx, sy) if region_transformer else (
                    (x, y) if region_crs == configured_target_crs else (sx, sy)
                )
                west, south, east, north = region.bbox
                if not (west <= rx <= east and south <= ry <= north):
                    continue
            source_fid = int(feature.id)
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
                point=Point(x, y),
                priority_reliability=reliability,
                selection_stratum=(
                    feature["properties"].get(stratify_by)
                    if stratify_by is not None
                    else None
                ),
            )
            if diagnostics is not None:
                key = (round(x * 1000), round(y * 1000))
                coordinate_fids.setdefault(key, []).append(source_fid)
            eligible_count += 1
            yield seed
    if diagnostics is not None:
        diagnostics.update(
            {
                "filtered_feature_count": filtered_feature_count,
                "valid_geometry_count": valid_geometry_count,
                **({'outside_region_count': valid_geometry_count - eligible_count} if region else {}),
                "geometry_duplicate_groups": [
                    {
                        "source_fids": sorted(source_fids),
                    }
                    for source_fids in coordinate_fids.values()
                    if len(source_fids) > 1
                ],
            }
        )


def load_seed_candidates(
    path: Path, layer: str, *, source_crs: str, target_crs: str,
    reliability_attribute: str | None = None, stratify_by: str | None = None,
    attribute_filters: Mapping[str, object] | None = None, region: SelectionRegion | None = None,
    diagnostics: dict[str, Any] | None = None,
) -> list[Seed]:
    """Load the same eligible points in stable source FID order for sampling."""
    return sorted(iter_seed_candidates(
        path, layer, source_crs=source_crs, target_crs=target_crs, region=region,
        reliability_attribute=reliability_attribute, stratify_by=stratify_by,
        attribute_filters=attribute_filters, diagnostics=diagnostics,
    ), key=lambda item: item.source_fid)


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
        raise ValueError(f"Source FIDs not found among eligible seeds (geometry, filters or region): {missing}")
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
