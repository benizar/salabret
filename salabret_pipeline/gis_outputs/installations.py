"""GIS views of sample groups and deduplicated installations."""

from __future__ import annotations

from collections import defaultdict

from shapely.geometry import mapping
from shapely.ops import unary_union

from salabret_masks import InstallationCandidate
from ..types import Segmentation
from . import FeatureLayers, SourceLineage


def installation_layers(
    segmentations: list[Segmentation], installations: list[InstallationCandidate] | None,
    source_lineage: SourceLineage, source_seed_ids_by_sample: dict[str, tuple[str, ...]],
    source_fids_by_sample: dict[str, tuple[int, ...]],
) -> FeatureLayers:
    """Build both within-sample and cross-sample installation layers."""
    grouped_masks: dict[str, list[Segmentation]] = defaultdict(list)
    for item in segmentations:
        grouped_masks[item.installation_id or item.mask_id].append(item)
    sample_installation_features = [
        {
            "type": "Feature",
            "geometry": mapping(
                unary_union([item.geometry for item in group])
            ),
            "properties": {
                "installation_id": installation_id,
                "sample_id": group[0].sample_id,
                **source_lineage(group[0].sample_id),
                "review_status": "unreviewed_candidate",
                "part_count": len(group),
                "mask_ids": ",".join(
                    sorted(item.mask_id for item in group)
                ),
                "area_m2": round(
                    unary_union([item.geometry for item in group]).area,
                    3,
                ),
            },
        }
        for installation_id, group in sorted(grouped_masks.items())
    ]
    global_installation_features = [
        {
            "type": "Feature",
            "geometry": mapping(item.geometry),
            "properties": {
                "installation_id": item.installation_id,
                "review_decision": "include",
                "review_state": "pending",
                "part_count": len(item.part_ids),
                "part_ids": ",".join(item.part_ids),
                "source_mask_ids": ",".join(
                    sorted(entry.record_id for entry in item.lineage)
                ),
                "source_samples": ",".join(
                    sorted(
                        {
                            entry.seed_id
                            for entry in item.lineage
                            if entry.seed_id is not None
                        }
                    )
                ),
                "source_seed_ids": ",".join(
                    sorted(
                        {
                            source_seed_id
                            for entry in item.lineage
                            if entry.seed_id is not None
                            for source_seed_id in source_seed_ids_by_sample.get(
                                entry.seed_id, (entry.seed_id,)
                            )
                        }
                    )
                ),
                "source_fids": ",".join(
                    str(source_fid)
                    for source_fid in sorted(
                        {
                            source_fid
                            for entry in item.lineage
                            if entry.seed_id is not None
                            for source_fid in source_fids_by_sample.get(
                                entry.seed_id, ()
                            )
                        }
                    )
                ),
                "consensus_ids": ",".join(
                    sorted(
                        {
                            str(entry.properties["consensus_id"])
                            for entry in item.lineage
                            if entry.properties.get("consensus_id") is not None
                        }
                    )
                ),
                "segmenters": ",".join(
                    sorted(
                        {
                            str(entry.properties["segmenter"])
                            for entry in item.lineage
                            if entry.properties.get("segmenter") is not None
                        }
                    )
                ),
                "area_m2": round(float(item.geometry.area), 3),
            },
        }
        for item in (installations or [])
    ]
    return {"sample_installations": sample_installation_features, "installations": global_installation_features}
