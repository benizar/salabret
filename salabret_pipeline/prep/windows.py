"""Align adaptive raster windows and group seeds for preparation or area transfer."""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping
from shapely.geometry import Point
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union
from ..imagery import RasterGrid
from ..types import Building, Parcel, Seed, SpatialContextFeature

from .parcels import _load_local_cadastral_parcel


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

    def bounds(self, imagery: Mapping[str, Any], parcels: Mapping[str, Any],
               buildings: Iterable[Building] = ()) -> tuple[float, float, float, float]:
        """Combine the minimum context and the group's complete local extents."""
        geometries = [p.geometry for p in self.context_parcels if p is not self.parcel]
        if self.fallback_building is not None:
            geometries.append(self.fallback_building.geometry)
        geometries.extend(b.geometry for b in buildings)
        return adaptive_context_bounds(self.seeds[0], imagery, self.parcel, parcels,
                                       additional_seeds=self.seeds[1:], additional_geometries=geometries)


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


def effective_context_size(minimum: float, profiles: Mapping[str, Mapping[str, Any]]) -> float:
    """Include at least one full chip from each active regular-grid proposal model."""
    return max([minimum, *(float(p['size_m']) for p in profiles.values() if p['strategy'] == 'regular_grid')])


def local_context_windows(seeds: list[Seed], imagery: Mapping[str, Any], parcels: Mapping[str, Any]
                          ) -> Iterable[tuple[tuple[float, float, float, float], int]]:
    """Plan the actual local groups without materializing any raster pixels."""
    if not parcels.get('enabled'):
        for seed in seeds:
            yield adaptive_context_bounds(seed, imagery, None, parcels), 1
        return
    if not parcels.get('path') or parcels.get('service_url'):
        raise ValueError('El càlcul de finestres necessita una capa d’agrupació local.')
    resolutions = (_SeedResolution(seed, _load_local_cadastral_parcel(
        seed, parcels, imagery['crs'], float(parcels['query_buffer_m'])), ()) for seed in seeds)
    for group in _analysis_groups(resolutions):
        yield group.bounds(imagery, parcels), len(group.seeds)
