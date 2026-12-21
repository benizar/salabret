"""Coordinate sample preparation and describe the prepared inputs."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterable, Mapping

import fiona
from pyproj import CRS
from shapely.geometry import box, mapping
from shapely.ops import unary_union

from .config import project_path, project_relative_path, validate_seed_priority
from .imagery import (
    Coord1kWmsImagerySource,
    WmsImagerySource,
    build_imagery_source,
    normalize_imagery_config,
)
from .imagery.local import LocalImagerySource
from .model_catalog import model_definition, normalize_crop_profiles
from .region import SelectionRegion
from .types import Building, PreparedSample

from .prep.buildings import fetch_candidate_buildings
from .prep.context import fetch_spatial_context
from .prep.parcels import _CadastralParcelReuseIndex, fetch_cadastral_parcel
from .prep.rasters import chip_axis, create_context_chips, fetch_context_ortho
from .prep.seeds import (
    iter_seed_candidates,
    load_seed_candidates,
    maximin_select,
    select_seeds,
    stratified_random_select,
)
from .prep.sources import _dataset_files, _dataset_sha256, _wfs_endpoint, sha256_file
from .prep.windows import (
    _AnalysisPreparation,
    _SeedResolution,
    _analysis_groups,
    adaptive_context_bounds,
    aligned_context_bounds,
    effective_context_size,
    local_context_windows,
)

if TYPE_CHECKING:
    from .project import ProjectContext


def resolve_imagery_paths(
    config: dict[str, Any], context: ProjectContext | None,
) -> dict[str, Any]:
    """Resolve the same selected imagery and caches for normal and retry crops."""
    imagery = deepcopy(config)
    if context is None:
        return imagery
    if "path" in imagery:
        imagery["path"] = str(context.resolve_input_path(imagery["path"]))
    for source in imagery.get("sources", []):
        if not isinstance(source, dict):
            continue
        if isinstance(source.get("folders"), list):
            source["folders"] = [
                str(context.resolve_input_path(folder))
                for folder in source["folders"]
            ]
        if "catalog_path" in source:
            source["catalog_path"] = str(context.resolve_path(source["catalog_path"]))
        if "cache_root" in source:
            source["cache_root"] = str(
                context.resolve_shared_cache_path(source["cache_root"])
            )
    return imagery


def prepare_samples(
    config: dict[str, Any],
    *,
    count: int | None,
    source_fids: Iterable[int] | None = None,
    source_filters: Mapping[str, object] | None = None,
    region: SelectionRegion | None = None,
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
        region=region,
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
    if region and not seeds:
        raise ValueError('La regió i els filtres del pla no contenen cap llavor vàlida.')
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
    imagery_config = resolve_imagery_paths(config["imagery"], context)
    normalized_imagery_config = normalize_imagery_config(imagery_config)
    normalized_imagery_config['context_size_m'] = effective_context_size(
        float(normalized_imagery_config['context_size_m']), crop_profiles)
    imagery_source = build_imagery_source(
        normalized_imagery_config,
        base_dir=imagery_root,
    )
    local_batch = isinstance(imagery_source, LocalImagerySource)
    if local_batch:
        imagery_source.begin_batch()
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
        building_search_bounds = group.bounds(normalized_imagery_config, parcel_config)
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
        context_bounds = group.bounds(normalized_imagery_config, parcel_config, buildings) if buildings else building_search_bounds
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
            overwrite=overwrite or local_batch,  # Receipts describe fresh source pixels, even if file stats were preserved.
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
                # The exact pixels actually used have a content digest, without
                # needing a full per-run read of the provincial source archive.
                "context_sha256": context_metadata.get('sha256'),
                **({'pixels_sha256_v1': context_metadata['pixels_sha256_v1'],
                    'grid': context_metadata['grid'],
                    'derived_chips': [relative_output_path(chip.path) for chip in chips]}
                   if local_batch and 'pixels_sha256_v1' in context_metadata else {}),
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
            **({'region': region.as_dict()} if region else {}),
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

__all__ = [
    "adaptive_context_bounds",
    "aligned_context_bounds",
    "chip_axis",
    "create_context_chips",
    "effective_context_size",
    "fetch_cadastral_parcel",
    "fetch_candidate_buildings",
    "fetch_context_ortho",
    "fetch_spatial_context",
    "iter_seed_candidates",
    "load_seed_candidates",
    "local_context_windows",
    "maximin_select",
    "prepare_samples",
    "prepared_samples_to_geojson",
    "select_seeds",
    "sha256_file",
    "stratified_random_select",
]
