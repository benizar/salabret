"""Transactional review repository stored inside one GIS GeoPackage."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from threading import RLock
from typing import Any, Sequence
from .models import ReviewItem
from .review_workflow import (
    ASSIGNED_REVIEW_POLICIES,
    GENEROUS_REVIEW_POLICY,
    INDEPENDENT_REVIEW_POLICIES,
    MANAGED_REVIEW_POLICY,
)

from .storage.base import (
    ItemNotFoundError,
    ReviewRepositoryError,
    VersionConflictError,
    _now,
)
from .storage.distributed import distributed_geometry
from .storage.queues import ReviewQueues


class GeoPackageReviewRepository(ReviewQueues):
    """Transactional review repository stored inside one GIS GeoPackage."""

    def __init__(self, path: Path, *, defer_layer_sync: bool = False) -> None:
        self.path = Path(path)
        if self.path.suffix.lower() != ".gpkg":
            raise ValueError("Review workspace must use a .gpkg file")
        self.defer_layer_sync = defer_layer_sync
        self._review_sync_lock = RLock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.initialize()
        if self.list_collections():
            self.flush_review_layers()

    def _submit_independent_reviews(
        self,
        collection_id: str,
        reviewer_id: str,
        submissions: Sequence[dict[str, Any]],
        *,
        decision: str,
        removal_reason: str | None,
        follow_up_category: str | None,
        note: str | None,
        geometry_edits: dict[str, dict[str, Any]] | None = None,
    ) -> list[tuple[ReviewItem, dict[str, Any]]]:
        """Finalize one assigned review or resolve a completed independent roster."""
        if not submissions:
            raise ValueError("At least one review assignment is required")
        item_ids = [str(value.get("item_id", "")) for value in submissions]
        if any(not item_id for item_id in item_ids) or len(set(item_ids)) != len(
            item_ids
        ):
            raise ValueError("Review item identifiers must be non-empty and unique")
        if decision not in {"include", "remove", "uncertain"}:
            raise ValueError("Decision must be include, remove, or uncertain")
        normalized_reason = (removal_reason or "").strip()
        if decision == "remove" and not normalized_reason:
            raise ValueError("A removal reason is required")
        normalized_category = (follow_up_category or "").strip() or None
        normalized_note = (note or "").strip() or None
        timestamp = _now()
        with self._connection(write=True) as connection:
            collection = connection.execute(
                "SELECT review_policy FROM gr_collections WHERE collection_id = ?",
                (collection_id,),
            ).fetchone()
            if collection is None:
                raise ItemNotFoundError(f"Collection not found: {collection_id}")
            policy = collection["review_policy"]
            if policy not in INDEPENDENT_REVIEW_POLICIES:
                raise ValueError("This collection does not use independent review")
            if geometry_edits and (policy != GENEROUS_REVIEW_POLICY or decision != "include"):
                raise ValueError("L’acceptació directa de contorns només està disponible en la revisió A estall.")
            distributed = policy in ASSIGNED_REVIEW_POLICIES
            deferred = distributed and decision == "uncertain"
            reviewer = connection.execute(
                "SELECT 1 FROM gr_reviewers WHERE reviewer_id = ? AND active = 1",
                (reviewer_id,),
            ).fetchone()
            if reviewer is None:
                raise ItemNotFoundError(f"Reviewer not found: {reviewer_id}")
            for submission in submissions:
                item_id = str(submission["item_id"])
                expected_assignment_version = int(
                    submission.get("assignment_version", 0)
                )
                assignment = connection.execute(
                    """
                    SELECT * FROM gr_review_assignments
                    WHERE collection_id = ? AND item_id = ?
                      AND reviewer_id = ?
                    ORDER BY round_no DESC LIMIT 1
                    """,
                    (collection_id, item_id, reviewer_id),
                ).fetchone()
                if assignment is None:
                    raise ItemNotFoundError(
                        f"Review assignment not found: {item_id}/{reviewer_id}"
                    )
                actual_version = int(assignment["assignment_version"])
                if actual_version != expected_assignment_version:
                    raise VersionConflictError(expected_assignment_version, actual_version)
                if assignment["state"] != "assigned":
                    raise ReviewRepositoryError(
                        f"Review assignment is not open: {item_id}"
                    )
                current = connection.execute(
                    """
                    SELECT * FROM gr_items
                    WHERE collection_id = ? AND item_id = ?
                    """,
                    (collection_id, item_id),
                ).fetchone()
                if current is None:
                    raise ItemNotFoundError(
                        f"Review item not found: {collection_id}/{item_id}"
                    )
                if int(current["version"]) != int(assignment["base_item_version"]):
                    raise ReviewRepositoryError(
                        f"Candidate geometry changed after assignment: {item_id}"
                    )
                direct_edit = (geometry_edits or {}).get(item_id)
                if direct_edit is not None and direct_edit["expected_version"] != current["version"]:
                    raise VersionConflictError(direct_edit["expected_version"], current["version"])
                connection.execute(
                    """
                    UPDATE gr_review_assignments
                    SET state = ?, decision = ?, removal_reason = ?,
                        follow_up_category = ?, note = ?, submitted_at = ?,
                        assignment_version = assignment_version + 1
                    WHERE assignment_id = ? AND assignment_version = ?
                      AND state = 'assigned'
                    """,
                    (
                        "assigned" if deferred else "submitted",
                        decision,
                        normalized_reason or None,
                        normalized_category,
                        normalized_note,
                        None if deferred else timestamp,
                        int(assignment["assignment_id"]),
                        expected_assignment_version,
                    ),
                )
                connection.execute(
                    """
                    INSERT INTO gr_audit_events (
                        collection_id, item_id, action, version,
                        payload_json, created_at, actor_reviewer_id,
                        assignment_id
                    ) VALUES (?, ?, ?, NULL, ?, ?, ?, ?)
                    """,
                    (
                        collection_id,
                        item_id,
                        "independent_review_deferred" if deferred else "independent_review_submitted",
                        json.dumps(
                            {
                                "round_no": int(assignment["round_no"]),
                                "decision": decision,
                                "removal_reason": normalized_reason or None,
                                "follow_up_category": normalized_category,
                                "note": normalized_note,
                            },
                            sort_keys=True,
                        ),
                        timestamp,
                        reviewer_id,
                        int(assignment["assignment_id"]),
                    ),
                )
                if deferred:
                    continue
                roster = connection.execute(
                    """
                    SELECT a.* FROM gr_review_assignments AS a
                    JOIN gr_reviewers AS r ON r.reviewer_id = a.reviewer_id
                    WHERE a.collection_id = ? AND a.item_id = ?
                      AND a.round_no = ? AND a.state != 'cancelled'
                      AND r.active = 1
                    ORDER BY a.slot, a.reviewer_id
                    """,
                    (collection_id, item_id, int(assignment["round_no"])),
                ).fetchall()
                if distributed and len(roster) != 1:
                    raise ReviewRepositoryError(f"Expected one assigned reviewer: {item_id}")
                if not roster or any(
                    row["state"] != "submitted" for row in roster
                ):
                    continue
                counts = {
                    value: sum(row["decision"] == value for row in roster)
                    for value in ("include", "remove")
                }
                final_decision = next(
                    (
                        value
                        for value, count in counts.items()
                        if count > len(roster) / 2
                    ),
                    None,
                )
                if final_decision is None:
                    continue
                unique_decisions = {str(row["decision"]) for row in roster}
                resolution = (
                    "agreement" if len(unique_decisions) == 1 else "adjudication"
                )
                reasons = list(
                    dict.fromkeys(
                        str(row["removal_reason"])
                        for row in roster
                        if row["removal_reason"]
                    )
                )
                final_reason = (
                    " | ".join(reasons)
                    if final_decision == "remove"
                    else None
                )
                connection.execute(
                    """
                    INSERT INTO gr_review_outcomes (
                        collection_id, item_id, round_no, final_decision,
                        resolution, decided_by_assignment_id, removal_reason,
                        finalized_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        collection_id,
                        item_id,
                        int(assignment["round_no"]),
                        final_decision,
                        resolution,
                        int(assignment["assignment_id"]) if distributed else None,
                        final_reason,
                        timestamp,
                    ),
                )
                properties = json.loads(str(current["properties_json"]))
                properties.pop("review_follow_up", None)
                properties.pop("review_follow_up_note", None)
                geometry_changes, geometry_audit = {}, {}
                if distributed:
                    has_new_contour = direct_edit is not None and "geometry_wkb" in direct_edit
                    geometry_changes, geometry_audit = distributed_geometry(
                        connection, current, assignment, decision, timestamp,
                        use_saved_edit=not has_new_contour,
                    )
                    geometry_audit["deciding_assignment_id"] = int(assignment["assignment_id"])
                    if has_new_contour:
                        properties["area_m2"] = direct_edit["area_m2"]
                        geometry_changes.update(
                            geometry_wkb=direct_edit["geometry_wkb"], sort_key=direct_edit["sort_key"],
                        )
                        geometry_audit.update(direct_edit["audit"])
                self._update_item(
                    connection,
                    collection_id,
                    item_id,
                    expected_version=int(current["version"]),
                    action="review_assigned" if distributed else f"review_{resolution}",
                    changes={
                        "decision": final_decision,
                        "review_state": "reviewed",
                        "removal_reason": final_reason,
                        "properties_json": json.dumps(properties, sort_keys=True),
                        **geometry_changes,
                    },
                    payload={
                        "resolution": "assigned" if distributed else resolution,
                        "round_no": int(assignment["round_no"]),
                        "reviewer_ids": [row["reviewer_id"] for row in roster],
                        **geometry_audit,
                    },
                    timestamp=timestamp,
                    actor_reviewer_id=reviewer_id if distributed else None,
                )
        self._sync_after_mutation()
        selected = set(item_ids)
        return [
            value
            for value in self.reviewer_queue(collection_id, reviewer_id)
            if value[0].item_id in selected
        ]

    def submit_reviews(
        self,
        collection_id: str,
        reviewer_id: str,
        submissions: Sequence[dict[str, Any]],
        *,
        decision: str,
        removal_reason: str | None = None,
        follow_up_category: str | None = None,
        note: str | None = None,
        geometry_edits: dict[str, dict[str, Any]] | None = None,
    ) -> list[tuple[ReviewItem, dict[str, Any]]]:
        """Submit independent decisions and resolve agreement atomically."""
        if self.get_collection(collection_id).review_policy in INDEPENDENT_REVIEW_POLICIES:
            return self._submit_independent_reviews(
                collection_id,
                reviewer_id,
                submissions,
                decision=decision,
                removal_reason=removal_reason,
                follow_up_category=follow_up_category,
                note=note,
                geometry_edits=geometry_edits,
            )
        if geometry_edits:
            raise ValueError("L’acceptació directa de contorns requereix la revisió A estall.")
        if not submissions:
            raise ValueError("At least one review assignment is required")
        item_ids = [str(value.get("item_id", "")) for value in submissions]
        if any(not item_id for item_id in item_ids) or len(set(item_ids)) != len(
            item_ids
        ):
            raise ValueError("Review item identifiers must be non-empty and unique")
        if decision not in {"include", "remove", "uncertain"}:
            raise ValueError("Decision must be include, remove, or uncertain")
        normalized_reason = (removal_reason or "").strip()
        if decision == "remove" and not normalized_reason:
            raise ValueError("A removal reason is required")
        normalized_category = (follow_up_category or "").strip() or None
        normalized_note = (note or "").strip() or None
        timestamp = _now()

        def finalize(
            connection: sqlite3.Connection,
            *,
            item_id: str,
            final_decision: str,
            resolution: str,
            reason: str | None,
            deciding_assignment_id: int | None,
            reviewer_ids: list[str],
        ) -> None:
            existing = connection.execute(
                """
                SELECT 1 FROM gr_review_outcomes
                WHERE collection_id = ? AND item_id = ? AND round_no = 1
                """,
                (collection_id, item_id),
            ).fetchone()
            if existing is not None:
                raise ReviewRepositoryError(f"Review is already finalized: {item_id}")
            connection.execute(
                """
                INSERT INTO gr_review_outcomes (
                    collection_id, item_id, round_no, final_decision,
                    resolution, decided_by_assignment_id, removal_reason,
                    finalized_at
                ) VALUES (?, ?, 1, ?, ?, ?, ?, ?)
                """,
                (
                    collection_id,
                    item_id,
                    final_decision,
                    resolution,
                    deciding_assignment_id,
                    reason,
                    timestamp,
                ),
            )
            current = connection.execute(
                """
                SELECT * FROM gr_items
                WHERE collection_id = ? AND item_id = ?
                """,
                (collection_id, item_id),
            ).fetchone()
            if current is None:
                raise ItemNotFoundError(
                    f"Review item not found: {collection_id}/{item_id}"
                )
            properties = json.loads(current["properties_json"])
            properties.pop("review_follow_up", None)
            properties.pop("review_follow_up_note", None)
            self._update_item(
                connection,
                collection_id,
                item_id,
                expected_version=int(current["version"]),
                action=f"review_{resolution}",
                changes={
                    "decision": final_decision,
                    "review_state": "reviewed",
                    "removal_reason": reason,
                    "properties_json": json.dumps(properties, sort_keys=True),
                },
                payload={
                    "resolution": resolution,
                    "reviewer_ids": reviewer_ids,
                    "deciding_assignment_id": deciding_assignment_id,
                },
                timestamp=timestamp,
            )

        with self._connection(write=True) as connection:
            collection = connection.execute(
                "SELECT * FROM gr_collections WHERE collection_id = ?",
                (collection_id,),
            ).fetchone()
            if collection is None:
                raise ItemNotFoundError(f"Collection not found: {collection_id}")
            if collection["review_policy"] != MANAGED_REVIEW_POLICY:
                raise ValueError("This collection does not use managed review")
            reviewer = connection.execute(
                """
                SELECT * FROM gr_reviewers
                WHERE reviewer_id = ? AND active = 1
                """,
                (reviewer_id,),
            ).fetchone()
            if reviewer is None:
                raise ItemNotFoundError(f"Reviewer not found: {reviewer_id}")
            for submission in submissions:
                item_id = str(submission["item_id"])
                expected_assignment_version = int(
                    submission.get("assignment_version", 0)
                )
                assignment = connection.execute(
                    """
                    SELECT * FROM gr_review_assignments
                    WHERE collection_id = ? AND item_id = ?
                      AND round_no = 1 AND reviewer_id = ?
                    """,
                    (collection_id, item_id, reviewer_id),
                ).fetchone()
                if assignment is None:
                    raise ItemNotFoundError(
                        f"Review assignment not found: {item_id}/{reviewer_id}"
                    )
                actual_assignment_version = int(assignment["assignment_version"])
                if actual_assignment_version != expected_assignment_version:
                    raise VersionConflictError(
                        expected_assignment_version,
                        actual_assignment_version,
                    )
                if assignment["state"] != "assigned":
                    raise ReviewRepositoryError(
                        f"Review assignment is not open: {item_id}"
                    )
                if assignment["role"] == "adjudicator" and decision == "uncertain":
                    raise ValueError("Adjudication requires include or remove")
                current = connection.execute(
                    """
                    SELECT version FROM gr_items
                    WHERE collection_id = ? AND item_id = ?
                    """,
                    (collection_id, item_id),
                ).fetchone()
                if current is None:
                    raise ItemNotFoundError(
                        f"Review item not found: {collection_id}/{item_id}"
                    )
                if int(current["version"]) != int(assignment["base_item_version"]):
                    raise ReviewRepositoryError(
                        f"Candidate geometry changed after assignment: {item_id}"
                    )
                cursor = connection.execute(
                    """
                    UPDATE gr_review_assignments
                    SET state = 'submitted', decision = ?, removal_reason = ?,
                        follow_up_category = ?, note = ?, submitted_at = ?,
                        assignment_version = assignment_version + 1
                    WHERE assignment_id = ? AND assignment_version = ?
                      AND state = 'assigned'
                    """,
                    (
                        decision,
                        normalized_reason or None,
                        normalized_category,
                        normalized_note,
                        timestamp,
                        int(assignment["assignment_id"]),
                        expected_assignment_version,
                    ),
                )
                if cursor.rowcount != 1:
                    raise VersionConflictError(
                        expected_assignment_version,
                        actual_assignment_version + 1,
                    )
                connection.execute(
                    """
                    INSERT INTO gr_audit_events (
                        collection_id, item_id, action, version,
                        payload_json, created_at, actor_reviewer_id,
                        assignment_id
                    ) VALUES (?, ?, ?, NULL, ?, ?, ?, ?)
                    """,
                    (
                        collection_id,
                        item_id,
                        (
                            "adjudication_submitted"
                            if assignment["role"] == "adjudicator"
                            else "primary_review_submitted"
                        ),
                        json.dumps(
                            {
                                "decision": decision,
                                "removal_reason": normalized_reason or None,
                                "follow_up_category": normalized_category,
                                "note": normalized_note,
                            },
                            sort_keys=True,
                        ),
                        timestamp,
                        reviewer_id,
                        int(assignment["assignment_id"]),
                    ),
                )
                if assignment["role"] == "adjudicator":
                    finalize(
                        connection,
                        item_id=item_id,
                        final_decision=decision,
                        resolution="adjudication",
                        reason=normalized_reason or None,
                        deciding_assignment_id=int(assignment["assignment_id"]),
                        reviewer_ids=[reviewer_id],
                    )
                    continue
                primaries = connection.execute(
                    """
                    SELECT * FROM gr_review_assignments
                    WHERE collection_id = ? AND item_id = ? AND round_no = 1
                      AND role = 'primary'
                    ORDER BY slot
                    """,
                    (collection_id, item_id),
                ).fetchall()
                if len(primaries) != 2 or any(
                    value["state"] != "submitted" for value in primaries
                ):
                    continue
                primary_decisions = {value["decision"] for value in primaries}
                if len(primary_decisions) == 1 and decision != "uncertain":
                    final_decision = str(primaries[0]["decision"])
                    reasons = list(
                        dict.fromkeys(
                            str(value["removal_reason"])
                            for value in primaries
                            if value["removal_reason"]
                        )
                    )
                    finalize(
                        connection,
                        item_id=item_id,
                        final_decision=final_decision,
                        resolution="agreement",
                        reason=" | ".join(reasons) or None,
                        deciding_assignment_id=None,
                        reviewer_ids=[value["reviewer_id"] for value in primaries],
                    )
                else:
                    adjudicator = connection.execute(
                        """
                        SELECT assignment_id FROM gr_review_assignments
                        WHERE collection_id = ? AND item_id = ? AND round_no = 1
                          AND role = 'adjudicator' AND state = 'blocked'
                        """,
                        (collection_id, item_id),
                    ).fetchone()
                    if adjudicator is None:
                        raise ReviewRepositoryError(
                            f"Adjudicator assignment is unavailable: {item_id}"
                        )
                    connection.execute(
                        """
                        UPDATE gr_review_assignments
                        SET state = 'assigned', assigned_at = ?,
                            assignment_version = assignment_version + 1
                        WHERE assignment_id = ? AND state = 'blocked'
                        """,
                        (timestamp, int(adjudicator["assignment_id"])),
                    )
                    connection.execute(
                        """
                        INSERT INTO gr_audit_events (
                            collection_id, item_id, action, version,
                            payload_json, created_at
                        ) VALUES (?, ?, 'review_disagreement', NULL, ?, ?)
                        """,
                        (
                            collection_id,
                            item_id,
                            json.dumps(
                                {
                                    "primary_assignment_ids": [
                                        int(value["assignment_id"])
                                        for value in primaries
                                    ],
                                    "adjudicator_assignment_id": int(
                                        adjudicator["assignment_id"]
                                    ),
                                },
                                sort_keys=True,
                            ),
                            timestamp,
                        ),
                    )
        self._sync_after_mutation()
        selected = set(item_ids)
        return [
            value
            for value in self.reviewer_queue(collection_id, reviewer_id)
            if value[0].item_id in selected
        ]
