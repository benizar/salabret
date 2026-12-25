"""Independent edit/new geometry proposals and their resolution."""

from __future__ import annotations

import json
import sqlite3
from typing import Any, Sequence
from ..models import GeometryProposal
from ..review_workflow import (
    ASSIGNED_REVIEW_POLICIES, GENEROUS_REVIEW_POLICY, QUEUE_REVIEW_POLICIES,
)

from .base import ItemNotFoundError, ReviewRepositoryError, VersionConflictError, _now
from .items import ItemStore
from .pool import authored_captures


class GeometryStore(ItemStore):
    """Independent edit/new geometry proposals and their resolution."""

    def insert_duplicate(
        self, collection_id: str, source_id: str, version: int,
        row: dict[str, Any], reviewer_id: str | None,
    ) -> ReviewItem:
        """Queue a copy after the spatial candidates without deciding its source."""
        with self._connection(write=True) as connection:
            source = connection.execute(
                """
                SELECT i.version, c.review_policy FROM gr_items i
                JOIN gr_collections c USING (collection_id)
                WHERE i.collection_id = ? AND i.item_id = ?
                """, (collection_id, source_id),
            ).fetchone()
            if source is None:
                raise ItemNotFoundError(f"Review item not found: {source_id}")
            if reviewer_id is None:
                self._require_single_write(connection, collection_id)
            else:
                reviewer = self._participant(connection, collection_id, reviewer_id)
                assigned = connection.execute(
                    """
                    SELECT 1 FROM gr_review_assignments a
                    WHERE a.collection_id = ? AND a.item_id = ? AND a.reviewer_id = ?
                      AND a.state IN ('assigned', 'submitted')
                      AND a.round_no = (SELECT MAX(round_no) FROM gr_review_assignments
                        WHERE collection_id = a.collection_id AND item_id = a.item_id)
                    """, (collection_id, source_id, reviewer_id),
                ).fetchone()
                if reviewer is None or (
                    not assigned and source_id not in authored_captures(connection, collection_id, reviewer_id)
                ):
                    raise ReviewRepositoryError("Només pots duplicar una captura que pots revisar.")
                row["properties"].update(
                    review_contribution_reviewer_id=reviewer_id,
                    review_contribution_reviewer_name=reviewer["display_name"],
                )
            if source["version"] != version:
                raise VersionConflictError(version, source["version"])
            timestamp = _now()
            self._insert_item(connection, collection_id, {
                **row, "decision": "include", "review_state": "pending",
                "actor_reviewer_id": reviewer_id, "sort_key": f"tail:{timestamp}",
            }, "manual_created", timestamp)
        self._sync_after_mutation()
        return self.get_item(collection_id, row["item_id"])

    @staticmethod
    def _participant(
        connection: sqlite3.Connection, collection_id: str, reviewer_id: str,
    ) -> sqlite3.Row | None:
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

    def create_geometry_proposals(
        self,
        collection_id: str,
        reviewer_id: str,
        proposals: Sequence[dict[str, Any]],
    ) -> list[GeometryProposal]:
        """Store proposals and materialize new captures in one transaction when needed."""
        if not proposals:
            raise ValueError("At least one geometry proposal is required")
        timestamp = _now()
        proposal_ids: list[str] = []
        with self._connection(write=True) as connection:
            policy = connection.execute(
                "SELECT review_policy FROM gr_collections WHERE collection_id = ?",
                (collection_id,),
            ).fetchone()
            if policy is None:
                raise ItemNotFoundError(f"Collection not found: {collection_id}")
            distributed = policy["review_policy"] in ASSIGNED_REVIEW_POLICIES
            shared_pool = policy["review_policy"] == GENEROUS_REVIEW_POLICY
            reviewer = self._participant(connection, collection_id, reviewer_id)
            if reviewer is None:
                raise ReviewRepositoryError("Només les persones participants poden afegir captures.")
            for proposal in proposals:
                proposal_id = str(proposal["proposal_id"])
                kind = str(proposal["kind"])
                source_item_id = proposal.get("source_item_id")
                base_item_version = proposal.get("base_item_version")
                accept = proposal.get("accept", False)
                new_capture = kind == "new" and (shared_pool or accept)
                if accept and (kind != "new" or policy["review_policy"] not in QUEUE_REVIEW_POLICIES):
                    raise ReviewRepositoryError("L’acceptació directa només està disponible per a captures noves.")
                if distributed and not new_capture and kind != "edit":
                    raise ReviewRepositoryError("La revisió repartida treballa amb captures existents.")
                if kind == "edit":
                    assignment = connection.execute(
                        """
                        SELECT 1 FROM gr_review_assignments AS a
                        WHERE a.collection_id = ? AND a.item_id = ? AND a.reviewer_id = ?
                          AND a.state IN ('assigned', 'submitted')
                          AND a.round_no = (SELECT MAX(latest.round_no) FROM gr_review_assignments AS latest
                            WHERE latest.collection_id = a.collection_id AND latest.item_id = a.item_id)
                        """,
                        (collection_id, source_item_id, reviewer_id),
                    ).fetchone()
                    if assignment is None:
                        raise ReviewRepositoryError("Només es poden proposar contorns per a captures de la teua ronda.")
                    current = connection.execute(
                        """
                        SELECT version FROM gr_items
                        WHERE collection_id = ? AND item_id = ?
                        """,
                        (collection_id, source_item_id),
                    ).fetchone()
                    if current is None:
                        raise ItemNotFoundError(
                            f"Review item not found: {collection_id}/{source_item_id}"
                        )
                    if int(current["version"]) != int(base_item_version or 0):
                        raise VersionConflictError(
                            int(base_item_version or 0),
                            int(current["version"]),
                        )
                elif kind != "new":
                    raise ValueError(f"Unsupported geometry proposal kind: {kind}")
                connection.execute(
                    """
                    INSERT INTO gr_geometry_proposals (
                        proposal_id, collection_id, source_item_id, round_no,
                        reviewer_id, kind, geometry_wkb, properties_json,
                        base_item_version, state, created_at
                    ) VALUES (?, ?, ?, 1, ?, ?, ?, ?, ?, 'submitted', ?)
                    """,
                    (
                        proposal_id,
                        collection_id,
                        source_item_id,
                        reviewer_id,
                        kind,
                        proposal["geometry_wkb"],
                        json.dumps(proposal.get("properties", {}), sort_keys=True),
                        base_item_version,
                        timestamp,
                    ),
                )
                materialized_item_id = None
                if new_capture:
                    suffix = proposal_id.removeprefix("proposal-")
                    materialized_item_id = f"contribution-{suffix}"
                    contribution = {
                        "proposal_id": proposal_id, "reviewer_id": reviewer_id,
                        "reviewer_name": reviewer["display_name"], "kind": "new",
                    }
                    self._insert_item(connection, collection_id, {
                        "item_id": materialized_item_id, "geometry_wkb": proposal["geometry_wkb"],
                        "properties": {
                            **proposal.get("properties", {}),
                            "review_contribution": contribution,
                            "review_contribution_reviewer_id": reviewer_id,
                            "review_contribution_reviewer_name": reviewer["display_name"],
                        },
                        "source_id": proposal_id, "decision": "include",
                        "review_state": "reviewed" if accept else "pending",
                        "sort_key": proposal["sort_key"],
                    }, "new_proposal_materialized", timestamp)
                    connection.execute(
                        """
                        UPDATE gr_geometry_proposals
                        SET materialized_item_id = ?, materialized_item_version = 1,
                            state = ?, resolved_at = ?
                        WHERE proposal_id = ?
                        """,
                        (materialized_item_id, "accepted" if accept else "submitted",
                         timestamp if accept else None, proposal_id),
                    )
                connection.execute(
                    """
                    INSERT INTO gr_audit_events (
                        collection_id, item_id, action, version,
                        payload_json, created_at, actor_reviewer_id
                    ) VALUES (?, ?, ?, NULL, ?, ?, ?)
                    """,
                    (
                        collection_id,
                        source_item_id or materialized_item_id,
                        (
                            "geometry_edit_proposed"
                            if kind == "edit"
                            else "new_mask_accepted" if accept else "new_mask_proposed"
                        ),
                        json.dumps(
                            {
                                **proposal.get("payload", {}),
                                "proposal_id": proposal_id,
                                "base_item_version": base_item_version,
                            },
                            sort_keys=True,
                        ),
                        timestamp,
                        reviewer_id,
                    ),
                )
                proposal_ids.append(proposal_id)
        if any(proposal["kind"] == "new" and (shared_pool or proposal.get("accept")) for proposal in proposals):
            self._sync_after_mutation()
        return self.list_geometry_proposals(
            collection_id,
            proposal_ids=proposal_ids,
        )

    def list_geometry_proposals(
        self,
        collection_id: str,
        *,
        reviewer_id: str | None = None,
        state: str | None = None,
        proposal_ids: Sequence[str] | None = None,
    ) -> list[GeometryProposal]:
        """List geometry proposals with reviewer attribution."""
        clauses = ["p.collection_id = ?"]
        parameters: list[Any] = [collection_id]
        if reviewer_id is not None:
            clauses.append("p.reviewer_id = ?")
            parameters.append(reviewer_id)
        if state is not None:
            clauses.append("p.state = ?")
            parameters.append(state)
        if proposal_ids is not None:
            identifiers = tuple(str(value) for value in proposal_ids)
            if not identifiers:
                return []
            clauses.append(
                "p.proposal_id IN (" + ", ".join("?" for _ in identifiers) + ")"
            )
            parameters.extend(identifiers)
        query = (
            "SELECT p.*, r.display_name AS reviewer_name "
            "FROM gr_geometry_proposals AS p "
            "JOIN gr_reviewers AS r ON r.reviewer_id = p.reviewer_id "
            "WHERE "
            + " AND ".join(clauses)
            + " ORDER BY p.created_at, p.proposal_id"
        )
        with self._connection() as connection:
            rows = connection.execute(query, parameters).fetchall()
        return [self._geometry_proposal(row) for row in rows]

    def resolve_geometry_proposal(
        self,
        collection_id: str,
        proposal_id: str,
        resolver_id: str,
        *,
        accept: bool,
        materialized_item_id: str | None = None,
        sort_key: str | None = None,
    ) -> GeometryProposal:
        """Resolve one proposal and enqueue accepted geometry for revalidation."""
        timestamp = _now()
        with self._connection(write=True) as connection:
            policy = connection.execute(
                "SELECT review_policy FROM gr_collections WHERE collection_id = ?",
                (collection_id,),
            ).fetchone()
            if policy is not None and policy["review_policy"] in ASSIGNED_REVIEW_POLICIES:
                raise ReviewRepositoryError("En la revisió repartida, l’edició es resol amb la decisió de la captura.")
            resolver = connection.execute(
                """
                SELECT 1 FROM gr_reviewers AS r
                WHERE r.reviewer_id = ? AND r.active = 1
                  AND EXISTS (
                    SELECT 1 FROM gr_review_assignments AS a
                    WHERE a.collection_id = ? AND a.reviewer_id = r.reviewer_id
                  )
                """,
                (resolver_id, collection_id),
            ).fetchone()
            if resolver is None:
                raise ValueError("The resolver must belong to the review roster")
            proposal = connection.execute(
                """
                SELECT p.*, r.display_name AS reviewer_name
                FROM gr_geometry_proposals AS p
                JOIN gr_reviewers AS r ON r.reviewer_id = p.reviewer_id
                WHERE p.collection_id = ? AND p.proposal_id = ?
                """,
                (collection_id, proposal_id),
            ).fetchone()
            if proposal is None:
                raise ItemNotFoundError(f"Geometry proposal not found: {proposal_id}")
            if proposal["state"] != "submitted":
                raise ReviewRepositoryError(
                    f"Geometry proposal is already resolved: {proposal_id}"
                )
            if not accept:
                connection.execute(
                    """
                    UPDATE gr_geometry_proposals
                    SET state = 'rejected', resolved_at = ?
                    WHERE proposal_id = ? AND state = 'submitted'
                    """,
                    (timestamp, proposal_id),
                )
                connection.execute(
                    """
                    INSERT INTO gr_audit_events (
                        collection_id, item_id, action, version,
                        payload_json, created_at, actor_reviewer_id
                    ) VALUES (?, ?, 'geometry_proposal_rejected', NULL, ?, ?, ?)
                    """,
                    (
                        collection_id,
                        proposal["source_item_id"],
                        json.dumps({"proposal_id": proposal_id}, sort_keys=True),
                        timestamp,
                        resolver_id,
                    ),
                )
            else:
                contribution = {
                    "proposal_id": proposal_id,
                    "reviewer_id": proposal["reviewer_id"],
                    "reviewer_name": proposal["reviewer_name"],
                    "kind": proposal["kind"],
                }
                properties = json.loads(str(proposal["properties_json"]))
                properties["review_contribution"] = contribution
                properties["review_contribution_reviewer_id"] = proposal[
                    "reviewer_id"
                ]
                properties["review_contribution_reviewer_name"] = proposal[
                    "reviewer_name"
                ]
                if proposal["kind"] == "edit":
                    item_id = str(proposal["source_item_id"])
                    current = connection.execute(
                        """
                        SELECT * FROM gr_items
                        WHERE collection_id = ? AND item_id = ?
                        """,
                        (collection_id, item_id),
                    ).fetchone()
                    base = connection.execute(
                        """
                        SELECT geometry_wkb FROM gr_item_versions
                        WHERE collection_id = ? AND item_id = ? AND version = ?
                        """,
                        (
                            collection_id,
                            item_id,
                            int(proposal["base_item_version"]),
                        ),
                    ).fetchone()
                    if current is None or base is None:
                        raise ItemNotFoundError(
                            f"Proposal source version not found: {item_id}"
                        )
                    if bytes(current["geometry_wkb"]) != bytes(base["geometry_wkb"]):
                        raise ReviewRepositoryError(
                            f"Candidate geometry changed after proposal: {item_id}"
                        )
                    self._update_item(
                        connection,
                        collection_id,
                        item_id,
                        expected_version=int(current["version"]),
                        action="geometry_proposal_materialized",
                        changes={
                            "geometry_wkb": proposal["geometry_wkb"],
                            "properties_json": json.dumps(properties, sort_keys=True),
                            "decision": "include",
                            "review_state": "pending",
                            "removal_reason": None,
                            "sort_key": sort_key or current["sort_key"],
                        },
                        payload={"proposal_id": proposal_id, "contribution": contribution},
                        timestamp=timestamp,
                        actor_reviewer_id=resolver_id,
                    )
                    materialized_version = int(current["version"]) + 1
                    connection.execute(
                        """
                        UPDATE gr_geometry_proposals
                        SET state = 'superseded', resolved_at = ?
                        WHERE collection_id = ? AND source_item_id = ?
                          AND proposal_id != ? AND state = 'submitted'
                        """,
                        (timestamp, collection_id, item_id, proposal_id),
                    )
                else:
                    if not materialized_item_id or not sort_key:
                        raise ValueError(
                            "A new accepted proposal requires item_id and sort_key"
                        )
                    item_id = materialized_item_id
                    materialized_version = 1
                    values = (
                        collection_id,
                        item_id,
                        proposal["geometry_wkb"],
                        json.dumps(properties, sort_keys=True),
                        proposal_id,
                        "include",
                        "pending",
                        sort_key,
                        timestamp,
                        timestamp,
                    )
                    try:
                        connection.execute(
                            """
                            INSERT INTO gr_items (
                                collection_id, item_id, geometry_wkb, properties_json,
                                source_id, decision, review_state, removal_reason,
                                version, sort_key, created_at, updated_at
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, NULL, 1, ?, ?, ?)
                            """,
                            values,
                        )
                    except sqlite3.IntegrityError as error:
                        raise ReviewRepositoryError(
                            f"Materialized item already exists: {item_id}"
                        ) from error
                    connection.execute(
                        """
                        INSERT INTO gr_item_versions (
                            collection_id, item_id, version, action, geometry_wkb,
                            properties_json, source_id, decision, review_state,
                            removal_reason, created_at
                        ) VALUES (?, ?, 1, 'new_proposal_materialized', ?, ?, ?,
                                  'include', 'pending', NULL, ?)
                        """,
                        (
                            collection_id,
                            item_id,
                            proposal["geometry_wkb"],
                            json.dumps(properties, sort_keys=True),
                            proposal_id,
                            timestamp,
                        ),
                    )
                    connection.execute(
                        """
                        INSERT INTO gr_audit_events (
                            collection_id, item_id, action, version,
                            payload_json, created_at, actor_reviewer_id
                        ) VALUES (?, ?, 'new_proposal_materialized', 1, ?, ?, ?)
                        """,
                        (
                            collection_id,
                            item_id,
                            json.dumps(
                                {"proposal_id": proposal_id, "contribution": contribution},
                                sort_keys=True,
                            ),
                            timestamp,
                            resolver_id,
                        ),
                    )
                connection.execute(
                    """
                    UPDATE gr_geometry_proposals
                    SET state = 'accepted', materialized_item_id = ?,
                        materialized_item_version = ?, resolved_at = ?
                    WHERE proposal_id = ? AND state = 'submitted'
                    """,
                    (
                        item_id,
                        materialized_version,
                        timestamp,
                        proposal_id,
                    ),
                )
                roster = connection.execute(
                    """
                    SELECT DISTINCT r.reviewer_id, r.display_name
                    FROM gr_review_assignments AS a
                    JOIN gr_reviewers AS r ON r.reviewer_id = a.reviewer_id
                    WHERE a.collection_id = ? AND r.active = 1
                    ORDER BY r.display_name COLLATE NOCASE, r.reviewer_id
                    """,
                    (collection_id,),
                ).fetchall()
                next_round = max(
                    int(proposal["round_no"]),
                    int(
                        connection.execute(
                            """
                            SELECT COALESCE(MAX(round_no), 0) AS value
                            FROM gr_review_assignments
                            WHERE collection_id = ? AND item_id = ?
                            """,
                            (collection_id, item_id),
                        ).fetchone()["value"]
                    ),
                ) + 1
                for slot, reviewer in enumerate(roster, start=1):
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
                            item_id,
                            next_round,
                            reviewer["reviewer_id"],
                            slot,
                            materialized_version,
                            timestamp,
                        ),
                    )
                connection.execute(
                    """
                    INSERT INTO gr_audit_events (
                        collection_id, item_id, action, version,
                        payload_json, created_at, actor_reviewer_id
                    ) VALUES (?, ?, 'geometry_proposal_accepted', ?, ?, ?, ?)
                    """,
                    (
                        collection_id,
                        item_id,
                        materialized_version,
                        json.dumps(
                            {
                                "proposal_id": proposal_id,
                                "contributor_reviewer_id": proposal["reviewer_id"],
                                "revalidation_round": next_round,
                                "reviewer_ids": [row["reviewer_id"] for row in roster],
                            },
                            sort_keys=True,
                        ),
                        timestamp,
                        resolver_id,
                    ),
                )
        self._sync_after_mutation()
        return self.list_geometry_proposals(
            collection_id,
            proposal_ids=[proposal_id],
        )[0]
