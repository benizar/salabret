"""Domain models for persistent geometry review."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from shapely.geometry.base import BaseGeometry


@dataclass(frozen=True)
class Collection:
    """A review collection with one purpose, working CRS, and WMS descriptor."""

    collection_id: str
    name: str
    working_crs: str
    wms: dict[str, Any]
    purpose: str
    created_at: str
    review_policy: str = "single"


@dataclass(frozen=True)
class Reviewer:
    """A named person who can receive persistent review assignments."""

    reviewer_id: str
    display_name: str
    active: bool
    created_at: str


@dataclass(frozen=True)
class ReviewAssignment:
    """One independent primary or adjudication review assignment."""

    assignment_id: int
    collection_id: str
    item_id: str
    round_no: int
    reviewer_id: str
    reviewer_name: str
    role: str
    slot: int
    state: str
    base_item_version: int
    assignment_version: int
    decision: str | None
    removal_reason: str | None
    follow_up_category: str | None
    note: str | None
    assigned_at: str
    submitted_at: str | None


@dataclass(frozen=True)
class ReviewOutcome:
    """The final result produced by agreement or adjudication."""

    collection_id: str
    item_id: str
    round_no: int
    final_decision: str
    resolution: str
    decided_by_assignment_id: int | None
    removal_reason: str | None
    finalized_at: str


@dataclass(frozen=True)
class GeometryProposal:
    """One reviewer-attributed geometry correction or new-mask proposal."""

    proposal_id: str
    collection_id: str
    source_item_id: str | None
    round_no: int
    reviewer_id: str
    reviewer_name: str
    kind: str
    geometry: BaseGeometry
    properties: dict[str, Any]
    base_item_version: int | None
    state: str
    materialized_item_id: str | None
    materialized_item_version: int | None
    created_at: str
    resolved_at: str | None


@dataclass(frozen=True)
class ImportItem:
    """A source geometry presented to the review service for import."""

    item_id: str
    geometry: BaseGeometry
    properties: dict[str, Any] = field(default_factory=dict)
    source_id: str | None = None


@dataclass(frozen=True)
class ReviewItem:
    """The current state of one reviewable geometry."""

    collection_id: str
    item_id: str
    geometry: BaseGeometry
    properties: dict[str, Any]
    source_id: str | None
    decision: str
    review_state: str
    removal_reason: str | None
    version: int
    created_at: str
    updated_at: str
    sort_key: str
    geometry_edited: bool = False
    manually_created: bool = False
    last_action: str = "imported"
    can_undo: bool = False


@dataclass(frozen=True)
class ReviewVersion:
    """One immutable historical state of a reviewable geometry."""

    collection_id: str
    item_id: str
    version: int
    action: str
    geometry: BaseGeometry
    properties: dict[str, Any]
    source_id: str | None
    decision: str
    review_state: str
    removal_reason: str | None
    created_at: str


@dataclass(frozen=True)
class AuditEvent:
    """An immutable mutation event for a collection or review item."""

    event_id: int
    collection_id: str
    item_id: str | None
    action: str
    version: int | None
    payload: dict[str, Any]
    created_at: str
    actor_reviewer_id: str | None = None
    assignment_id: int | None = None


@dataclass(frozen=True)
class TopologyOverlap:
    """One positive-area overlap between active review geometries."""

    first_item_id: str
    second_item_id: str
    intersection_area: float


@dataclass(frozen=True)
class OverlapReport:
    """Deterministic topology findings for an export candidate set."""

    area_tolerance: float
    overlaps: tuple[TopologyOverlap, ...]

    @property
    def is_valid(self) -> bool:
        """Return whether no overlap exceeds the configured tolerance."""
        return not self.overlaps
