"""Describe independent review assignments, rounds and geometry proposals."""

from __future__ import annotations

from typing import Any
import sqlite3

from salabret_review.review_workflow import (
    ALL_REVIEW_POLICY, ASSIGNED_REVIEW_POLICIES, GENEROUS_REVIEW_POLICY,
)


def _review_workflow_statistics(
    connection: sqlite3.Connection,
) -> dict[str, Any] | None:
    """Aggregate managed-review progress when the workspace supports it."""

    required_columns = {
        "gr_collections": {"collection_id", "name", "purpose", "review_policy"},
        "gr_reviewers": {"reviewer_id", "display_name", "active"},
        "gr_review_assignments": {
            "collection_id",
            "item_id",
            "round_no",
            "reviewer_id",
            "role",
            "state",
            "decision",
        },
        "gr_review_outcomes": {
            "collection_id",
            "item_id",
            "round_no",
            "final_decision",
            "resolution",
        },
    }
    for table_name, columns in required_columns.items():
        table = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            (table_name,),
        ).fetchone()
        if table is None:
            return None
        available = {
            str(row["name"])
            for row in connection.execute(
                f'PRAGMA table_info("{table_name}")'
            ).fetchall()
        }
        if not columns.issubset(available):
            return None

    collection_rows = connection.execute(
        """
        SELECT c.collection_id, c.name, c.review_policy,
               COUNT(i.item_id) AS item_count
        FROM gr_collections AS c
        LEFT JOIN gr_items AS i ON i.collection_id = c.collection_id
        WHERE c.purpose = 'mask_output' AND c.review_policy != 'single'
        GROUP BY c.collection_id, c.name, c.review_policy
        ORDER BY c.name, c.collection_id
        """
    ).fetchall()
    if not collection_rows:
        return None

    collections: dict[str, dict[str, Any]] = {
        str(row["collection_id"]): {
            "collection_id": str(row["collection_id"]),
            "name": str(row["name"]),
            "policy": str(row["review_policy"]),
            "item_count": int(row["item_count"]),
            "finalized_items": 0,
            "finalization_percent": 0.0,
            "assignments": 0,
            "submitted": 0,
            "open": 0,
            "awaiting_adjudication": 0,
            "disagreements": 0,
            "states": {},
            "rounds": [],
            "proposals": {
                "total": 0,
                "edit": 0,
                "new": 0,
                "submitted": 0,
                "accepted": 0,
                "rejected": 0,
                "superseded": 0,
                "materialized": 0,
            },
        }
        for row in collection_rows
    }

    reviewer_rows = connection.execute(
        """
        SELECT reviewer_id, display_name, active
        FROM gr_reviewers
        ORDER BY display_name, reviewer_id
        """
    ).fetchall()
    reviewers: dict[str, dict[str, Any]] = {
        str(row["reviewer_id"]): {
            "reviewer_id": str(row["reviewer_id"]),
            "display_name": str(row["display_name"]),
            "active": bool(row["active"]),
            "assignments": 0,
            "submitted": 0,
            "open": 0,
            "roles": {},
            "decisions": {},
            "proposals": {
                "total": 0,
                "edit": 0,
                "new": 0,
                "submitted": 0,
                "accepted": 0,
                "rejected": 0,
                "superseded": 0,
                "materialized": 0,
            },
        }
        for row in reviewer_rows
    }

    assignments = {
        "total": 0,
        "submitted": 0,
        "open": 0,
        "blocked": 0,
        "cancelled": 0,
        "completion_percent": 0.0,
        "roles": {},
        "states": {},
        "decisions": {},
    }
    assignment_rows = connection.execute(
        """
        SELECT a.collection_id, a.reviewer_id, a.role, a.state, a.decision,
               COUNT(*) AS assignment_count
        FROM gr_review_assignments AS a
        JOIN gr_collections AS c ON c.collection_id = a.collection_id
        WHERE c.purpose = 'mask_output' AND c.review_policy != 'single'
        GROUP BY a.collection_id, a.reviewer_id, a.role, a.state, a.decision
        ORDER BY a.collection_id, a.reviewer_id, a.role, a.state, a.decision
        """
    ).fetchall()
    for row in assignment_rows:
        collection_id = str(row["collection_id"])
        reviewer_id = str(row["reviewer_id"])
        role = str(row["role"])
        state = str(row["state"])
        decision = str(row["decision"]) if row["decision"] is not None else None
        count = int(row["assignment_count"])

        assignments["total"] += count
        assignments["states"][state] = assignments["states"].get(state, 0) + count
        role_counts = assignments["roles"].setdefault(
            role, {"total": 0, "states": {}}
        )
        role_counts["total"] += count
        role_counts["states"][state] = (
            role_counts["states"].get(state, 0) + count
        )
        if state == "submitted":
            assignments["submitted"] += count
            if decision is not None:
                assignments["decisions"][decision] = (
                    assignments["decisions"].get(decision, 0) + count
                )
        elif state == "assigned":
            assignments["open"] += count
        elif state == "blocked":
            assignments["blocked"] += count
        elif state == "cancelled":
            assignments["cancelled"] += count

        collection = collections[collection_id]
        collection["assignments"] += count
        if state == "submitted":
            collection["submitted"] += count
        elif state == "assigned":
            collection["open"] += count
            if role == "adjudicator":
                collection["awaiting_adjudication"] += count

        reviewer = reviewers.get(reviewer_id)
        if reviewer is None:
            reviewer = {
                "reviewer_id": reviewer_id,
                "display_name": reviewer_id,
                "active": False,
                "assignments": 0,
                "submitted": 0,
                "open": 0,
                "roles": {},
                "decisions": {},
                "proposals": {
                    "total": 0,
                    "edit": 0,
                    "new": 0,
                    "submitted": 0,
                    "accepted": 0,
                    "rejected": 0,
                    "superseded": 0,
                    "materialized": 0,
                },
            }
            reviewers[reviewer_id] = reviewer
        reviewer["assignments"] += count
        if state == "submitted":
            reviewer["submitted"] += count
            if decision is not None:
                reviewer["decisions"][decision] = (
                    reviewer["decisions"].get(decision, 0) + count
                )
        elif state == "assigned":
            reviewer["open"] += count
        reviewer_role = reviewer["roles"].setdefault(
            role, {"total": 0, "states": {}}
        )
        reviewer_role["total"] += count
        reviewer_role["states"][state] = (
            reviewer_role["states"].get(state, 0) + count
        )

    actionable = assignments["submitted"] + assignments["open"]
    assignments["completion_percent"] = (
        round(100.0 * assignments["submitted"] / actionable, 1)
        if actionable
        else 0.0
    )
    assignments["roles"] = {
        key: assignments["roles"][key] for key in sorted(assignments["roles"])
    }
    assignments["states"] = {
        key: assignments["states"][key] for key in sorted(assignments["states"])
    }
    assignments["decisions"] = {
        key: assignments["decisions"][key]
        for key in sorted(assignments["decisions"])
    }
    round_rows = connection.execute(
        """
        SELECT a.collection_id, a.round_no,
               COUNT(*) AS assignment_count,
               COUNT(DISTINCT a.item_id) AS item_count,
               SUM(CASE WHEN a.state = 'submitted' THEN 1 ELSE 0 END) AS submitted,
               SUM(CASE WHEN a.state = 'assigned' THEN 1 ELSE 0 END) AS open
        FROM gr_review_assignments AS a
        JOIN gr_collections AS c ON c.collection_id = a.collection_id
        WHERE c.purpose = 'mask_output' AND c.review_policy != 'single'
        GROUP BY a.collection_id, a.round_no
        ORDER BY a.collection_id, a.round_no
        """
    ).fetchall()
    rounds = [
        {
            "collection_id": str(row["collection_id"]),
            "round_no": int(row["round_no"]),
            "kind": "initial" if int(row["round_no"]) == 1 else "revalidation",
            "item_count": int(row["item_count"]),
            "assignments": int(row["assignment_count"]),
            "submitted": int(row["submitted"] or 0),
            "open": int(row["open"] or 0),
        }
        for row in round_rows
    ]
    round_outcomes = {
        (str(row["collection_id"]), int(row["round_no"])): int(row["value"])
        for row in connection.execute(
            """
            SELECT o.collection_id, o.round_no, COUNT(*) AS value
            FROM gr_review_outcomes AS o
            JOIN gr_collections AS c ON c.collection_id = o.collection_id
            WHERE c.purpose = 'mask_output' AND c.review_policy != 'single'
            GROUP BY o.collection_id, o.round_no
            """
        ).fetchall()
    }
    for round_state in rounds:
        round_state["outcomes"] = round_outcomes.get(
            (round_state["collection_id"], round_state["round_no"]),
            0,
        )
        collections[round_state["collection_id"]]["rounds"].append(round_state)

    outcomes = {
        "total": 0,
        "resolutions": {},
        "decisions": {},
    }
    outcome_rows = connection.execute(
        """
        SELECT o.collection_id, o.resolution, o.final_decision,
               COUNT(*) AS outcome_count
        FROM gr_review_outcomes AS o
        JOIN gr_collections AS c ON c.collection_id = o.collection_id
        WHERE c.purpose = 'mask_output' AND c.review_policy != 'single'
        GROUP BY o.collection_id, o.resolution, o.final_decision
        ORDER BY o.collection_id, o.resolution, o.final_decision
        """
    ).fetchall()
    for row in outcome_rows:
        collection = collections[str(row["collection_id"])]
        resolution = "assigned" if collection["policy"] in ASSIGNED_REVIEW_POLICIES else str(row["resolution"])
        decision = str(row["final_decision"])
        count = int(row["outcome_count"])
        outcomes["total"] += count
        outcomes["resolutions"][resolution] = (
            outcomes["resolutions"].get(resolution, 0) + count
        )
        outcomes["decisions"][decision] = (
            outcomes["decisions"].get(decision, 0) + count
        )
        if resolution == "adjudication":
            collection["disagreements"] += count

    item_outcomes = {
        (str(row["collection_id"]), str(row["item_id"])): str(row["resolution"])
        for row in connection.execute(
            """
            WITH latest_round AS (
                SELECT collection_id, item_id, MAX(round_no) AS round_no
                FROM gr_review_assignments
                GROUP BY collection_id, item_id
            )
            SELECT o.collection_id, o.item_id, o.resolution
            FROM gr_review_outcomes AS o
            JOIN gr_collections AS c ON c.collection_id = o.collection_id
            JOIN latest_round AS latest
              ON latest.collection_id = o.collection_id
             AND latest.item_id = o.item_id
             AND latest.round_no = o.round_no
            WHERE c.purpose = 'mask_output' AND c.review_policy != 'single'
            ORDER BY o.collection_id, o.item_id
            """
        ).fetchall()
    }
    for collection_id, _item_id in item_outcomes:
        collections[collection_id]["finalized_items"] += 1
    item_states: dict[str, int] = {}
    item_progress_rows = connection.execute(
        """
        WITH latest_round AS (
            SELECT collection_id, item_id, MAX(round_no) AS round_no
            FROM gr_review_assignments
            GROUP BY collection_id, item_id
        )
         SELECT i.collection_id, i.item_id, i.review_state, c.review_policy,
               latest.round_no,
               SUM(CASE WHEN a.role = 'primary' THEN 1 ELSE 0 END)
                   AS primary_total,
               SUM(CASE WHEN a.role = 'primary' AND a.state = 'submitted'
                         THEN 1 ELSE 0 END) AS primary_submitted,
               SUM(CASE WHEN a.state = 'assigned' AND a.decision = 'uncertain'
                        THEN 1 ELSE 0 END) AS deferred,
               SUM(CASE WHEN a.role = 'adjudicator' AND a.state = 'assigned'
                        THEN 1 ELSE 0 END) AS adjudication_open
        FROM gr_items AS i
        JOIN gr_collections AS c ON c.collection_id = i.collection_id
        LEFT JOIN latest_round AS latest
               ON latest.collection_id = i.collection_id
              AND latest.item_id = i.item_id
        LEFT JOIN gr_review_assignments AS a
               ON a.collection_id = i.collection_id AND a.item_id = i.item_id
              AND a.round_no = latest.round_no
        WHERE c.purpose = 'mask_output' AND c.review_policy != 'single'
        GROUP BY i.collection_id, i.item_id, c.review_policy, latest.round_no
        ORDER BY i.collection_id, i.item_id
        """
    ).fetchall()
    for row in item_progress_rows:
        collection_id = str(row["collection_id"])
        item_id = str(row["item_id"])
        resolution = item_outcomes.get((collection_id, item_id))
        primary_total = int(row["primary_total"] or 0)
        primary_submitted = int(row["primary_submitted"] or 0)
        distributed = row["review_policy"] in ASSIGNED_REVIEW_POLICIES
        if resolution is not None:
            state = "finalized_assigned" if distributed else f"finalized_{resolution}"
        elif row["review_policy"] == GENEROUS_REVIEW_POLICY and row["round_no"] is None:
            if row["review_state"] == "reviewed":
                state = "finalized_before_pool"
                collections[collection_id]["finalized_items"] += 1
            else:
                state = "unclaimed"
        elif distributed and row["deferred"]:
            state = "awaiting_follow_up"
        elif int(row["adjudication_open"] or 0):
            state = "awaiting_adjudication"
        elif primary_submitted == 0:
            state = "awaiting_review"
        elif primary_submitted < primary_total:
            state = "waiting_for_peer"
        elif row["review_policy"] == ALL_REVIEW_POLICY:
            state = "disagreement"
        else:
            state = "awaiting_resolution"
        item_states[state] = item_states.get(state, 0) + 1
        collection_states = collections[collection_id]["states"]
        collection_states[state] = collection_states.get(state, 0) + 1
        if state == "disagreement":
            collections[collection_id]["disagreements"] += 1

    proposal_statistics = {
        "total": 0,
        "edit": 0,
        "new": 0,
        "submitted": 0,
        "accepted": 0,
        "rejected": 0,
        "superseded": 0,
        "materialized": 0,
    }
    proposal_table = connection.execute(
        """
        SELECT 1 FROM sqlite_master
        WHERE type = 'table' AND name = 'gr_geometry_proposals'
        """
    ).fetchone()
    proposal_items: list[dict[str, Any]] = []
    if proposal_table is not None:
        proposal_rows = connection.execute(
            """
            SELECT p.collection_id, p.reviewer_id, p.kind, p.state,
                   SUM(CASE WHEN p.materialized_item_id IS NOT NULL
                            THEN 1 ELSE 0 END) AS materialized,
                   COUNT(*) AS proposal_count
            FROM gr_geometry_proposals AS p
            JOIN gr_collections AS c ON c.collection_id = p.collection_id
            WHERE c.purpose = 'mask_output' AND c.review_policy != 'single'
            GROUP BY p.collection_id, p.reviewer_id, p.kind, p.state
            ORDER BY p.collection_id, p.reviewer_id, p.kind, p.state
            """
        ).fetchall()
        for row in proposal_rows:
            collection_id = str(row["collection_id"])
            reviewer_id = str(row["reviewer_id"])
            kind = str(row["kind"])
            state = str(row["state"])
            count = int(row["proposal_count"])
            materialized = int(row["materialized"] or 0)
            proposal_statistics["total"] += count
            proposal_statistics[kind] += count
            proposal_statistics[state] += count
            proposal_statistics["materialized"] += materialized
            collection_proposals = collections[collection_id]["proposals"]
            collection_proposals["total"] += count
            collection_proposals[kind] += count
            collection_proposals[state] += count
            collection_proposals["materialized"] += materialized
            reviewer = reviewers.get(reviewer_id)
            if reviewer is None:
                continue
            reviewer_proposals = reviewer["proposals"]
            reviewer_proposals["total"] += count
            reviewer_proposals[kind] += count
            reviewer_proposals[state] += count
            reviewer_proposals["materialized"] += materialized
        proposal_items = [
            {
                "proposal_id": str(row["proposal_id"]),
                "collection_id": str(row["collection_id"]),
                "reviewer_id": str(row["reviewer_id"]),
                "reviewer_name": str(row["reviewer_name"]),
                "kind": str(row["kind"]),
                "source_item_id": (
                    str(row["source_item_id"])
                    if row["source_item_id"] is not None
                    else None
                ),
                "state": str(row["state"]),
                "materialized_item_id": (
                    str(row["materialized_item_id"])
                    if row["materialized_item_id"] is not None
                    else None
                ),
                "materialized_item_version": (
                    int(row["materialized_item_version"])
                    if row["materialized_item_version"] is not None
                    else None
                ),
                "created_at": str(row["created_at"]),
                "resolved_at": (
                    str(row["resolved_at"])
                    if row["resolved_at"] is not None
                    else None
                ),
            }
            for row in connection.execute(
                """
                SELECT p.proposal_id, p.collection_id, p.reviewer_id,
                       r.display_name AS reviewer_name, p.kind,
                       p.source_item_id, p.state, p.materialized_item_id,
                       p.materialized_item_version, p.created_at, p.resolved_at
                FROM gr_geometry_proposals AS p
                JOIN gr_reviewers AS r ON r.reviewer_id = p.reviewer_id
                JOIN gr_collections AS c ON c.collection_id = p.collection_id
                WHERE c.purpose = 'mask_output' AND c.review_policy != 'single'
                ORDER BY p.created_at, p.proposal_id
                """
            ).fetchall()
        ]

    for collection in collections.values():
        item_count = collection["item_count"]
        collection["finalization_percent"] = (
            round(100.0 * collection["finalized_items"] / item_count, 1)
            if item_count
            else 0.0
        )
        collection["disagreements"] += collection["awaiting_adjudication"]
        collection["states"] = {
            key: collection["states"][key]
            for key in sorted(collection["states"])
        }

    reviewer_values = []
    for reviewer in reviewers.values():
        reviewer["roles"] = {
            key: reviewer["roles"][key] for key in sorted(reviewer["roles"])
        }
        reviewer["decisions"] = {
            key: reviewer["decisions"][key]
            for key in sorted(reviewer["decisions"])
        }
        reviewer_values.append(reviewer)
    reviewer_values.sort(
        key=lambda value: (value["display_name"].casefold(), value["reviewer_id"])
    )

    outcomes["resolutions"] = {
        key: outcomes["resolutions"][key]
        for key in sorted(outcomes["resolutions"])
    }
    outcomes["decisions"] = {
        key: outcomes["decisions"][key] for key in sorted(outcomes["decisions"])
    }
    managed_items = sum(value["item_count"] for value in collections.values())
    finalized_items = sum(
        value["finalized_items"] for value in collections.values()
    )
    return {
        "collection_count": len(collections),
        "reviewer_count": len(reviewer_values),
        "assigned_reviewer_count": sum(
            reviewer["assignments"] > 0 for reviewer in reviewer_values
        ),
        "item_count": managed_items,
        "finalized_items": finalized_items,
        "finalization_percent": (
            round(100.0 * finalized_items / managed_items, 1)
            if managed_items
            else 0.0
        ),
        "awaiting_adjudication": sum(
            value["awaiting_adjudication"] for value in collections.values()
        ),
        "disagreements": sum(
            value["disagreements"] for value in collections.values()
        ),
        "item_states": {
            key: item_states[key] for key in sorted(item_states)
        },
        "assignments": assignments,
        "outcomes": outcomes,
        "rounds": rounds,
        "proposals": proposal_statistics,
        "proposal_items": proposal_items,
        "collections": list(collections.values()),
        "reviewers": reviewer_values,
    }
