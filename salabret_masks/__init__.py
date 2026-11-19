"""CRS-aware mask ingestion, deduplication, grouping, and exports."""

from .export import to_feature_collection, write_geojson, write_geopackage
from .io import load_many_masks, load_masks
from .models import (
    DeduplicatedMask,
    DuplicateLink,
    InstallationCandidate,
    LineageEntry,
    MaskRecord,
)
from .processing import (
    DuplicateConfig,
    deduplicate_masks,
    group_installations,
    overlap_metrics,
)

__all__ = [
    "DeduplicatedMask",
    "DuplicateConfig",
    "DuplicateLink",
    "InstallationCandidate",
    "LineageEntry",
    "MaskRecord",
    "deduplicate_masks",
    "group_installations",
    "load_many_masks",
    "load_masks",
    "overlap_metrics",
    "to_feature_collection",
    "write_geojson",
    "write_geopackage",
]
