"""GIS views of the original seeds, their extent context and native chips."""

from __future__ import annotations

from shapely.geometry import mapping

from ..types import PreparedSample
from . import FeatureLayers, SerializePath, SourceLineage


def sample_layers(samples: list[PreparedSample], source_lineage: SourceLineage,
                  relative_path: SerializePath) -> FeatureLayers:
    """Build the source and input evidence layers for the run."""
    origin_features = [
        {
            "type": "Feature",
            "geometry": mapping(seed.point),
            "properties": {
                "sample_id": sample.sample_id,
                "source_seed_id": seed.sample_id,
                "source_fid": seed.source_fid,
                "role": "search_seed_not_ground_truth",
                **(
                    {
                        "priority_reliability": (
                            seed.priority_reliability
                        )
                    }
                    if seed.priority_reliability is not None
                    else {}
                ),
            },
        }
        for sample in samples
        for seed in sample.source_seeds
    ]
    parcel_features = [
        {
            "type": "Feature",
            "geometry": mapping(parcel.geometry),
            "properties": {
                "sample_id": sample.sample_id,
                "parcel_id": parcel.parcel_id,
                "contains_seed": parcel.contains_seed,
                "area_m2": round(float(parcel.geometry.area), 3),
                **source_lineage(sample.sample_id),
                **parcel.properties,
            },
        }
        for sample in samples
        for parcel in sample.context_parcels
    ]
    building_features = [
        {
            "type": "Feature",
            "geometry": mapping(building.geometry),
            "properties": {
                "sample_id": sample.sample_id,
                "building_id": building.building_id,
                "distance_m": round(building.distance_m, 3),
                "contains_seed": building.contains_seed,
                **source_lineage(sample.sample_id),
            },
        }
        for sample in samples
        for building in sample.buildings
    ]
    context_features = [
        {
            "type": "Feature",
            "geometry": mapping(context_feature.geometry),
            "properties": {
                **context_feature.properties,
                "sample_id": sample.sample_id,
                "context_id": context_feature.context_id,
                "source_name": context_feature.source_name,
                "spatial_predicate": context_feature.spatial_predicate,
                "matching_seed_ids": list(context_feature.matching_seed_ids),
                **source_lineage(sample.sample_id),
            },
        }
        for sample in samples
        for context_feature in sample.spatial_context
    ]
    roi_features = [
        {
            "type": "Feature",
            "geometry": mapping(sample.context_geometry),
            "properties": {
                "sample_id": sample.sample_id,
                **source_lineage(sample.sample_id),
            },
        }
        for sample in samples
    ]
    chip_features = [
        {
            "type": "Feature",
            "geometry": mapping(chip.geometry),
            "properties": {
                "sample_id": chip.sample_id,
                "chip_id": chip.chip_id,
                "model": chip.model_name,
                "building_id": chip.building_id,
                "path": relative_path(chip.path),
                "width": chip.width,
                "height": chip.height,
                "width_m": round(
                    chip.geometry.bounds[2] - chip.geometry.bounds[0],
                    3,
                ),
                "height_m": round(
                    chip.geometry.bounds[3] - chip.geometry.bounds[1],
                    3,
                ),
                **source_lineage(chip.sample_id),
            },
        }
        for sample in samples
        for chip in sample.chips
    ]
    return {"origins": origin_features, "cadastral_parcels": parcel_features,
            "candidate_buildings": building_features, "spatial_context": context_features,
            "roi_bounds": roi_features, "chip_bounds": chip_features}
