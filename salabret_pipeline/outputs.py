"""Canonical project outputs for GIS review and reproducibility."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any
import json

import geopandas as gpd
from shapely.geometry import mapping

from .config import project_relative_path
from .types import Consensus, Detection, PreparedSample, Segmentation
from .gis_outputs.installations import installation_layers
from .gis_outputs.metadata import write_run_metadata
from .gis_outputs.model_layers import model_layers
from .gis_outputs.review_masks import _normalized_review_masks
from .gis_outputs.sample_layers import sample_layers
from .gis_outputs.workspace import create_review_collections

if TYPE_CHECKING:
    from salabret_masks import DeduplicatedMask, InstallationCandidate

    from .project import ProjectContext
    from .roi_retry import RoiRetry


def _feature_collection(features: list[dict[str, Any]], crs: str) -> dict[str, Any]:
    return {
        "type": "FeatureCollection",
        "crs": {"type": "name", "properties": {"name": crs}},
        "features": features,
    }


def _write_geojson(path: Path, features: list[dict[str, Any]], crs: str) -> None:
    path.write_text(
        json.dumps(_feature_collection(features, crs), indent=2, ensure_ascii=False),
        encoding="utf-8",
    )


def write_project_outputs(
    output_dir: Path,
    *,
    crs: str,
    samples: list[PreparedSample],
    detections: list[Detection],
    consensuses: list[Consensus],
    segmentations: list[Segmentation],
    deduplicated_masks: list[DeduplicatedMask],
    installations: list[InstallationCandidate] | None = None,
    manifest: dict[str, Any],
    proposal_models: tuple[str, ...],
    context: ProjectContext | None = None,
    roi_retries: list[RoiRetry] | None = None,
) -> Path:
    """Write canonical GIS outputs and a directly usable review workspace."""
    relative_path = (
        context.relative_path if context is not None else project_relative_path
    )
    proposal_validation_config = manifest.get("proposal_validation", {})
    clear_proposal_score = float(
        proposal_validation_config.get("clear_proposal_score", 0.70)
    )
    output_dir.mkdir(parents=True, exist_ok=True)
    retries = roi_retries or []
    retry_crops = [retry.crop for retry in retries if retry.crop is not None]
    all_samples = [*samples, *retry_crops]
    source_seed_ids_by_sample = {
        sample.sample_id: sample.source_seed_ids for sample in all_samples
    }
    source_fids_by_sample = {
        sample.sample_id: tuple(
            seed.source_fid for seed in sample.source_seeds
        )
        for sample in all_samples
    }

    def source_lineage(sample_id: str) -> dict[str, str]:
        return {
            "source_seed_ids": ",".join(
                source_seed_ids_by_sample.get(sample_id, ())
            ),
            "source_fids": ",".join(
                str(value) for value in source_fids_by_sample.get(sample_id, ())
            ),
        }

    layers = sample_layers(samples, source_lineage, relative_path)
    if retries:
        retry_layers = sample_layers(retry_crops, source_lineage, relative_path)
        for layer in ("roi_bounds", "chip_bounds"):
            layers[layer].extend(retry_layers[layer])
        layers["roi_retry_seeds"] = [retry.seed_feature() for retry in retries]
        layers["roi_retry_fragments"] = [
            {
                "type": "Feature",
                "geometry": mapping(mask.geometry),
                "properties": {
                    **retry.properties(),
                    "mask_id": mask.mask_id,
                    "sample_id": mask.sample_id,
                    "chip_id": mask.chip_id,
                    "replaced": mask.mask_id in retry.replaced_mask_ids,
                },
            }
            for retry in retries for mask in retry.fragments
        ]
    evidence, consensus_grades, consensus_by_id, detection_by_id = model_layers(
        detections, consensuses, segmentations, proposal_models, clear_proposal_score, source_lineage, relative_path,
    )
    layers.update(evidence)
    layers.update(installation_layers(
        segmentations, installations, source_lineage, source_seed_ids_by_sample, source_fids_by_sample,
    ))
    imagery_config = (
        context.pipeline_config.get("imagery", {}) if context is not None else {}
    )
    precision_value = imagery_config.get("resolution_m")
    review_precision_m = (
        float(precision_value) if precision_value is not None else None
    )
    normalized_review_masks = _normalized_review_masks(
        segmentations,
        deduplicated_masks,
        list(installations or []),
        precision_m=review_precision_m,
        consensus_grades=consensus_grades,
        consensus_by_id=consensus_by_id,
        detection_by_id=detection_by_id,
        segmentation_quality=dict(
            manifest.get("segmentation", {}).get("quality", {})
        ),
        source_seed_ids_by_sample=source_seed_ids_by_sample,
        source_fids_by_sample=source_fids_by_sample,
    )
    retry_by_mask = {
        mask.mask_id: {
            **retry.properties(),
            "status": "no_replacement" if retry.status == "recovered" else retry.status,
        }
        for retry in retries for mask in retry.fragments
        if mask.mask_id not in retry.replaced_mask_ids
    }
    retry_by_mask.update({
        retry.replacement.mask_id: retry.properties()
        for retry in retries if retry.replacement is not None
    })
    for item in normalized_review_masks:
        properties = item["properties"]
        retry = retry_by_mask.get(properties["representative_mask_id"])
        if retry is not None:
            properties["roi_retry"] = retry

    filenames = {"cadastral_parcels": "parcels", "candidate_buildings": "buildings",
                 "spatial_context": "context", "chip_bounds": "chips"}
    for layer_name, features in layers.items():
        if layer_name != "roi_bounds":
            _write_geojson(output_dir / f"{filenames.get(layer_name, layer_name)}.geojson", features, crs)

    gpkg_path = output_dir / "review.gpkg"
    gpkg_path.unlink(missing_ok=True)
    for layer_name, features in layers.items():
        if not features:
            continue
        frame = gpd.GeoDataFrame.from_features(features, crs=crs)
        frame.to_file(gpkg_path, layer=layer_name, driver="GPKG")

    manifest["outputs"] = {
        "directory": relative_path(output_dir),
        "geopackage": relative_path(gpkg_path),
        "crs": crs,
        "counts": {
            "samples": len(samples),
            "source_seeds": sum(
                len(sample.source_seeds) for sample in samples
            ),
            "cadastral_parcels": len(layers["cadastral_parcels"]),
            "buildings": len(layers["candidate_buildings"]),
            "spatial_context": len(layers["spatial_context"]),
            "chips": len(layers["chip_bounds"]),
            "detections": len(detections),
            "proposal_masks": len(layers["proposal_masks"]),
            "consensus_candidates": len(consensuses),
            "accepted_consensus": sum(
                item.accepted_for_segmentation for item in consensuses
            ),
            "masks": len(segmentations),
            "deduplicated_masks": len(deduplicated_masks),
            "sample_installation_candidates": len(layers['sample_installations']),
            "installation_candidates": len(layers["installations"]),
            "review_masks": len(normalized_review_masks),
            "review_proposals": len(layers["proposal_masks"]),
        },
    }
    write_run_metadata(gpkg_path, output_dir / "run.yaml", manifest)

    create_review_collections(gpkg_path, crs, context, imagery_config, normalized_review_masks,
                              layers["proposal_masks"], detections)
    return gpkg_path
