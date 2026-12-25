"""Claim disjoint batches from a shared review pool."""

from __future__ import annotations

import json
import sqlite3
from typing import Sequence

from ..review_workflow import GENEROUS_REVIEW_POLICY
from .base import ReviewRepositoryError, _now
from .items import ItemStore


_UNCLAIMED = """
    SELECT i.item_id, i.version FROM gr_items AS i
    WHERE i.collection_id = ? AND i.review_state = 'pending'
      AND NOT EXISTS (
        SELECT 1 FROM gr_review_assignments AS a
        WHERE a.collection_id = i.collection_id AND a.item_id = i.item_id
      )
      AND NOT EXISTS (
        SELECT 1 FROM gr_geometry_proposals AS p
        WHERE p.collection_id = i.collection_id AND p.proposal_id = i.source_id
          AND p.materialized_item_id = i.item_id AND p.kind = 'new' AND p.state = 'accepted'
      )
      AND NOT EXISTS (
        SELECT 1 FROM gr_audit_events AS creator
        WHERE creator.collection_id = i.collection_id AND creator.item_id = i.item_id
          AND creator.version = 1 AND creator.action = 'manual_created'
          AND creator.actor_reviewer_id IS NOT NULL
      )
"""


def active_participant(
    connection: sqlite3.Connection, collection_id: str, reviewer_id: str,
) -> sqlite3.Row | None:
    """Resolve the same active participant for authentication, creation and duplication."""
    return connection.execute(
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


def authored_captures(
    connection: sqlite3.Connection, collection_id: str, reviewer_id: str,
) -> set[str]:
    """Find unassigned contributions and pending copies owned by their creator."""
    return {row[0] for row in connection.execute(
        """
        SELECT i.item_id FROM gr_items AS i
        WHERE i.collection_id = ? AND (
            EXISTS (
                SELECT 1 FROM gr_geometry_proposals AS p
                WHERE p.collection_id = i.collection_id AND p.materialized_item_id = i.item_id
                  AND p.reviewer_id = ? AND p.kind = 'new'
                  AND p.state = 'accepted' AND i.source_id = p.proposal_id
            ) OR EXISTS (
                SELECT 1 FROM gr_audit_events AS creator
                WHERE creator.collection_id = i.collection_id AND creator.item_id = i.item_id
                  AND creator.version = 1 AND creator.action = 'manual_created'
                  AND creator.actor_reviewer_id = ?
            )
          )
          AND NOT EXISTS (
              SELECT 1 FROM gr_review_assignments AS a
              WHERE a.collection_id = i.collection_id AND a.item_id = i.item_id
          )
        """,
        (collection_id, reviewer_id, reviewer_id),
    )}


class PoolStore(ItemStore):
    """Keep pool membership and all reservations in the review GeoPackage."""

    @staticmethod
    def _create_pool(
        connection: sqlite3.Connection,
        collection_id: str,
        reviewer_ids: Sequence[str],
        batch_size: int,
    ) -> None:
        connection.execute(
            "INSERT INTO gr_review_pools VALUES (?, ?)", (collection_id, batch_size),
        )
        connection.executemany(
            "INSERT INTO gr_review_pool_members VALUES (?, ?)",
            [(collection_id, reviewer_id) for reviewer_id in reviewer_ids],
        )

    def review_pool(self, collection_id: str) -> tuple[int, set[str], int]:
        """Return batch size, participant IDs, and the number of unclaimed items."""
        with self._connection() as connection:
            pool = connection.execute(
                "SELECT batch_size FROM gr_review_pools WHERE collection_id = ?", (collection_id,),
            ).fetchone()
            if pool is None:
                raise ReviewRepositoryError("La col·lecció no té una revisió A estall.")
            members = connection.execute(
                "SELECT reviewer_id FROM gr_review_pool_members WHERE collection_id = ?", (collection_id,),
            ).fetchall()
            remaining = connection.execute(
                f"SELECT COUNT(*) FROM ({_UNCLAIMED})", (collection_id,),
            ).fetchone()[0]
        return int(pool["batch_size"]), {row["reviewer_id"] for row in members}, int(remaining)

    def pool_capture_counts(self, collection_id: str) -> dict[str, int]:
        """Count pending and total captures, including reviews made before opening the pool."""
        with self._connection() as connection:
            total, pending = connection.execute(
                """
                SELECT COUNT(*), COUNT(CASE WHEN review_state = 'pending' THEN 1 END)
                FROM gr_items WHERE collection_id = ?
                """,
                (collection_id,),
            ).fetchone()
        return {"capture_count": total, "pending_count": pending}

    def add_pool_member(self, collection_id: str, reviewer_id: str) -> None:
        """Let an additional active reviewer help without redistributing any batches."""
        with self._connection(write=True) as connection:
            row = connection.execute(
                """
                SELECT 1 FROM gr_review_pools p CROSS JOIN gr_reviewers r
                WHERE p.collection_id = ? AND r.reviewer_id = ? AND r.active = 1
                """,
                (collection_id, reviewer_id),
            ).fetchone()
            if row is None:
                raise ReviewRepositoryError("Cal una revisió A estall i un perfil de revisor actiu.")
            inserted = connection.execute(
                "INSERT OR IGNORE INTO gr_review_pool_members VALUES (?, ?)", (collection_id, reviewer_id),
            )
            if inserted.rowcount:
                connection.execute(
                    """
                    INSERT INTO gr_audit_events (collection_id, action, payload_json, created_at)
                    VALUES (?, 'review_pool_member_added', ?, ?)
                    """,
                    (collection_id, json.dumps({"reviewer_id": reviewer_id}), _now()),
                )

    def claim_review_batch(self, collection_id: str, reviewer_id: str) -> list[str]:
        """Atomically assign the next batch; a retry cannot reserve a second one."""
        timestamp = _now()
        with self._connection(write=True) as connection:
            pool = connection.execute(
                """
                SELECT p.batch_size FROM gr_review_pools p
                JOIN gr_review_pool_members m USING (collection_id)
                JOIN gr_reviewers r USING (reviewer_id)
                WHERE p.collection_id = ? AND m.reviewer_id = ? AND r.active = 1
                """,
                (collection_id, reviewer_id),
            ).fetchone()
            if pool is None:
                raise ReviewRepositoryError("La persona no forma part de la revisió A estall.")
            unfinished = connection.execute(
                """
                SELECT 1 FROM gr_review_assignments
                WHERE collection_id = ? AND reviewer_id = ?
                  AND state = 'assigned' AND decision IS NULL LIMIT 1
                """,
                (collection_id, reviewer_id),
            ).fetchone()
            if unfinished:
                return []
            items = connection.execute(
                f"{_UNCLAIMED} ORDER BY i.sort_key, i.item_id LIMIT ?",
                (collection_id, pool["batch_size"]),
            ).fetchall()
            if not items:
                return []
            connection.executemany(
                """
                INSERT INTO gr_review_assignments (
                    collection_id, item_id, round_no, reviewer_id,
                    role, slot, state, base_item_version, assigned_at
                ) VALUES (?, ?, 1, ?, 'primary', 1, 'assigned', ?, ?)
                """,
                [(collection_id, row["item_id"], reviewer_id, row["version"], timestamp) for row in items],
            )
            claimed = [str(row["item_id"]) for row in items]
            connection.execute(
                """
                INSERT INTO gr_audit_events (
                    collection_id, action, payload_json, created_at, actor_reviewer_id
                ) VALUES (?, 'review_batch_claimed', ?, ?, ?)
                """,
                (collection_id, json.dumps({"item_ids": claimed}), timestamp, reviewer_id),
            )
            return claimed
