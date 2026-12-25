"""Review lifecycle, CRS normalization, and export service."""

from __future__ import annotations

import json
import uuid
from dataclasses import asdict
from pathlib import Path
from typing import Any, Iterable, Sequence

from pyproj import CRS, Transformer
from shapely import to_wkb
from shapely.geometry import mapping
from shapely.geometry.base import BaseGeometry
from shapely.ops import transform as transform_geometry
from salabret_provenance import export_attribution

from .export import (
    review_feature_collection,
    validate_export_topology,
    write_review_geopackage,
)
from .geometry_audit import geometry_audit_payload
from .geometry_tools import (
    GeometryCut,
    area_m2 as _area_m2,
    cut_parts,
    geometry_preview,
    parse_crs as _crs,
    project_geometry as _transform_geometry,
)
from .models import Collection, GeometryProposal, ImportItem, Reviewer, ReviewItem
from .repository import (
    GeoPackageReviewRepository,
    ItemNotFoundError,
    VersionConflictError,
)
from .review_workflow import (
    ALL_REVIEW_POLICY, MANAGED_REVIEW_POLICY, QUEUE_REVIEW_POLICIES, ReviewStrategy,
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


def _resolved_properties(item: ReviewItem) -> str:
    """Serialize item properties after clearing pending follow-up markers."""
    return json.dumps(_properties_without_follow_up(item), sort_keys=True)


def _properties_without_follow_up(item: ReviewItem) -> dict[str, Any]:
    properties = dict(item.properties)
    properties.pop("review_follow_up", None)
    properties.pop("review_follow_up_note", None)
    return properties


def _review_fields(
    action: str,
    reason: str | None,
    category: str | None,
    note: str | None,
) -> tuple[str, dict[str, Any], dict[str, Any]]:
    changes = {"decision": "include", "review_state": "pending", "removal_reason": None}
    if action == "accept":
        return "accepted", {**changes, "review_state": "reviewed"}, {}
    if action == "remove":
        reason = (reason or "").strip()
        if not reason:
            raise ValueError("A removal reason is required")
        return "removed", {"decision": "remove", "review_state": "reviewed", "removal_reason": reason}, {
            "reason": reason,
        }
    if action == "restore":
        return "restored", changes, {}
    if action == "follow-up":
        category = (category or "").strip().lower()
        if category not in {"documentation", "fieldwork", "general"}:
            raise ValueError("Follow-up category must be documentation, fieldwork, or general")
        return "flagged_for_follow_up", changes, {"category": category, "note": (note or "").strip() or None}
    raise ValueError(f"Unsupported batch review action: {action}")


def _decision_properties(item: ReviewItem, payload: dict[str, Any]) -> dict[str, Any]:
    properties = _properties_without_follow_up(item)
    if "category" in payload:
        properties.update(review_follow_up=payload["category"], review_follow_up_note=payload["note"])
    return properties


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

    def create_reviewer(
        self, display_name: str, *, enroll: bool = True, collection_id: str | None = None,
    ) -> Reviewer:
        """Register a reviewer name for this portable GeoPackage."""
        normalized = " ".join(display_name.split())
        if not normalized:
            raise ValueError("Reviewer name is required")
        if len(normalized) > 120:
            raise ValueError("Reviewer name cannot exceed 120 characters")
        return self.repository.create_reviewer(
            reviewer_id=f"reviewer-{uuid.uuid4().hex[:12]}",
            display_name=normalized,
            enroll=enroll,
            collection_id=collection_id,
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
        *,
        policy: str = MANAGED_REVIEW_POLICY,
        batch_size: int | None = None,
    ) -> Collection:
        """Set the review strategy before the first decision in the collection."""
        return self.repository.configure_review_workflow(
            collection_id,
            reviewer_ids,
            policy=policy,
            batch_size=batch_size,
        )

    def claim_review_batch(
        self, collection_id: str, reviewer_id: str, *, include_context: bool = False,
    ) -> dict[str, Any]:
        """Return the number claimed and the reviewer's up-to-date queue."""
        claimed = self.repository.claim_review_batch(collection_id, reviewer_id)
        return {
            "claimed": len(claimed),
            **self.reviewer_feature_collection(collection_id, reviewer_id, include_context=include_context),
        }

    def add_review_pool_member(self, collection_id: str, reviewer_id: str) -> dict[str, Any]:
        """Enrol a helper in an existing pool and return the updated plan."""
        self.repository.add_pool_member(collection_id, reviewer_id)
        return self.repository.workflow_summary(collection_id)

    def reviewer_feature_collection(
        self,
        collection_id: str,
        reviewer_id: str,
        *,
        include_context: bool = False,
    ) -> dict[str, Any]:
        """Serialize the queue, attaching private assignment details only to owned captures."""
        queue = self.repository.reviewer_queue(collection_id, reviewer_id, include_context=include_context)
        document = self.feature_collection(
            collection_id,
            [item for item, _details in queue],
        )
        details_by_id = {item.item_id: details for item, details in queue}
        strategy = ReviewStrategy(self.repository.get_collection(collection_id).review_policy)
        for feature in document["features"]:
            properties = feature["properties"]
            details = details_by_id[str(properties["_review_item_id"])]
            properties["_review_rights"] = asdict(strategy.rights(
                state=details.get("assignment_state"), role=details.get("assignment_role"),
                revisable=bool(details.get("can_revise")),
                authored="policy" not in details and bool(details.get("can_revise")),
            ))
            if details.get("can_revise"):
                properties["_review_can_revise"] = True
                properties["_review_assignment_version"] = details["assignment_version"]
            if "policy" not in details:
                continue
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
        update_action, changes, payload = _review_fields(action, reason, category, note)
        current_by_id = {
            item.item_id: item
            for item in self.repository.list_items(collection_id)
        }
        updates = []
        for item_id, expected_version in item_versions:
            current = current_by_id.get(item_id)
            if current is None:
                current = self.repository.get_item(collection_id, item_id)
            updates.append(
                {
                    "item_id": item_id,
                    "expected_version": expected_version,
                    "action": update_action,
                    "changes": {
                        **changes,
                        "properties_json": json.dumps(_decision_properties(current, payload), sort_keys=True),
                    },
                    "payload": payload,
                }
            )
        return self.repository.update_items(collection_id, updates)

    def undo_many(
        self,
        collection_id: str,
        item_versions: Sequence[tuple[str, int]],
        *,
        latest_only: bool = False,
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

        def effective_version(item_id: str, version: int) -> int:
            candidate = version
            visited = set()
            while candidate > 1:
                if candidate in visited:
                    raise ValueError(f"Invalid undo history for item: {item_id}")
                visited.add(candidate)
                record = versions_by_key[(item_id, candidate)]
                if record.action != "undone":
                    break
                event = events_by_key.get((item_id, candidate))
                target = event.payload.get("target_version") if event else None
                if not isinstance(target, int) or target < 1:
                    raise ValueError(f"Invalid undo history for item: {item_id}")
                candidate = target
            return candidate

        def predecessor(item_id: str, version: int) -> int | None:
            candidate = effective_version(item_id, version)
            if candidate <= 1 or versions_by_key[(item_id, candidate)].action == "split_undone":
                return None
            return candidate - 1

        updates = []
        for item_id, expected_version in item_versions:
            current = current_by_id.get(item_id)
            if current is None:
                current = self.repository.get_item(collection_id, item_id)
            if current.version != expected_version:
                raise VersionConflictError(expected_version, current.version)
            target_version = predecessor(item_id, current.version)
            if target_version is None:
                raise ValueError(f"No earlier version to undo for item: {item_id}")
            event = events_by_key.get((item_id, effective_version(item_id, current.version)))
            part_ids = event.payload.get("split_part_ids", []) if event else []
            for part_id in part_ids:
                part = current_by_id.get(part_id)
                if part is None or part.version != 1 or part_id in item_ids:
                    raise ValueError("No es pot desfer el tall: alguna de les peces ja s’ha revisat o editat.")
                updates.append({
                    "item_id": part_id,
                    "expected_version": 1,
                    "action": "split_undone",
                    "changes": {"decision": "remove", "review_state": "reviewed",
                                "removal_reason": "split_undone"},
                    "payload": {"restored_item_id": item_id},
                })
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
        return self.repository.update_items(
            collection_id, updates,
            expected_undo_target=item_versions if latest_only else None,
        )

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
        review_action: str | None = None,
        reason: str | None = None,
        category: str | None = None,
        note: str | None = None,
        tools_by_item: dict[str, tuple[str, ...]] | None = None,
        operator: str | None = None,
    ) -> list[ReviewItem]:
        """Accept edited contours atomically, or record decisions on unchanged contours."""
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
        has_geometry = any(geometry is not None for _, _, geometry in edits)
        review_action = review_action or ("accept" if accept or has_geometry else None)
        if has_geometry and review_action != "accept":
            raise ValueError("Cal acceptar la captura per desar-ne el contorn editat.")
        event, decision, details = _review_fields(
            review_action or "restore", reason, category, note,
        )
        current_by_id = {
            item.item_id: item
            for item in self.repository.list_items(collection_id)
        }
        updates = []
        for item_id, expected_version, geometry in edits:
            current = current_by_id.get(item_id)
            if current is None:
                current = self.repository.get_item(collection_id, item_id)
            changes = dict(decision)
            properties = _decision_properties(current, details)
            payload = {**geometry_audit_payload((tools_by_item or {}).get(item_id, ()), operator), **details}
            action = event
            if geometry is not None:
                normalized = _transform_geometry(geometry, geometry_crs, collection.working_crs)
                action = "geometry_edited"
                properties["area_m2"] = _area_m2(normalized, collection.working_crs)
                changes.update(
                    geometry_wkb=to_wkb(normalized), sort_key=_sort_key(normalized, item_id),
                )
                payload.update({
                    "old_geometry_wkb_hex": to_wkb(current.geometry).hex(),
                    "new_geometry_wkb_hex": to_wkb(normalized).hex(),
                    "input_crs": _crs(geometry_crs).to_string(),
                })
                payload.update(review_action="accept", accepted=True)
            elif not review_action:
                raise ValueError("Geometry is required unless recording a review decision.")
            changes["properties_json"] = json.dumps(properties, sort_keys=True)
            updates.append({
                "item_id": item_id, "expected_version": expected_version,
                "action": action, "changes": changes, "payload": payload,
            })
        return self.repository.update_items(collection_id, updates)

    def split_geometry(
        self,
        collection_id: str,
        item_id: str,
        expected_version: int,
        geometry: BaseGeometry,
        cuts: Sequence[GeometryCut],
        *,
        geometry_crs: str,
        review_action: str | None = None,
        reason: str | None = None,
        category: str | None = None,
        note: str | None = None,
        tools: Sequence[str] = (),
        operator: str | None = None,
    ) -> list[ReviewItem]:
        """Accept split contours atomically, keeping the largest part's identifier."""
        collection = self._require_single_review(collection_id)
        if collection.purpose == "proposal_triage":
            raise ValueError("Proposal triage geometries are immutable")
        review_action = review_action or "accept"
        if review_action != "accept":
            raise ValueError("Cal acceptar la captura per desar-ne les peces.")
        crs = collection.working_crs
        current = self.repository.get_item(collection_id, item_id)
        working = _transform_geometry(geometry, geometry_crs, crs)
        main, *pieces = sorted(
            cut_parts(working, cuts, geometry_crs, crs), key=lambda part: (-part.area, part.bounds),
        )
        _, decision, details = _review_fields(review_action, reason, category, note)
        properties = _decision_properties(current, details)
        provenance = {"split_from_item_id": item_id, "split_from_item_version": expected_version}
        additional = []
        for index, piece in enumerate(pieces, start=2):
            identifier = f"split-{uuid.uuid4().hex}"
            additional.append({
                "item_id": identifier,
                "source_id": current.source_id,
                **decision,
                "geometry_wkb": to_wkb(piece),
                "sort_key": _sort_key(piece, identifier),
                "properties": {
                    **properties, **provenance, "split_part": index, "area_m2": _area_m2(piece, crs),
                },
                "payload": {**provenance, **details},
            })
        return self.repository.update_items(
            collection_id,
            [{
                "item_id": item_id,
                "expected_version": expected_version,
                "action": "geometry_split",
                "changes": {
                    "geometry_wkb": to_wkb(main),
                    "sort_key": _sort_key(main, item_id),
                    **decision,
                    "properties_json": json.dumps({
                        **properties, **provenance, "split_part": 1, "area_m2": _area_m2(main, crs),
                    }, sort_keys=True),
                },
                "payload": {
                    **geometry_audit_payload(tools, operator),
                    **details,
                    "review_action": review_action,
                    "split_part_ids": [part["item_id"] for part in additional],
                    "cuts": [{"part": part, "line": mapping(line)} for part, line in cuts],
                    **({"line": mapping(cuts[0][1])} if len(cuts) == 1 else {}),
                    "input_crs": geometry_crs,
                },
            }],
            split_parts=additional,
        )

    def propose_geometry_edits(
        self,
        collection_id: str,
        reviewer_id: str,
        edits: Sequence[tuple[str, int, BaseGeometry]],
        *,
        geometry_crs: str,
        tools_by_item: dict[str, tuple[str, ...]] | None = None,
        operator: str | None = None,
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
                    "payload": geometry_audit_payload((tools_by_item or {}).get(item_id, ()), operator),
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

    def accept_review_geometries(
        self,
        collection_id: str,
        reviewer_id: str,
        edits: Sequence[tuple[str, int, int, BaseGeometry | None]],
        *,
        geometry_crs: str,
        tools_by_item: dict[str, tuple[str, ...]],
        operator: str | None = None,
    ) -> dict[str, Any]:
        """Accept edited contours atomically wherever the reviewer decides for the capture."""
        collection = self.repository.get_collection(collection_id)
        submissions, geometries = [], {}
        for item_id, version, assignment_version, contour in edits:
            edit: dict[str, Any] = {"expected_version": version}
            if contour is not None:
                geometry = _transform_geometry(contour, geometry_crs, collection.working_crs)
                edit.update(
                    geometry_wkb=to_wkb(geometry), sort_key=_sort_key(geometry, item_id),
                    area_m2=_area_m2(geometry, collection.working_crs),
                    audit=geometry_audit_payload(tools_by_item[item_id], operator),
                )
            geometries[item_id] = edit
            submissions.append({"item_id": item_id, "version": version, "assignment_version": assignment_version})
        self.repository.submit_reviews(
            collection_id, reviewer_id, submissions, decision="include", geometry_edits=geometries,
        )
        return self.reviewer_feature_collection(collection_id, reviewer_id)

    def propose_new_geometry(
        self,
        collection_id: str,
        reviewer_id: str,
        geometry: BaseGeometry,
        *,
        geometry_crs: str,
        properties: dict[str, Any] | None = None,
        accept: bool = False,
        tools: Sequence[str] = (),
        operator: str | None = None,
    ) -> GeometryProposal:
        """Store an attributed contribution, optionally accepting the new capture."""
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
        proposal_id = f"proposal-{uuid.uuid4().hex}"
        return self.repository.create_geometry_proposals(
            collection_id,
            reviewer_id,
            [
                {
                    "proposal_id": proposal_id,
                    "kind": "new",
                    "source_item_id": None,
                    "base_item_version": None,
                    "geometry_wkb": to_wkb(normalized),
                    "properties": attributes,
                    "sort_key": _sort_key(normalized, proposal_id),
                    "payload": geometry_audit_payload(tools, operator),
                    "accept": accept,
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
                        "_proposal_materialized_item_id": proposal.materialized_item_id,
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

    def duplicate_capture(
        self, collection_id: str, source_id: str, version: int, geometry: BaseGeometry,
        *, geometry_crs: str, reviewer_id: str | None, operator: str | None = None,
    ) -> dict[str, Any]:
        """Keep a positioned copy and its lineage as an undecided manual capture."""
        collection = self.repository.get_collection(collection_id)
        if collection.purpose == "proposal_triage":
            raise ValueError("Manual geometries are disabled for proposal triage")
        if collection.review_policy != "single" and not reviewer_id:
            raise ValueError("Cal un perfil de revisió.")
        source = self.repository.get_item(collection_id, source_id)
        normalized = _transform_geometry(geometry, geometry_crs, collection.working_crs)
        lineage = {
            key: value for key, value in source.properties.items()
            if key in {"source_sample_ids", "sample_id", "source_chip_refs", "source_seed_id",
                       "source_seed_ids", "source_fid", "source_fids", "roi_retry"}
        }
        lineage.update(created_from_review_item_id=source_id, created_from_review_item_version=version)
        created = self.repository.insert_duplicate(collection_id, source_id, version, {
            "item_id": f"manual-{uuid.uuid4()}",
            "geometry_wkb": to_wkb(normalized),
            "properties": {**lineage, "area_m2": _area_m2(normalized, collection.working_crs)},
            "payload": geometry_audit_payload(("clone",), operator),
        }, reviewer_id)
        feature = self.feature_collection(collection_id, [created])["features"][0]
        if reviewer_id:
            rights = ReviewStrategy(collection.review_policy).rights(authored=True)
            feature["properties"].update(
                _review_can_revise=True, _review_assignment_version=1, _review_rights=asdict(rights),
            )
        return feature

    def create_manual(
        self,
        collection_id: str,
        geometry: BaseGeometry,
        *,
        geometry_crs: str,
        properties: dict[str, Any] | None = None,
        item_id: str | None = None,
        accept: bool = False,
        tools: Sequence[str] = (),
        operator: str | None = None,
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
                    "payload": geometry_audit_payload(tools, operator),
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
        shape_operation: str = "auto_shape",
        cuts: Sequence[GeometryCut] = (),
    ) -> dict[str, Any]:
        """Return a WGS84 editing preview without changing any stored item."""
        crs = self.repository.get_collection(collection_id).working_crs
        return geometry_preview(
            geometry, crs, operation=operation, maximum_vertices=maximum_vertices,
            angle=angle, buffer_distance_m=buffer_distance_m, shape_operation=shape_operation, cuts=cuts,
        )

    def active_items(
        self,
        collection_id: str,
        *,
        reviewed_only: bool = False,
    ) -> list[ReviewItem]:
        """Return included items, optionally restricted to completed reviews."""
        collection = self.repository.get_collection(collection_id)
        if collection.review_policy in QUEUE_REVIEW_POLICIES:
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

    def original_feature_collection(
        self, collection_id: str, *, reviewer_id: str | None = None,
    ) -> dict[str, Any]:
        """Serialize the immutable reference contours for the comparison map."""
        collection = self.repository.get_collection(collection_id)
        allowed = None
        if reviewer_id and not ReviewStrategy(collection.review_policy).shared_pool:
            allowed = {item.item_id for item, _ in self.repository.reviewer_queue(collection_id, reviewer_id)}
        source = _crs(collection.working_crs)
        target = CRS.from_epsg(4326)
        transformer = None if source.equals(target) else Transformer.from_crs(
            source, target, always_xy=True,
        )
        return {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "id": item_id,
                    "geometry": mapping(
                        geometry if transformer is None
                        else transform_geometry(transformer.transform, geometry)
                    ),
                    "properties": {"review_item_ids": [key for key in related if allowed is None or key in allowed]},
                }
                for item_id, geometry, related in self.repository.list_original_geometries(
                    collection_id,
                )
                if allowed is None or item_id in allowed or allowed.intersection(related)
            ],
        }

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
        if collection.review_policy in QUEUE_REVIEW_POLICIES:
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
