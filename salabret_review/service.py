"""Review lifecycle, CRS normalization, and export service."""

from __future__ import annotations

import json
import math
import uuid
from pathlib import Path
from typing import Any, Iterable, Sequence

from pyproj import CRS, Transformer
from shapely import make_valid, to_wkb
from shapely.affinity import rotate, scale as scale_geometry, translate
from shapely.geometry import GeometryCollection, MultiPolygon, Polygon, mapping
from shapely.geometry.base import BaseGeometry
from shapely.ops import transform as transform_geometry, unary_union
from salabret_provenance import export_attribution

from .export import (
    review_feature_collection,
    validate_export_topology,
    write_review_geopackage,
)
from .models import Collection, GeometryProposal, ImportItem, Reviewer, ReviewItem
from .repository import (
    ALL_REVIEW_POLICY,
    MANAGED_REVIEW_POLICY,
    GeoPackageReviewRepository,
    ItemNotFoundError,
)


def _crs(value: str) -> CRS:
    try:
        return CRS.from_user_input(value)
    except Exception as error:
        raise ValueError(f"Invalid or missing CRS: {value!r}") from error


def _polygonal_geometry(geometry: BaseGeometry) -> BaseGeometry:
    if geometry.is_empty:
        raise ValueError("Geometry cannot be empty")
    if not geometry.is_valid:
        geometry = make_valid(geometry)
    if isinstance(geometry, (Polygon, MultiPolygon)) and geometry.area > 0:
        return geometry
    if isinstance(geometry, GeometryCollection):
        polygons = [
            part
            for part in geometry.geoms
            if isinstance(part, (Polygon, MultiPolygon)) and part.area > 0
        ]
        if polygons:
            return unary_union(polygons)
    raise ValueError("Review geometry must contain polygonal area")


def _transform_geometry(
    geometry: BaseGeometry,
    source_crs: str,
    target_crs: str,
) -> BaseGeometry:
    source = _crs(source_crs)
    target = _crs(target_crs)
    geometry = _polygonal_geometry(geometry)
    if source.equals(target):
        return geometry
    transformer = Transformer.from_crs(source, target, always_xy=True)
    return _polygonal_geometry(
        transform_geometry(transformer.transform, geometry)
    )


def _sort_key(geometry: BaseGeometry, item_id: str) -> str:
    minx, miny, maxx, maxy = geometry.bounds
    return ":".join(
        [
            f"{minx:+030.9f}",
            f"{miny:+030.9f}",
            f"{maxx:+030.9f}",
            f"{maxy:+030.9f}",
            item_id,
        ]
    )


def _area_m2(geometry: BaseGeometry, working_crs: str) -> float:
    """Calculate geometry area in square metres for projected or geographic CRS."""
    crs = _crs(working_crs)
    if crs.is_projected:
        factor = crs.axis_info[0].unit_conversion_factor if crs.axis_info else 1.0
        return float(geometry.area) * factor * factor
    geod = crs.get_geod()
    area, _ = geod.geometry_area_perimeter(geometry)
    return abs(float(area))


def _vertex_count(geometry: BaseGeometry) -> int:
    polygons = [geometry] if isinstance(geometry, Polygon) else geometry.geoms
    return sum(
        len(ring.coords) - 1
        for polygon in polygons
        for ring in (polygon.exterior, *polygon.interiors)
    )


def _simplification_limit(geometry: BaseGeometry) -> tuple[float, BaseGeometry]:
    minx, miny, maxx, maxy = geometry.bounds
    tolerance = math.hypot(maxx - minx, maxy - miny)
    return tolerance, geometry.simplify(tolerance, preserve_topology=True)


def _simplify_to_vertices(geometry: BaseGeometry, maximum: int) -> BaseGeometry:
    if _vertex_count(geometry) <= maximum:
        return geometry
    upper, simplified = _simplification_limit(geometry)
    lower = 0.0
    if _vertex_count(simplified) > maximum:
        raise ValueError(
            "No es pot arribar a eixe màxim conservant les parts i els forats. "
            "Prova més vèrtexs o un rectangle."
        )
    for _ in range(24):
        tolerance = (lower + upper) / 2
        candidate = geometry.simplify(tolerance, preserve_topology=True)
        if _vertex_count(candidate) <= maximum:
            upper, simplified = tolerance, candidate
        else:
            lower = tolerance
    return simplified


def _resolved_properties(item: ReviewItem) -> str:
    """Serialize item properties after clearing pending follow-up markers."""
    return json.dumps(_properties_without_follow_up(item), sort_keys=True)


def _properties_without_follow_up(item: ReviewItem) -> dict[str, Any]:
    properties = dict(item.properties)
    properties.pop("review_follow_up", None)
    properties.pop("review_follow_up_note", None)
    return properties


def _l_template(geometry: BaseGeometry) -> BaseGeometry:
    """Build an area-matched, centred L aligned with the oriented bounding box."""
    p0, p1, _, p3, _ = geometry.minimum_rotated_rectangle.exterior.coords
    x, y = p0
    arm = Polygon([
        (x + a * (p1[0] - x) + b * (p3[0] - x), y + a * (p1[1] - y) + b * (p3[1] - y))
        for a, b in ((0, 0), (1, 0), (1, .5), (.5, .5), (.5, 1), (0, 1))
    ])
    return _fit_template(arm, geometry)


_ORIENTED_TEMPLATES = {
    "triangle_equilateral": ((0, 0), (1, 0), (0.5, math.sqrt(3) / 2)),
    "triangle_isosceles": ((0, 0), (1, 0), (0.5, 0.55)),
    "triangle_right": ((0, 0), (1, 0), (0, 0.65)),
    "triangle_scalene": ((0, 0), (1, 0), (0.28, 0.65)),
    "hexagon": tuple(
        (math.cos(math.tau * vertex / 6), math.sin(math.tau * vertex / 6))
        for vertex in range(6)
    ),
}


def _fit_template(template: Polygon, target: BaseGeometry) -> BaseGeometry:
    center, destination = template.centroid, target.centroid
    factor = math.sqrt(target.area / template.area)
    return translate(scale_geometry(template, factor, factor, origin=center),
                     destination.x - center.x, destination.y - center.y)


def _oriented_template(geometry: BaseGeometry, operation: str) -> BaseGeometry:
    p0, p1, p2, _, _ = geometry.minimum_rotated_rectangle.exterior.coords
    start, end = (p0, p1) if math.dist(p0, p1) >= math.dist(p1, p2) else (p1, p2)
    heading = math.atan2(end[1] - start[1], end[0] - start[0])
    template = rotate(Polygon(_ORIENTED_TEMPLATES[operation]), heading, use_radians=True)
    return _fit_template(template, geometry)


def _validate_export_collection(
    collection: Collection,
    *,
    reviewed_only: bool,
) -> None:
    """Require explicit completed review before exporting proposal masks."""
    if collection.purpose not in {"mask_output", "proposal_triage"}:
        raise ValueError(f"Unsupported export collection: {collection.purpose}")
    if collection.purpose == "proposal_triage" and not reviewed_only:
        raise ValueError("Proposal mask export requires reviewed_only=true")


class ReviewService:
    """Coordinate validation and auditable review mutations."""

    def __init__(self, repository: GeoPackageReviewRepository) -> None:
        self.repository = repository

    def _require_single_review(self, collection_id: str) -> Collection:
        """Reject legacy mutations that would bypass managed assignments."""
        collection = self.repository.get_collection(collection_id)
        if collection.review_policy != "single":
            raise ValueError(
                "This collection uses independent review assignments; "
                "submit the assigned review instead"
            )
        return collection

    def create_reviewer(self, display_name: str) -> Reviewer:
        """Register a reviewer name for this portable GeoPackage."""
        normalized = " ".join(display_name.split())
        if not normalized:
            raise ValueError("Reviewer name is required")
        if len(normalized) > 120:
            raise ValueError("Reviewer name cannot exceed 120 characters")
        return self.repository.create_reviewer(
            reviewer_id=f"reviewer-{uuid.uuid4().hex[:12]}",
            display_name=normalized,
        )

    def delete_reviewer(self, reviewer_id: str) -> None:
        """Delete a reviewer that has not received any assignment."""
        if not reviewer_id.strip():
            raise ValueError("Reviewer identifier is required")
        self.repository.delete_reviewer(reviewer_id)

    def configure_review_workflow(
        self,
        collection_id: str,
        reviewer_ids: Sequence[str],
    ) -> Collection:
        """Start balanced double review with a rotating third adjudicator."""
        collection = self.repository.get_collection(collection_id)
        if collection.purpose != "mask_output":
            raise ValueError("Managed review is only supported for mask outputs")
        return self.repository.configure_review_workflow(
            collection_id,
            reviewer_ids,
        )

    def reviewer_feature_collection(
        self,
        collection_id: str,
        reviewer_id: str,
    ) -> dict[str, Any]:
        """Serialize one reviewer's queue without exposing peer decisions."""
        queue = self.repository.reviewer_queue(collection_id, reviewer_id)
        document = self.feature_collection(
            collection_id,
            [item for item, _details in queue],
        )
        details_by_id = {item.item_id: details for item, details in queue}
        for feature in document["features"]:
            properties = feature["properties"]
            details = details_by_id[str(properties["_review_item_id"])]
            if (
                details["policy"] == ALL_REVIEW_POLICY
                and properties.get("review_contribution_reviewer_id")
                != reviewer_id
            ):
                for key in tuple(properties):
                    if key.startswith("review_contribution"):
                        properties.pop(key)
            properties.update(
                {
                    "_review_workflow_policy": details["policy"],
                    "_review_workflow_state": details["state"],
                    "_review_reviewer_id": details["reviewer_id"],
                    "_review_reviewer_name": details["reviewer_name"],
                    "_review_assignment_id": details["assignment_id"],
                    "_review_round_no": details.get("round_no", 1),
                    "_review_assignment_version": details[
                        "assignment_version"
                    ],
                    "_review_assignment_role": details["assignment_role"],
                    "_review_assignment_state": details["assignment_state"],
                    "_review_own_decision": details["own_decision"],
                    "_review_own_removal_reason": details["own_removal_reason"],
                }
            )
            if details["policy"] == MANAGED_REVIEW_POLICY:
                properties.update(
                    {
                        "_review_primary_count": details["primary_review_count"],
                        "_review_final_decision": details["final_decision"],
                        "_review_resolution": details["resolution"],
                        "_review_finalized_at": details["finalized_at"],
                    }
                )
            if "primary_reviews" in details:
                properties["_review_primary_reviews"] = details[
                    "primary_reviews"
                ]
        return document

    def submit_reviews(
        self,
        collection_id: str,
        reviewer_id: str,
        submissions: Sequence[dict[str, Any]],
        *,
        decision: str,
        reason: str | None = None,
        category: str | None = None,
        note: str | None = None,
    ) -> dict[str, Any]:
        """Persist one reviewer's independent decisions atomically."""
        self.repository.submit_reviews(
            collection_id,
            reviewer_id,
            submissions,
            decision=decision,
            removal_reason=reason,
            follow_up_category=category,
            note=note,
        )
        return self.reviewer_feature_collection(collection_id, reviewer_id)

    def create_collection(
        self,
        name: str,
        *,
        working_crs: str,
        wms: dict[str, Any] | None = None,
        collection_id: str | None = None,
        purpose: str = "mask_output",
    ) -> Collection:
        """Create a collection with an explicit valid working CRS."""
        if not name.strip():
            raise ValueError("Collection name is required")
        normalized_crs = _crs(working_crs).to_string()
        descriptor = dict(wms or {})
        json.dumps(descriptor, allow_nan=False)
        identifier = collection_id or str(uuid.uuid4())
        if not identifier.strip():
            raise ValueError("Collection identifier cannot be blank")
        if purpose not in {"mask_output", "proposal_triage"}:
            raise ValueError(f"Unsupported review collection purpose: {purpose}")
        return self.repository.create_collection(
            collection_id=identifier,
            name=name.strip(),
            working_crs=normalized_crs,
            wms=descriptor,
            purpose=purpose,
        )

    def import_items(
        self,
        collection_id: str,
        items: Iterable[ImportItem],
        *,
        source_crs: str,
    ) -> list[ReviewItem]:
        """Import source items as included but pending review records."""
        collection = self._require_single_review(collection_id)
        prepared = []
        seen: set[str] = set()
        for item in items:
            item_id = str(item.item_id)
            if not item_id or item_id in seen:
                raise ValueError(
                    "Imported item identifiers must be non-empty and unique"
                )
            seen.add(item_id)
            geometry = _transform_geometry(
                item.geometry,
                source_crs,
                collection.working_crs,
            )
            properties = {
                **item.properties,
                "area_m2": _area_m2(geometry, collection.working_crs),
            }
            json.dumps(properties, allow_nan=False)
            prepared.append(
                {
                    "item_id": item_id,
                    "geometry_wkb": to_wkb(geometry),
                    "properties": properties,
                    "source_id": item.source_id or item_id,
                    "decision": "include",
                    "review_state": "pending",
                    "sort_key": _sort_key(geometry, item_id),
                }
            )
        prepared.sort(key=lambda row: (row["sort_key"], row["item_id"]))
        return self.repository.insert_items(
            collection_id,
            prepared,
            action="imported",
        )

    def accept(
        self,
        collection_id: str,
        item_id: str,
        *,
        expected_version: int,
    ) -> ReviewItem:
        """Mark an item included and reviewed using optimistic locking."""
        self._require_single_review(collection_id)
        current = self.repository.get_item(collection_id, item_id)
        return self.repository.update_item(
            collection_id,
            item_id,
            expected_version=expected_version,
            action="accepted",
            changes={
                "decision": "include",
                "review_state": "reviewed",
                "removal_reason": None,
                "properties_json": _resolved_properties(current),
            },
        )

    def remove(
        self,
        collection_id: str,
        item_id: str,
        *,
        reason: str,
        expected_version: int,
    ) -> ReviewItem:
        """Soft-remove an item; a non-blank reason is mandatory."""
        self._require_single_review(collection_id)
        normalized_reason = reason.strip()
        if not normalized_reason:
            raise ValueError("A removal reason is required")
        current = self.repository.get_item(collection_id, item_id)
        return self.repository.update_item(
            collection_id,
            item_id,
            expected_version=expected_version,
            action="removed",
            changes={
                "decision": "remove",
                "review_state": "reviewed",
                "removal_reason": normalized_reason,
                "properties_json": _resolved_properties(current),
            },
            payload={"reason": normalized_reason},
        )

    def restore(
        self,
        collection_id: str,
        item_id: str,
        *,
        expected_version: int,
    ) -> ReviewItem:
        """Restore a soft-removed item as included and pending acceptance."""
        self._require_single_review(collection_id)
        current = self.repository.get_item(collection_id, item_id)
        return self.repository.update_item(
            collection_id,
            item_id,
            expected_version=expected_version,
            action="restored",
            changes={
                "decision": "include",
                "review_state": "pending",
                "removal_reason": None,
                "properties_json": _resolved_properties(current),
            },
        )

    def flag_for_follow_up(
        self,
        collection_id: str,
        item_id: str,
        *,
        category: str,
        note: str | None,
        expected_version: int,
    ) -> ReviewItem:
        """Keep an item pending and record why additional evidence is needed."""
        self._require_single_review(collection_id)
        normalized_category = category.strip().lower()
        allowed = {"documentation", "fieldwork", "general"}
        if normalized_category not in allowed:
            raise ValueError(
                "Follow-up category must be documentation, fieldwork, or general"
            )
        normalized_note = note.strip() if note is not None else ""
        current = self.repository.get_item(collection_id, item_id)
        properties = {
            **current.properties,
            "review_follow_up": normalized_category,
            "review_follow_up_note": normalized_note or None,
        }
        return self.repository.update_item(
            collection_id,
            item_id,
            expected_version=expected_version,
            action="flagged_for_follow_up",
            changes={
                "decision": "include",
                "review_state": "pending",
                "removal_reason": None,
                "properties_json": json.dumps(properties, sort_keys=True),
            },
            payload={
                "category": normalized_category,
                "note": normalized_note or None,
            },
        )

    def review_many(
        self,
        collection_id: str,
        item_versions: Sequence[tuple[str, int]],
        *,
        action: str,
        reason: str | None = None,
        category: str | None = None,
        note: str | None = None,
    ) -> list[ReviewItem]:
        """Apply one audited review decision atomically to multiple items."""
        self._require_single_review(collection_id)
        if not item_versions:
            raise ValueError("At least one review item is required")
        item_ids = [item_id for item_id, _ in item_versions]
        if any(not item_id.strip() for item_id in item_ids):
            raise ValueError("Review item identifiers cannot be blank")
        if len(set(item_ids)) != len(item_ids):
            raise ValueError("Review item identifiers must be unique")
        if action not in {"accept", "remove", "restore", "follow-up"}:
            raise ValueError(f"Unsupported batch review action: {action}")

        normalized_reason = (reason or "").strip()
        if action == "remove" and not normalized_reason:
            raise ValueError("A removal reason is required")
        normalized_category = (category or "").strip().lower()
        allowed_categories = {"documentation", "fieldwork", "general"}
        if action == "follow-up" and normalized_category not in allowed_categories:
            raise ValueError(
                "Follow-up category must be documentation, fieldwork, or general"
            )
        normalized_note = note.strip() if note is not None else ""

        current_by_id = {
            item.item_id: item
            for item in self.repository.list_items(collection_id)
        }
        updates = []
        for item_id, expected_version in item_versions:
            current = current_by_id.get(item_id)
            if current is None:
                current = self.repository.get_item(collection_id, item_id)
            if action == "accept":
                update_action = "accepted"
                changes = {
                    "decision": "include",
                    "review_state": "reviewed",
                    "removal_reason": None,
                    "properties_json": _resolved_properties(current),
                }
                payload = None
            elif action == "remove":
                update_action = "removed"
                changes = {
                    "decision": "remove",
                    "review_state": "reviewed",
                    "removal_reason": normalized_reason,
                    "properties_json": _resolved_properties(current),
                }
                payload = {"reason": normalized_reason}
            elif action == "restore":
                update_action = "restored"
                changes = {
                    "decision": "include",
                    "review_state": "pending",
                    "removal_reason": None,
                    "properties_json": _resolved_properties(current),
                }
                payload = None
            else:
                update_action = "flagged_for_follow_up"
                properties = {
                    **current.properties,
                    "review_follow_up": normalized_category,
                    "review_follow_up_note": normalized_note or None,
                }
                changes = {
                    "decision": "include",
                    "review_state": "pending",
                    "removal_reason": None,
                    "properties_json": json.dumps(properties, sort_keys=True),
                }
                payload = {
                    "category": normalized_category,
                    "note": normalized_note or None,
                }
            updates.append(
                {
                    "item_id": item_id,
                    "expected_version": expected_version,
                    "action": update_action,
                    "changes": changes,
                    "payload": payload,
                }
            )
        return self.repository.update_items(collection_id, updates)

    def undo_many(
        self,
        collection_id: str,
        item_versions: Sequence[tuple[str, int]],
    ) -> list[ReviewItem]:
        """Restore previous snapshots as new audited item versions."""
        self._require_single_review(collection_id)
        if not item_versions:
            raise ValueError("At least one review item is required")
        item_ids = [item_id for item_id, _ in item_versions]
        if any(not item_id.strip() for item_id in item_ids):
            raise ValueError("Review item identifiers cannot be blank")
        if len(set(item_ids)) != len(item_ids):
            raise ValueError("Review item identifiers must be unique")

        current_by_id = {
            item.item_id: item
            for item in self.repository.list_items(collection_id)
        }
        versions_by_key = {
            (version.item_id, version.version): version
            for version in self.repository.list_versions(collection_id)
        }
        events_by_key = {
            (event.item_id, event.version): event
            for event in self.repository.list_audit_events(collection_id)
            if event.item_id is not None and event.version is not None
        }

        def predecessor(item_id: str, version: int) -> int | None:
            candidate = version
            visited = set()
            while candidate > 1:
                if candidate in visited:
                    raise ValueError(f"Invalid undo history for item: {item_id}")
                visited.add(candidate)
                record = versions_by_key[(item_id, candidate)]
                if record.action != "undone":
                    return candidate - 1
                event = events_by_key.get((item_id, candidate))
                target = event.payload.get("target_version") if event else None
                if not isinstance(target, int) or target < 1:
                    raise ValueError(f"Invalid undo history for item: {item_id}")
                candidate = target
            return None

        updates = []
        for item_id, expected_version in item_versions:
            current = current_by_id.get(item_id)
            if current is None:
                current = self.repository.get_item(collection_id, item_id)
            target_version = predecessor(item_id, current.version)
            if target_version is None:
                raise ValueError(f"No earlier version to undo for item: {item_id}")
            target = versions_by_key[(item_id, target_version)]
            geometry_changed = not current.geometry.equals_exact(
                target.geometry,
                tolerance=0,
            )
            changes: dict[str, Any] = {
                "properties_json": json.dumps(target.properties, sort_keys=True),
                "source_id": target.source_id,
                "decision": target.decision,
                "review_state": target.review_state,
                "removal_reason": target.removal_reason,
                "sort_key": _sort_key(target.geometry, item_id),
            }
            if geometry_changed:
                changes["geometry_wkb"] = to_wkb(target.geometry)
            updates.append(
                {
                    "item_id": item_id,
                    "expected_version": expected_version,
                    "action": "undone",
                    "changes": changes,
                    "payload": {
                        "target_version": target_version,
                        "undone_version": current.version,
                        "undone_action": current.last_action,
                        "next_target_version": predecessor(
                            item_id,
                            target_version,
                        ),
                        "geometry_restored": geometry_changed,
                    },
                }
            )
        return self.repository.update_items(collection_id, updates)

    def edit_geometry(
        self,
        collection_id: str,
        item_id: str,
        geometry: BaseGeometry,
        *,
        geometry_crs: str,
        expected_version: int,
    ) -> ReviewItem:
        """Replace geometry after transforming it to collection working CRS."""
        return self.edit_geometries(
            collection_id,
            [(item_id, expected_version, geometry)],
            geometry_crs=geometry_crs,
        )[0]

    def edit_geometries(
        self,
        collection_id: str,
        edits: Sequence[tuple[str, int, BaseGeometry | None]],
        *,
        geometry_crs: str,
        accept: bool = False,
    ) -> list[ReviewItem]:
        """Replace geometries and optionally accept the whole selection in one transaction."""
        if not edits:
            raise ValueError("At least one geometry edit is required")
        item_ids = [item_id for item_id, _, _ in edits]
        if any(not item_id.strip() for item_id in item_ids):
            raise ValueError("Edited item identifiers cannot be blank")
        if len(set(item_ids)) != len(item_ids):
            raise ValueError("Edited item identifiers must be unique")
        collection = self._require_single_review(collection_id)
        if collection.purpose == "proposal_triage":
            raise ValueError("Proposal triage geometries are immutable")
        current_by_id = {
            item.item_id: item
            for item in self.repository.list_items(collection_id)
        }
        updates = []
        for item_id, expected_version, geometry in edits:
            current = current_by_id.get(item_id)
            if current is None:
                current = self.repository.get_item(collection_id, item_id)
            changes: dict[str, Any] = {
                "decision": "include",
                "review_state": "reviewed" if accept else "pending",
                "removal_reason": None,
            }
            properties = _properties_without_follow_up(current) if accept else dict(current.properties)
            payload = None
            action = "accepted"
            if geometry is not None:
                normalized = _transform_geometry(geometry, geometry_crs, collection.working_crs)
                action = "geometry_edited"
                properties["area_m2"] = _area_m2(normalized, collection.working_crs)
                changes.update(
                    geometry_wkb=to_wkb(normalized), sort_key=_sort_key(normalized, item_id),
                )
                payload = {
                    "old_geometry_wkb_hex": to_wkb(current.geometry).hex(),
                    "new_geometry_wkb_hex": to_wkb(normalized).hex(),
                    "input_crs": _crs(geometry_crs).to_string(),
                }
                if accept:
                    payload["accepted"] = True
            elif not accept:
                raise ValueError("Geometry is required unless accepting the unchanged item.")
            changes["properties_json"] = json.dumps(properties, sort_keys=True)
            updates.append({
                "item_id": item_id, "expected_version": expected_version,
                "action": action, "changes": changes, "payload": payload,
            })
        return self.repository.update_items(collection_id, updates)

    def propose_geometry_edits(
        self,
        collection_id: str,
        reviewer_id: str,
        edits: Sequence[tuple[str, int, BaseGeometry]],
        *,
        geometry_crs: str,
    ) -> list[GeometryProposal]:
        """Store attributed geometry edits without changing canonical masks."""
        if not edits:
            raise ValueError("At least one geometry edit is required")
        collection = self.repository.get_collection(collection_id)
        if collection.review_policy == "single":
            raise ValueError("Geometry proposals require independent review")
        proposals = []
        for item_id, expected_version, geometry in edits:
            current = self.repository.get_item(collection_id, item_id)
            normalized = _transform_geometry(
                geometry,
                geometry_crs,
                collection.working_crs,
            )
            proposals.append(
                {
                    "proposal_id": f"proposal-{uuid.uuid4().hex}",
                    "kind": "edit",
                    "source_item_id": item_id,
                    "base_item_version": expected_version,
                    "geometry_wkb": to_wkb(normalized),
                    "properties": {
                        **current.properties,
                        "area_m2": _area_m2(
                            normalized,
                            collection.working_crs,
                        ),
                    },
                }
            )
        return self.repository.create_geometry_proposals(
            collection_id,
            reviewer_id,
            proposals,
        )

    def propose_new_geometry(
        self,
        collection_id: str,
        reviewer_id: str,
        geometry: BaseGeometry,
        *,
        geometry_crs: str,
        properties: dict[str, Any] | None = None,
    ) -> GeometryProposal:
        """Store one attributed new-mask proposal for later consolidation."""
        collection = self.repository.get_collection(collection_id)
        if collection.review_policy == "single":
            raise ValueError("Geometry proposals require independent review")
        normalized = _transform_geometry(
            geometry,
            geometry_crs,
            collection.working_crs,
        )
        attributes = dict(properties or {})
        attributes["area_m2"] = _area_m2(normalized, collection.working_crs)
        return self.repository.create_geometry_proposals(
            collection_id,
            reviewer_id,
            [
                {
                    "proposal_id": f"proposal-{uuid.uuid4().hex}",
                    "kind": "new",
                    "source_item_id": None,
                    "base_item_version": None,
                    "geometry_wkb": to_wkb(normalized),
                    "properties": attributes,
                }
            ],
        )[0]

    def geometry_proposal_feature_collection(
        self,
        collection_id: str,
        proposals: Iterable[GeometryProposal],
    ) -> dict[str, Any]:
        """Serialize geometry proposals as reviewer-attributed RFC 7946 features."""
        collection = self.repository.get_collection(collection_id)
        transformer = Transformer.from_crs(
            _crs(collection.working_crs),
            CRS.from_epsg(4326),
            always_xy=True,
        )
        return {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "id": proposal.proposal_id,
                    "geometry": mapping(
                        transform_geometry(
                            transformer.transform,
                            proposal.geometry,
                        )
                    ),
                    "properties": {
                        **proposal.properties,
                        "_proposal_id": proposal.proposal_id,
                        "_proposal_kind": proposal.kind,
                        "_proposal_state": proposal.state,
                        "_proposal_source_item_id": proposal.source_item_id,
                        "_proposal_base_item_version": proposal.base_item_version,
                        "_proposal_reviewer_id": proposal.reviewer_id,
                        "_proposal_reviewer_name": proposal.reviewer_name,
                        "_proposal_created_at": proposal.created_at,
                    },
                }
                for proposal in proposals
            ],
        }

    def resolve_geometry_proposal(
        self,
        collection_id: str,
        proposal_id: str,
        resolver_id: str,
        *,
        accept: bool,
    ) -> GeometryProposal:
        """Resolve one proposal and materialize accepted geometry for revalidation."""
        proposals = self.repository.list_geometry_proposals(
            collection_id,
            proposal_ids=[proposal_id],
        )
        if not proposals:
            raise ItemNotFoundError(f"Geometry proposal not found: {proposal_id}")
        proposal = proposals[0]
        materialized_item_id = None
        if proposal.kind == "new":
            suffix = proposal.proposal_id.removeprefix("proposal-")
            materialized_item_id = f"contribution-{suffix}"
        return self.repository.resolve_geometry_proposal(
            collection_id,
            proposal_id,
            resolver_id,
            accept=accept,
            materialized_item_id=materialized_item_id,
            sort_key=_sort_key(
                proposal.geometry,
                materialized_item_id or str(proposal.source_item_id),
            ),
        )

    def create_manual(
        self,
        collection_id: str,
        geometry: BaseGeometry,
        *,
        geometry_crs: str,
        properties: dict[str, Any] | None = None,
        item_id: str | None = None,
        accept: bool = False,
    ) -> ReviewItem:
        """Create a manual item, optionally marking it reviewed in the same write."""
        collection = self._require_single_review(collection_id)
        if collection.purpose == "proposal_triage":
            raise ValueError("Manual geometries are disabled for proposal triage")
        normalized = _transform_geometry(
            geometry,
            geometry_crs,
            collection.working_crs,
        )
        identifier = item_id or f"manual-{uuid.uuid4()}"
        if not identifier.strip():
            raise ValueError("Manual item identifier cannot be blank")
        attributes = dict(properties or {})
        attributes["area_m2"] = _area_m2(normalized, collection.working_crs)
        json.dumps(attributes, allow_nan=False)
        return self.repository.insert_items(
            collection_id,
            [
                {
                    "item_id": identifier,
                    "geometry_wkb": to_wkb(normalized),
                    "properties": attributes,
                    "source_id": None,
                    "decision": "include",
                    "review_state": "reviewed" if accept else "pending",
                    "sort_key": _sort_key(normalized, identifier),
                }
            ],
            action="manual_created",
        )[0]

    def preview_geometry(
        self,
        collection_id: str,
        geometry: BaseGeometry,
        *,
        operation: str,
        maximum_vertices: int | None = None,
        angle: float | None = None,
        buffer_distance_m: float | None = None,
    ) -> dict[str, Any]:
        """Return a WGS84 editing preview without changing any stored item."""
        crs = self.repository.get_collection(collection_id).working_crs
        needs_metric_shape = (
            operation in {"l_shape", "rotate", "mirror", "buffer"}
            or operation in _ORIENTED_TEMPLATES
        )
        if needs_metric_shape and not _crs(crs).is_projected:
            center = _polygonal_geometry(geometry).centroid
            crs = f"+proj=aeqd +lat_0={center.y} +lon_0={center.x} +datum=WGS84 +units=m +type=crs"
        working = _transform_geometry(geometry, "EPSG:4326", crs)
        if operation == "limits":
            _, minimum = _simplification_limit(working)
            return {"minimum_vertices": _vertex_count(minimum), "vertices": _vertex_count(working)}
        if operation == "simplify":
            if type(maximum_vertices) is not int or maximum_vertices < 3:
                raise ValueError("Indica un màxim de 3 vèrtexs o més.")
            result = _simplify_to_vertices(working, maximum_vertices)
            if result is working and isinstance(geometry, (Polygon, MultiPolygon)) and geometry.is_valid:
                return {"geometry": mapping(geometry), "vertices": _vertex_count(geometry)}
        elif operation == "rectangle":
            rectangle = working.minimum_rotated_rectangle
            if not rectangle.area:
                raise ValueError("El contorn no té prou superfície per generar un rectangle.")
            factor = math.sqrt(working.area / rectangle.area)
            result = scale_geometry(
                rectangle, xfact=factor, yfact=factor, origin=rectangle.centroid,
            )
        elif operation == "l_shape":
            result = _l_template(working)
        elif operation in _ORIENTED_TEMPLATES:
            result = _oriented_template(working, operation)
        elif operation == "rotate":
            if type(angle) not in {int, float} or not 0 <= angle <= 360:
                raise ValueError("Indica un angle entre 0 i 360 graus.")
            if angle in (0, 360) and geometry.is_valid and isinstance(geometry, (Polygon, MultiPolygon)):
                return {"geometry": mapping(geometry), "vertices": _vertex_count(geometry)}
            result = rotate(working, -angle, origin=working.centroid)
        elif operation == "mirror":
            result = scale_geometry(working, xfact=-1, yfact=1, origin=working.centroid)
        elif operation == "buffer":
            if buffer_distance_m is None or not math.isfinite(buffer_distance_m) or buffer_distance_m == 0:
                raise ValueError("Cal una distància de canvi vàlida.")
            factor = _crs(crs).axis_info[0].unit_conversion_factor
            result = working.buffer(buffer_distance_m / factor, join_style="mitre")
            if result.is_empty:
                raise ValueError("Amb aquesta reducció desapareix el contorn. Prova amb menys píxels.")
        else:
            raise ValueError("Tria una eina d’edició coneguda.")
        return {
            "geometry": mapping(_transform_geometry(result, crs, "EPSG:4326")),
            "vertices": _vertex_count(result),
        }

    def active_items(
        self,
        collection_id: str,
        *,
        reviewed_only: bool = False,
    ) -> list[ReviewItem]:
        """Return included items, optionally restricted to completed reviews."""
        collection = self.repository.get_collection(collection_id)
        if collection.review_policy in {
            MANAGED_REVIEW_POLICY,
            ALL_REVIEW_POLICY,
        }:
            reviewed_only = True
        return self.repository.list_items(
            collection_id,
            decision="include",
            review_state="reviewed" if reviewed_only else None,
        )

    def feature_collection(
        self,
        collection_id: str,
        items: Iterable[ReviewItem] | None = None,
    ) -> dict[str, Any]:
        """Serialize supplied or all collection items as EPSG:4326 GeoJSON."""
        collection = self.repository.get_collection(collection_id)
        selected = (
            list(items)
            if items is not None
            else self.repository.list_items(collection_id)
        )
        return review_feature_collection(
            selected,
            working_crs=collection.working_crs,
        )

    def export_feature_collection(
        self,
        collection_id: str,
        *,
        reviewed_only: bool = False,
        overlap_area_tolerance: float = 0.0,
        exported_by: str | None = None,
    ) -> dict[str, Any]:
        """Validate active topology and return RFC 7946 GeoJSON."""
        attribution = export_attribution(exported_by) if exported_by is not None else None
        collection = self.repository.get_collection(collection_id)
        _validate_export_collection(collection, reviewed_only=reviewed_only)
        selected = self.active_items(
            collection_id,
            reviewed_only=reviewed_only,
        )
        validate_export_topology(
            selected,
            area_tolerance=overlap_area_tolerance,
        )
        document = review_feature_collection(
            selected,
            working_crs=collection.working_crs,
        )
        if collection.review_policy in {ALL_REVIEW_POLICY, MANAGED_REVIEW_POLICY}:
            authors = self.repository.final_review_authors(collection_id)
            for feature in document['features']:
                feature['properties']['_review_reviewed_by'] = authors.get(feature['id'], [])
        if attribution:
            document['salabret_export'] = {**attribution, 'collection_id': collection_id,
                                          'feature_count': len(selected)}
        return document

    def export_geojson(
        self,
        collection_id: str,
        path: Path,
        *,
        reviewed_only: bool = False,
        overlap_area_tolerance: float = 0.0,
        exported_by: str | None = None,
    ) -> Path:
        """Export active items as EPSG:4326 GeoJSON."""
        document = self.export_feature_collection(
            collection_id, reviewed_only=reviewed_only, exported_by=exported_by,
            overlap_area_tolerance=overlap_area_tolerance,
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(document, indent=2, ensure_ascii=False), encoding='utf-8')
        if exported_by is not None:
            self.repository.record_geojson_export(collection_id, document['salabret_export'])
        return path

    def export_geopackage(
        self,
        collection_id: str,
        path: Path,
        *,
        reviewed_only: bool = False,
        layer: str = "reviewed_installations",
        overlap_area_tolerance: float = 0.0,
        exported_by: str | None = None,
    ) -> Path:
        """Export active items to a working-CRS GeoPackage."""
        collection = self.repository.get_collection(collection_id)
        _validate_export_collection(collection, reviewed_only=reviewed_only)
        return write_review_geopackage(
            self.active_items(collection_id, reviewed_only=reviewed_only),
            path,
            working_crs=collection.working_crs,
            layer=layer,
            overlap_area_tolerance=overlap_area_tolerance,
            attribution=export_attribution(exported_by) if exported_by is not None else None,
        )
