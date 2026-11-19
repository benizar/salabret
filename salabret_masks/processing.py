"""Global duplicate clustering and installation candidate grouping."""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from dataclasses import dataclass
from typing import Iterable, Protocol

from pyproj import CRS
from shapely import STRtree
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from .models import (
    DeduplicatedMask,
    DuplicateLink,
    InstallationCandidate,
    LineageEntry,
    MaskRecord,
)


@dataclass(frozen=True)
class DuplicateConfig:
    """Thresholds and area safeguards for duplicate matching."""

    iou_threshold: float = 0.50
    iom_threshold: float = 0.80
    max_area_ratio: float = 4.0
    min_intersection_area: float = 0.0
    min_mask_area: float = 0.0
    max_mask_area: float | None = None

    def validate(self) -> None:
        """Raise when overlap or area constraints are inconsistent."""
        if not 0 <= self.iou_threshold <= 1:
            raise ValueError("iou_threshold must be between 0 and 1")
        if not 0 <= self.iom_threshold <= 1:
            raise ValueError("iom_threshold must be between 0 and 1")
        if self.max_area_ratio < 1:
            raise ValueError("max_area_ratio must be at least 1")
        if self.min_intersection_area < 0 or self.min_mask_area < 0:
            raise ValueError("Area thresholds cannot be negative")
        if (
            self.max_mask_area is not None
            and self.max_mask_area < self.min_mask_area
        ):
            raise ValueError("max_mask_area cannot be smaller than min_mask_area")


class _InstallationPart(Protocol):
    geometry: BaseGeometry
    crs: str


class _DisjointSet:
    def __init__(self, count: int) -> None:
        self.parents = list(range(count))

    def root(self, index: int) -> int:
        while self.parents[index] != index:
            self.parents[index] = self.parents[self.parents[index]]
            index = self.parents[index]
        return index

    def union(self, first: int, second: int) -> None:
        first_root = self.root(first)
        second_root = self.root(second)
        if first_root != second_root:
            if first_root < second_root:
                self.parents[second_root] = first_root
            else:
                self.parents[first_root] = second_root


def overlap_metrics(
    first: BaseGeometry,
    second: BaseGeometry,
) -> tuple[float, float, float, float]:
    """Return IoU, IoM, intersection area, and larger/smaller area ratio."""
    first_area = float(first.area)
    second_area = float(second.area)
    smaller = min(first_area, second_area)
    larger = max(first_area, second_area)
    if smaller <= 0:
        return 0.0, 0.0, 0.0, float("inf")
    intersection = float(first.intersection(second).area)
    if intersection <= 0:
        return 0.0, 0.0, 0.0, larger / smaller
    union = first_area + second_area - intersection
    return (
        intersection / union if union > 0 else 0.0,
        intersection / smaller,
        intersection,
        larger / smaller,
    )


def _area_allowed(area: float, config: DuplicateConfig) -> bool:
    return area >= config.min_mask_area and (
        config.max_mask_area is None or area <= config.max_mask_area
    )


def _stable_id(prefix: str, identifiers: Iterable[str]) -> str:
    encoded = json.dumps(sorted(identifiers), separators=(",", ":"))
    digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:16]
    return f"{prefix}-{digest}"


def _lineage(records: Iterable[MaskRecord]) -> tuple[LineageEntry, ...]:
    entries = {
        (entry.record_id, entry.source, entry.source_feature_id): entry
        for record in records
        for entry in record.complete_lineage()
    }
    return tuple(entries[key] for key in sorted(entries))


def _spatial_order(
    item: DeduplicatedMask | InstallationCandidate,
) -> tuple[object, ...]:
    minx, miny, maxx, maxy = item.geometry.bounds
    identifier = (
        item.mask_id
        if isinstance(item, DeduplicatedMask)
        else item.installation_id
    )
    return minx, miny, maxx, maxy, identifier


def deduplicate_masks(
    records: Iterable[MaskRecord],
    *,
    config: DuplicateConfig | None = None,
) -> list[DeduplicatedMask]:
    """Cluster duplicates globally with STRtree and select representatives.

    No seed partition is applied, so overlapping records from different seeds
    are considered together. Selection prefers a higher explicit score, then a
    larger geometry, then the stable record identifier.
    """
    options = config or DuplicateConfig()
    options.validate()
    ordered = sorted(records, key=lambda item: item.record_id)
    if not ordered:
        return []
    if len({item.record_id for item in ordered}) != len(ordered):
        raise ValueError("Mask record_id values must be unique")
    reference_crs = CRS.from_user_input(ordered[0].crs)
    if any(
        not reference_crs.equals(CRS.from_user_input(item.crs))
        for item in ordered
    ):
        raise ValueError("All masks must use the same CRS before deduplication")
    if any(item.geometry.is_empty or item.geometry.area <= 0 for item in ordered):
        raise ValueError("Masks must contain non-empty polygonal geometry")

    parents = _DisjointSet(len(ordered))
    tree = STRtree([item.geometry for item in ordered])
    links: list[DuplicateLink] = []
    for first_index, first in enumerate(ordered):
        if not _area_allowed(float(first.geometry.area), options):
            continue
        for raw_second_index in tree.query(first.geometry, predicate="intersects"):
            second_index = int(raw_second_index)
            if second_index <= first_index:
                continue
            second = ordered[second_index]
            if not _area_allowed(float(second.geometry.area), options):
                continue
            iou, iom, intersection, area_ratio = overlap_metrics(
                first.geometry,
                second.geometry,
            )
            if (
                intersection > 0
                and intersection >= options.min_intersection_area
                and area_ratio <= options.max_area_ratio
                and (iou >= options.iou_threshold or iom >= options.iom_threshold)
            ):
                parents.union(first_index, second_index)
                links.append(
                    DuplicateLink(
                        first_id=first.record_id,
                        second_id=second.record_id,
                        iou=iou,
                        iom=iom,
                        intersection_area=intersection,
                        area_ratio=area_ratio,
                    )
                )

    components: dict[int, list[MaskRecord]] = defaultdict(list)
    for index, record in enumerate(ordered):
        components[parents.root(index)].append(record)
    results: list[DeduplicatedMask] = []
    for component in components.values():
        member_ids = tuple(sorted(item.record_id for item in component))
        representative = min(
            component,
            key=lambda item: (
                item.score is None,
                -(item.score if item.score is not None else 0.0),
                -float(item.geometry.area),
                item.record_id,
            ),
        )
        member_set = set(member_ids)
        component_links = tuple(
            sorted(
                (
                    link
                    for link in links
                    if link.first_id in member_set and link.second_id in member_set
                ),
                key=lambda link: (link.first_id, link.second_id),
            )
        )
        results.append(
            DeduplicatedMask(
                mask_id=_stable_id("dedup", member_ids),
                representative=representative,
                member_ids=member_ids,
                lineage=_lineage(component),
                duplicate_links=component_links,
            )
        )
    return sorted(results, key=_spatial_order)


def _part_id(part: _InstallationPart) -> str:
    if isinstance(part, DeduplicatedMask):
        return part.mask_id
    if isinstance(part, MaskRecord):
        return part.record_id
    raise TypeError(f"Unsupported installation part: {type(part).__name__}")


def _part_lineage(part: _InstallationPart) -> tuple[LineageEntry, ...]:
    if isinstance(part, DeduplicatedMask):
        return part.lineage
    if isinstance(part, MaskRecord):
        return part.complete_lineage()
    raise TypeError(f"Unsupported installation part: {type(part).__name__}")


def group_installations(
    parts: Iterable[MaskRecord | DeduplicatedMask],
    *,
    max_gap: float,
) -> list[InstallationCandidate]:
    """Group nearby parts and union only their original geometries.

    ``max_gap`` is measured in the common CRS units. Buffers are used only for
    STRtree candidate lookup and are never included in output geometry.
    """
    if max_gap < 0:
        raise ValueError("max_gap cannot be negative")
    ordered = sorted(parts, key=_part_id)
    if not ordered:
        return []
    reference_crs = CRS.from_user_input(ordered[0].crs)
    if any(
        not reference_crs.equals(CRS.from_user_input(item.crs))
        for item in ordered
    ):
        raise ValueError("All installation parts must use the same CRS")

    parents = _DisjointSet(len(ordered))
    tree = STRtree([item.geometry for item in ordered])
    for first_index, first in enumerate(ordered):
        search_geometry = (
            first.geometry.buffer(max_gap) if max_gap > 0 else first.geometry
        )
        for raw_second_index in tree.query(search_geometry, predicate="intersects"):
            second_index = int(raw_second_index)
            if second_index <= first_index:
                continue
            if first.geometry.distance(ordered[second_index].geometry) <= max_gap:
                parents.union(first_index, second_index)

    components: dict[
        int,
        list[MaskRecord | DeduplicatedMask],
    ] = defaultdict(list)
    for index, part in enumerate(ordered):
        components[parents.root(index)].append(part)
    results: list[InstallationCandidate] = []
    for component in components.values():
        part_ids = tuple(sorted(_part_id(item) for item in component))
        geometry = unary_union([item.geometry for item in component])
        lineage_entries = {
            (entry.record_id, entry.source, entry.source_feature_id): entry
            for item in component
            for entry in _part_lineage(item)
        }
        results.append(
            InstallationCandidate(
                installation_id=_stable_id("installation", part_ids),
                geometry=geometry,
                crs=ordered[0].crs,
                part_ids=part_ids,
                lineage=tuple(
                    lineage_entries[key] for key in sorted(lineage_entries)
                ),
                properties={
                    "part_count": len(component),
                    "area": float(geometry.area),
                },
            )
        )
    return sorted(results, key=_spatial_order)
