"""Reviewer enrolment, round configuration, assignments and outcomes."""

from __future__ import annotations

import json
import sqlite3
from typing import Any, Sequence

from ..crew import Member
from ..models import Collection, ReviewAssignment, ReviewOutcome, Reviewer
from ..review_workflow import (
    ALL_REVIEW_POLICY,
    GENEROUS_REVIEW_POLICY,
    MANAGED_REVIEW_POLICY,
    plan_assignments,
    validate_review_roster,
)

from .base import (
    ItemNotFoundError,
    ReviewRepositoryError,
    _now,
)
from .pool import PoolStore


class RoundStore(PoolStore):
    """Reviewer enrolment, round configuration, assignments and outcomes."""

    def active_participant_name(self, collection_id: str, reviewer_id: str) -> str | None:
        """Check pool membership or a non-cancelled assignment for this collection."""
        with self._connection() as connection:
            row = connection.execute(
                """
                SELECT r.display_name FROM gr_reviewers r CROSS JOIN gr_collections c
                WHERE c.collection_id = ? AND r.reviewer_id = ? AND r.active = 1
                  AND CASE WHEN c.review_policy = ? THEN EXISTS (
                      SELECT 1 FROM gr_review_pool_members m
                      WHERE m.collection_id = c.collection_id AND m.reviewer_id = r.reviewer_id
                  ) ELSE EXISTS (
                      SELECT 1 FROM gr_review_assignments a
                      WHERE a.collection_id = c.collection_id AND a.reviewer_id = r.reviewer_id
                        AND a.state != 'cancelled'
                  ) END
                """, (collection_id, reviewer_id, GENEROUS_REVIEW_POLICY),
            ).fetchone()
        return row["display_name"] if row is not None else None

    def register_members(self, members: Sequence[Member], *, pool: str | None = None) -> None:
        """Register profiles by stable ID; enrol only in an explicitly published shared pool."""
        timestamp = _now()
        try:
            with self._connection(write=True) as connection:
                for person in members:
                    if not person.active:
                        continue
                    current = connection.execute(
                        "SELECT display_name, active FROM gr_reviewers WHERE reviewer_id = ?",
                        (person.reviewer_id,),
                    ).fetchone()
                    if current and not current["active"]:
                        continue
                    if current is None:
                        connection.execute(
                            "INSERT INTO gr_reviewers (reviewer_id, display_name, active, created_at) "
                            "VALUES (?, ?, 1, ?)", (person.reviewer_id, person.name, timestamp),
                        )
                    elif current["display_name"] != person.name:
                        connection.execute(
                            "UPDATE gr_reviewers SET display_name = ? WHERE reviewer_id = ?",
                            (person.name, person.reviewer_id),
                        )
                    if pool is None:
                        continue
                    added = connection.execute(
                        "INSERT OR IGNORE INTO gr_review_pool_members VALUES (?, ?)", (pool, person.reviewer_id),
                    )
                    if added.rowcount or current is None or current["display_name"] != person.name:
                        connection.execute(
                            "INSERT INTO gr_audit_events (collection_id, action, payload_json, created_at) "
                            "VALUES (?, 'review_member_registered', ?, ?)",
                            (pool, json.dumps(person.document()), timestamp),
                        )
        except sqlite3.IntegrityError as error:
            raise ReviewRepositoryError("Hi ha un altre perfil de revisió amb el mateix nom.") from error

    def create_reviewer(
        self,
        *,
        reviewer_id: str,
        display_name: str,
        enroll: bool = True,
        collection_id: str | None = None,
    ) -> Reviewer:
        """Register one named reviewer in the portable workspace."""
        timestamp = _now()
        try:
            with self._connection(write=True) as connection:
                connection.execute(
                    """
                    INSERT INTO gr_reviewers (
                        reviewer_id, display_name, active, created_at
                    ) VALUES (?, ?, 1, ?)
                    """,
                    (reviewer_id, display_name, timestamp),
                )
        except sqlite3.IntegrityError as error:
            raise ReviewRepositoryError(
                f"Reviewer already exists: {display_name}"
            ) from error
        if enroll:
            self.enroll_reviewer(reviewer_id, collection_id=collection_id)
        return self.get_reviewer(reviewer_id)

    def enroll_reviewer(self, reviewer_id: str, *, collection_id: str | None = None) -> None:
        """Give one reviewer every item in the requested eligible collections."""
        timestamp = _now()
        reopened = False
        with self._connection(write=True) as connection:
            reviewer = connection.execute(
                "SELECT 1 FROM gr_reviewers WHERE reviewer_id = ? AND active = 1",
                (reviewer_id,),
            ).fetchone()
            if reviewer is None:
                raise ItemNotFoundError(f"Reviewer not found: {reviewer_id}")
            collections = connection.execute(
                """
                SELECT * FROM gr_collections
                WHERE purpose = 'mask_output'
                  AND (? IS NULL OR collection_id = ?)
                ORDER BY collection_id
                """,
                (collection_id, collection_id),
            ).fetchall()
            for collection in collections:
                collection_id = str(collection["collection_id"])
                policy = str(collection["review_policy"])
                if policy == "single":
                    reviewed = int(
                        connection.execute(
                            """
                            SELECT COUNT(*) AS value FROM gr_items
                            WHERE collection_id = ? AND review_state = 'reviewed'
                            """,
                            (collection_id,),
                        ).fetchone()["value"]
                    )
                    if reviewed:
                        continue
                    connection.execute(
                        "UPDATE gr_collections SET review_policy = ? "
                        "WHERE collection_id = ?",
                        (ALL_REVIEW_POLICY, collection_id),
                    )
                    policy = ALL_REVIEW_POLICY
                if policy != ALL_REVIEW_POLICY:
                    continue
                existing = connection.execute(
                    """
                    SELECT 1 FROM gr_review_assignments
                    WHERE collection_id = ? AND reviewer_id = ?
                    LIMIT 1
                    """,
                    (collection_id, reviewer_id),
                ).fetchone()
                if existing is not None:
                    continue
                items = connection.execute(
                    """
                    SELECT i.item_id, i.version,
                           COALESCE(MAX(a.round_no), 1) AS round_no
                    FROM gr_items AS i
                    LEFT JOIN gr_review_assignments AS a
                      ON a.collection_id = i.collection_id
                     AND a.item_id = i.item_id
                    WHERE i.collection_id = ?
                    GROUP BY i.item_id, i.version, i.sort_key
                    ORDER BY i.sort_key, i.item_id
                    """,
                    (collection_id,),
                ).fetchall()
                for item in items:
                    round_no = int(item["round_no"])
                    slot = int(
                        connection.execute(
                            """
                            SELECT COALESCE(MAX(slot), 0) AS value
                            FROM gr_review_assignments
                            WHERE collection_id = ? AND item_id = ?
                              AND round_no = ? AND role = 'primary'
                            """,
                            (collection_id, item["item_id"], round_no),
                        ).fetchone()["value"]
                    ) + 1
                    connection.execute(
                        """
                        INSERT INTO gr_review_assignments (
                            collection_id, item_id, round_no, reviewer_id,
                            role, slot, state, base_item_version,
                            assignment_version, assigned_at
                        ) VALUES (?, ?, ?, ?, 'primary', ?, 'assigned', ?, 1, ?)
                        """,
                        (
                            collection_id,
                            item["item_id"],
                            round_no,
                            reviewer_id,
                            slot,
                            int(item["version"]),
                            timestamp,
                        ),
                    )
                    outcome = connection.execute(
                        """
                        SELECT 1 FROM gr_review_outcomes
                        WHERE collection_id = ? AND item_id = ? AND round_no = ?
                        """,
                        (collection_id, item["item_id"], round_no),
                    ).fetchone()
                    if outcome is not None:
                        connection.execute(
                            """
                            DELETE FROM gr_review_outcomes
                            WHERE collection_id = ? AND item_id = ? AND round_no = ?
                            """,
                            (collection_id, item["item_id"], round_no),
                        )
                        connection.execute(
                            """
                            UPDATE gr_items SET decision = 'include',
                                review_state = 'pending',
                                removal_reason = NULL, updated_at = ?
                            WHERE collection_id = ? AND item_id = ?
                            """,
                            (timestamp, collection_id, item["item_id"]),
                        )
                        reopened = True
                connection.execute(
                    """
                    INSERT INTO gr_audit_events (
                        collection_id, item_id, action, version,
                        payload_json, created_at, actor_reviewer_id
                    ) VALUES (?, NULL, 'reviewer_enrolled', NULL, ?, ?, ?)
                    """,
                    (
                        collection_id,
                        json.dumps(
                            {
                                "policy": ALL_REVIEW_POLICY,
                                "reviewer_id": reviewer_id,
                                "item_count": len(items),
                                "rounds": sorted({
                                    int(item["round_no"]) for item in items
                                }),
                            },
                            sort_keys=True,
                        ),
                        timestamp,
                        reviewer_id,
                    ),
                )
        if reopened:
            self._sync_after_mutation()

    def get_reviewer(self, reviewer_id: str) -> Reviewer:
        """Return one registered reviewer."""
        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM gr_reviewers WHERE reviewer_id = ?",
                (reviewer_id,),
            ).fetchone()
        if row is None:
            raise ItemNotFoundError(f"Reviewer not found: {reviewer_id}")
        return self._reviewer(row)

    def list_reviewers(self, *, active_only: bool = True) -> list[Reviewer]:
        """List registered reviewers in display-name order."""
        query = "SELECT * FROM gr_reviewers"
        if active_only:
            query += " WHERE active = 1"
        query += " ORDER BY display_name COLLATE NOCASE, reviewer_id"
        with self._connection() as connection:
            rows = connection.execute(query).fetchall()
        return [self._reviewer(row) for row in rows]

    def delete_reviewer(self, reviewer_id: str) -> None:
        """Delete a reviewer who has not submitted any independent decision."""
        restored_outcome = False
        timestamp = _now()
        with self._connection(write=True) as connection:
            if connection.execute(
                "SELECT 1 FROM gr_review_pool_members WHERE reviewer_id = ?", (reviewer_id,),
            ).fetchone():
                raise ReviewRepositoryError("La persona forma part d’una revisió A estall.")
            assignments = connection.execute(
                """
                SELECT a.state, a.collection_id, a.item_id, a.round_no,
                       c.review_policy
                FROM gr_review_assignments AS a
                JOIN gr_collections AS c ON c.collection_id = a.collection_id
                WHERE a.reviewer_id = ?
                """,
                (reviewer_id,),
            ).fetchall()
            if any(row["state"] == "submitted" for row in assignments):
                raise ReviewRepositoryError(
                    "A reviewer with submitted decisions cannot be deleted"
                )
            proposal_count = int(
                connection.execute(
                    """
                    SELECT COUNT(*) AS value FROM gr_geometry_proposals
                    WHERE reviewer_id = ?
                    """,
                    (reviewer_id,),
                ).fetchone()["value"]
            )
            if proposal_count:
                raise ReviewRepositoryError(
                    "A reviewer with geometry proposals cannot be deleted"
                )
            if any(
                row["review_policy"] != ALL_REVIEW_POLICY for row in assignments
            ):
                raise ReviewRepositoryError(
                    "A reviewer with fixed assignments cannot be deleted"
                )
            affected = {
                (str(row["collection_id"]), str(row["item_id"]), int(row["round_no"]))
                for row in assignments
            }
            connection.execute(
                "DELETE FROM gr_review_assignments WHERE reviewer_id = ?",
                (reviewer_id,),
            )
            for collection_id, item_id, round_no in affected:
                roster = connection.execute(
                    """
                    SELECT a.* FROM gr_review_assignments AS a
                    JOIN gr_reviewers AS r ON r.reviewer_id = a.reviewer_id
                    JOIN gr_collections AS c ON c.collection_id = a.collection_id
                    WHERE a.collection_id = ? AND a.item_id = ? AND a.round_no = ?
                      AND a.state != 'cancelled' AND r.active = 1
                      AND c.review_policy = ?
                    """,
                    (collection_id, item_id, round_no, ALL_REVIEW_POLICY),
                ).fetchall()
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
                reasons = list(
                    dict.fromkeys(
                        str(row["removal_reason"])
                        for row in roster
                        if row["removal_reason"]
                    )
                )
                final_reason = (
                    " | ".join(reasons) if final_decision == "remove" else None
                )
                resolution = (
                    "agreement"
                    if len({str(row["decision"]) for row in roster}) == 1
                    else "adjudication"
                )
                connection.execute(
                    """
                    INSERT OR IGNORE INTO gr_review_outcomes (
                        collection_id, item_id, round_no, final_decision,
                        resolution, decided_by_assignment_id, removal_reason,
                        finalized_at
                    ) VALUES (?, ?, ?, ?, ?, NULL, ?, ?)
                    """,
                    (
                        collection_id,
                        item_id,
                        round_no,
                        final_decision,
                        resolution,
                        final_reason,
                        timestamp,
                    ),
                )
                connection.execute(
                    """
                    UPDATE gr_items SET decision = ?, review_state = 'reviewed',
                        removal_reason = ?, updated_at = ?
                    WHERE collection_id = ? AND item_id = ?
                    """,
                    (
                        final_decision,
                        final_reason,
                        timestamp,
                        collection_id,
                        item_id,
                    ),
                )
                restored_outcome = True
            cursor = connection.execute(
                "DELETE FROM gr_reviewers WHERE reviewer_id = ?",
                (reviewer_id,),
            )
            if cursor.rowcount != 1:
                raise ItemNotFoundError(f"Reviewer not found: {reviewer_id}")
        if restored_outcome:
            self._sync_after_mutation()

    def configure_review_workflow(
        self,
        collection_id: str,
        reviewer_ids: Sequence[str],
        *,
        policy: str = MANAGED_REVIEW_POLICY,
        batch_size: int | None = None,
    ) -> Collection:
        """Create a review roster and persist its assignment plan atomically."""
        normalized_ids = tuple(str(value) for value in reviewer_ids)
        validate_review_roster(policy, normalized_ids)
        generous = policy == GENEROUS_REVIEW_POLICY
        if generous and (type(batch_size) is not int or not 1 <= batch_size <= 250):
            raise ValueError("La mida del lot ha d’estar entre 1 i 250 captures.")
        timestamp = _now()
        with self._connection(write=True) as connection:
            collection = connection.execute(
                "SELECT * FROM gr_collections WHERE collection_id = ?",
                (collection_id,),
            ).fetchone()
            if collection is None:
                raise ItemNotFoundError(f"Collection not found: {collection_id}")
            if collection["purpose"] != "mask_output":
                raise ValueError("Managed review is only supported for mask outputs")
            existing_policy = collection["review_policy"]
            existing_assignments = connection.execute(
                """
                SELECT DISTINCT reviewer_id FROM gr_review_assignments
                WHERE collection_id = ?
                """,
                (collection_id,),
            ).fetchall()
            if existing_policy == policy:
                configured = {row["reviewer_id"] for row in existing_assignments}
                same_size = True
                if generous:
                    size, configured, _remaining = self.review_pool(collection_id)
                    same_size = size == batch_size
                if configured == set(normalized_ids) and same_size:
                    return self._collection(collection)
                raise ReviewRepositoryError(
                    "This collection already has a managed review workflow"
                )
            if existing_policy != "single" or existing_assignments:
                raise ReviewRepositoryError(
                    "This collection has an incompatible review workflow"
                )
            reviewers = connection.execute(
                f"""
                SELECT reviewer_id FROM gr_reviewers
                WHERE active = 1 AND reviewer_id IN ({", ".join("?" for _ in normalized_ids)})
                """,
                normalized_ids,
            ).fetchall()
            if {row["reviewer_id"] for row in reviewers} != set(normalized_ids):
                raise ValueError("Every workflow reviewer must be registered and active")
            reviewed_count = int(
                connection.execute(
                    """
                    SELECT COUNT(*) AS value FROM gr_items
                    WHERE collection_id = ? AND review_state != 'pending'
                    """,
                    (collection_id,),
                ).fetchone()["value"]
            )
            if reviewed_count and not generous:
                raise ReviewRepositoryError(
                    "Managed review can only start before canonical review begins"
                )
            items = connection.execute(
                """
                SELECT item_id, version FROM gr_items
                WHERE collection_id = ? AND review_state = 'pending'
                ORDER BY sort_key, item_id
                """,
                (collection_id,),
            ).fetchall()
            if not items:
                raise ValueError("Managed review requires at least one item")
            connection.execute(
                """
                UPDATE gr_collections SET review_policy = ?
                WHERE collection_id = ?
                """,
                (policy, collection_id),
            )
            if generous:
                self._create_pool(connection, collection_id, normalized_ids, batch_size)
            plan = plan_assignments(policy, normalized_ids, len(items))
            for item, assignments in zip(items, plan, strict=not generous):
                for reviewer_id, role, slot, state in assignments:
                    connection.execute(
                        """
                        INSERT INTO gr_review_assignments (
                            collection_id, item_id, round_no, reviewer_id,
                            role, slot, state, base_item_version,
                            assignment_version, assigned_at
                        ) VALUES (?, ?, 1, ?, ?, ?, ?, ?, 1, ?)
                        """,
                        (
                            collection_id,
                            item["item_id"],
                            reviewer_id,
                            role,
                            slot,
                            state,
                            int(item["version"]),
                            timestamp,
                        ),
                    )
            connection.execute(
                """
                INSERT INTO gr_audit_events (
                    collection_id, item_id, action, version, payload_json,
                    created_at
                ) VALUES (?, NULL, 'review_workflow_configured', NULL, ?, ?)
                """,
                (
                    collection_id,
                    json.dumps(
                        {
                            "policy": policy,
                            "reviewer_ids": list(normalized_ids),
                            "item_count": len(items),
                            **({"batch_size": batch_size} if generous else {}),
                        },
                        sort_keys=True,
                    ),
                    timestamp,
                ),
            )
        return self.get_collection(collection_id)

    def list_assignments(
        self,
        collection_id: str,
        *,
        item_id: str | None = None,
        reviewer_id: str | None = None,
    ) -> list[ReviewAssignment]:
        """List persisted review assignments with reviewer names."""
        clauses = ["a.collection_id = ?"]
        parameters: list[Any] = [collection_id]
        if item_id is not None:
            clauses.append("a.item_id = ?")
            parameters.append(item_id)
        if reviewer_id is not None:
            clauses.append("a.reviewer_id = ?")
            parameters.append(reviewer_id)
        query = (
            "SELECT a.*, r.display_name AS reviewer_name "
            "FROM gr_review_assignments AS a "
            "JOIN gr_reviewers AS r ON r.reviewer_id = a.reviewer_id "
            "WHERE "
            + " AND ".join(clauses)
            + " ORDER BY a.item_id, a.round_no, a.role DESC, a.slot"
        )
        with self._connection() as connection:
            rows = connection.execute(query, parameters).fetchall()
        return [self._assignment(row) for row in rows]

    def list_outcomes(
        self,
        collection_id: str,
        *,
        item_id: str | None = None,
    ) -> list[ReviewOutcome]:
        """List final managed-review outcomes."""
        query = "SELECT * FROM gr_review_outcomes WHERE collection_id = ?"
        parameters: list[Any] = [collection_id]
        if item_id is not None:
            query += " AND item_id = ?"
            parameters.append(item_id)
        query += " ORDER BY item_id, round_no"
        with self._connection() as connection:
            rows = connection.execute(query, parameters).fetchall()
        return [self._outcome(row) for row in rows]

    def final_review_authors(self, collection_id: str) -> dict[str, list[str]]:
        """Name only submitted reviewers of the final round of currently reviewed masks."""
        authors: dict[str, list[str]] = {}
        with self._connection() as db:
            rows = db.execute('''
                SELECT a.item_id, r.display_name FROM gr_review_assignments a
                JOIN gr_reviewers r ON r.reviewer_id = a.reviewer_id
                JOIN gr_review_outcomes o USING (collection_id, item_id, round_no)
                JOIN gr_items i USING (collection_id, item_id)
                WHERE a.collection_id = ? AND i.review_state = 'reviewed' AND a.state = 'submitted'
                  AND NOT EXISTS (SELECT 1 FROM gr_review_assignments newer
                    WHERE newer.collection_id = a.collection_id AND newer.item_id = a.item_id
                    AND newer.round_no > a.round_no)
                ORDER BY a.item_id, a.slot, r.display_name''', (collection_id,))
            for row in rows:
                authors.setdefault(row['item_id'], []).append(row['display_name'])
        return authors
