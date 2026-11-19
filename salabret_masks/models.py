"""Data structures shared by mask normalization operations."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from shapely.geometry.base import BaseGeometry


@dataclass(frozen=True)
class LineageEntry:
    """The complete source identity and attributes of an input mask."""

    record_id: str
    source: str
    source_feature_id: str
    seed_id: str | None
    properties: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class MaskRecord:
    """One polygonal mask in an explicit common CRS."""

    record_id: str
    geometry: BaseGeometry
    crs: str
    source: str
    source_feature_id: str
    seed_id: str | None = None
    score: float | None = None
    properties: dict[str, Any] = field(default_factory=dict)
    lineage: tuple[LineageEntry, ...] = ()

    def complete_lineage(self) -> tuple[LineageEntry, ...]:
        """Return supplied lineage or provenance derived from this record."""
        if self.lineage:
            return self.lineage
        return (
            LineageEntry(
                record_id=self.record_id,
                source=self.source,
                source_feature_id=self.source_feature_id,
                seed_id=self.seed_id,
                properties=dict(self.properties),
            ),
        )


@dataclass(frozen=True)
class DuplicateLink:
    """A qualifying pairwise overlap that joined a duplicate cluster."""

    first_id: str
    second_id: str
    iou: float
    iom: float
    intersection_area: float
    area_ratio: float


@dataclass(frozen=True)
class DeduplicatedMask:
    """A deterministic representative and all records it represents."""

    mask_id: str
    representative: MaskRecord
    member_ids: tuple[str, ...]
    lineage: tuple[LineageEntry, ...]
    duplicate_links: tuple[DuplicateLink, ...] = ()

    @property
    def geometry(self) -> BaseGeometry:
        """Return the selected representative geometry."""
        return self.representative.geometry

    @property
    def crs(self) -> str:
        """Return the representative CRS."""
        return self.representative.crs

    @property
    def properties(self) -> dict[str, Any]:
        """Return a copy of the representative properties."""
        return dict(self.representative.properties)


@dataclass(frozen=True)
class InstallationCandidate:
    """Nearby original mask parts grouped without buffered material."""

    installation_id: str
    geometry: BaseGeometry
    crs: str
    part_ids: tuple[str, ...]
    lineage: tuple[LineageEntry, ...]
    properties: dict[str, Any] = field(default_factory=dict)
