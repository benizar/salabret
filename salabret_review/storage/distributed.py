"""Commit the assigned reviewer's contour with their final decision."""

from __future__ import annotations

import json
import sqlite3
from typing import Any


def distributed_geometry(
    connection: sqlite3.Connection,
    current: sqlite3.Row,
    assignment: sqlite3.Row,
    decision: str,
    timestamp: str,
    *,
    use_saved_edit: bool = True,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Resolve the latest own edit and close the other drafts in the same vote."""
    collection_id, item_id = current["collection_id"], current["item_id"]
    reviewer_id = assignment["reviewer_id"]
    proposal = None
    if decision == "include" and use_saved_edit:
        proposal = connection.execute(
            """
            SELECT * FROM gr_geometry_proposals
            WHERE collection_id = ? AND source_item_id = ? AND reviewer_id = ?
              AND round_no = ? AND base_item_version = ? AND state = 'submitted'
            ORDER BY created_at DESC, proposal_id DESC
            LIMIT 1
            """,
            (
                collection_id, item_id, reviewer_id, assignment["round_no"],
                current["version"],
            ),
        ).fetchone()
    changes: dict[str, Any] = {}
    audit: dict[str, Any] = {}
    new_proposal = connection.execute(
        """
        UPDATE gr_geometry_proposals
        SET state = ?, materialized_item_version = ?, resolved_at = ?
        WHERE proposal_id = ? AND collection_id = ? AND materialized_item_id = ?
          AND kind = 'new' AND state = 'submitted'
        """,
        ("accepted" if decision == "include" else "rejected", current["version"] + 1,
         timestamp, current["source_id"], collection_id, item_id),
    )
    if new_proposal.rowcount:
        audit["new_proposal_id"] = current["source_id"]
    if proposal is not None:
        proposal_id = proposal["proposal_id"]
        connection.execute(
            """
            UPDATE gr_geometry_proposals
            SET state = 'accepted', materialized_item_id = ?,
                materialized_item_version = ?, resolved_at = ?
            WHERE proposal_id = ?
            """,
            (item_id, current["version"] + 1, timestamp, proposal_id),
        )
        changes["geometry_wkb"] = proposal["geometry_wkb"]
        properties = json.loads(proposal["properties_json"])
        properties.pop("review_follow_up", None)
        properties.pop("review_follow_up_note", None)
        changes["properties_json"] = json.dumps(properties, sort_keys=True)
        audit["proposal_id"] = proposal_id
    connection.execute(
        """
        UPDATE gr_geometry_proposals
        SET state = 'superseded', resolved_at = ?
        WHERE collection_id = ? AND source_item_id = ? AND reviewer_id = ?
          AND round_no = ? AND state = 'submitted'
        """,
        (timestamp, collection_id, item_id, reviewer_id, assignment["round_no"]),
    )
    return changes, audit
