"""Reviewer-specific queues and aggregate workflow progress."""

from __future__ import annotations

from typing import Any
from ..models import ReviewAssignment, ReviewItem

from ..review_workflow import (
    ASSIGNED_REVIEW_POLICIES,
    GENEROUS_REVIEW_POLICY,
    INDEPENDENT_REVIEW_POLICIES,
    MANAGED_REVIEW_POLICY,
    QUEUE_REVIEW_POLICIES,
)
from .rounds import RoundStore
from .geometry import GeometryStore
from .pool import authored_captures


def _independent_state(assignment: ReviewAssignment) -> str:
    return {
        "include": "accepted",
        "remove": "removed",
        "uncertain": "doubt",
    }.get(str(assignment.decision), "pending")


class ReviewQueues(RoundStore, GeometryStore):
    """Reviewer-specific queues and aggregate workflow progress."""

    def reviewer_queue(
        self,
        collection_id: str,
        reviewer_id: str,
        *,
        include_context: bool = False,
    ) -> list[tuple[ReviewItem, dict[str, Any]]]:
        """Return reviewer assignments and, for the shared pool, optional map context."""
        collection = self.get_collection(collection_id)
        if collection.review_policy not in QUEUE_REVIEW_POLICIES:
            raise ValueError("This collection does not use managed review")
        if include_context and collection.review_policy != GENEROUS_REVIEW_POLICY:
            raise ValueError("La vista de tota la cua només està disponible en la revisió A estall.")
        reviewer = self.get_reviewer(reviewer_id)
        if not reviewer.active:
            raise ValueError("The selected reviewer is inactive")
        items = {item.item_id: item for item in self.list_items(collection_id)}
        assignments = self.list_assignments(collection_id)
        outcomes = {
            outcome.item_id: outcome
            for outcome in self.list_outcomes(collection_id)
        }
        by_item: dict[str, list[ReviewAssignment]] = {}
        own_by_item: dict[str, ReviewAssignment] = {}
        for assignment in assignments:
            by_item.setdefault(assignment.item_id, []).append(assignment)
            if assignment.reviewer_id == reviewer_id:
                own_by_item[assignment.item_id] = assignment

        queue = []
        with self._connection() as connection:
            own_contributions = authored_captures(connection, collection_id, reviewer_id)
        for item in items.values():
            own = own_by_item.get(item.item_id)
            if own is None:
                if item.item_id in own_contributions:
                    if (include_context or collection.review_policy != GENEROUS_REVIEW_POLICY
                            or item.review_state == "pending"):
                        state = ("doubt" if item.properties.get("review_follow_up")
                                 else "pending" if item.review_state == "pending"
                                 else "removed" if item.decision == "remove" else "accepted")
                        queue.append((item, {"can_revise": True, "assignment_version": 1, "state": state}))
                elif include_context:
                    queue.append((item, {}))
                continue
            item_assignments = by_item[item.item_id]
            if collection.review_policy in INDEPENDENT_REVIEW_POLICIES:
                queue.append(
                    (
                        item,
                        {
                            "policy": collection.review_policy,
                            "state": _independent_state(own),
                            "reviewer_id": reviewer.reviewer_id,
                            "reviewer_name": reviewer.display_name,
                            "assignment_id": own.assignment_id,
                            "assignment_version": own.assignment_version,
                            "round_no": own.round_no,
                            "assignment_role": "reviewer",
                            "assignment_state": own.state,
                            "own_decision": own.decision,
                            "own_removal_reason": own.removal_reason,
                            "can_revise": own.state == "submitted"
                            and own.round_no == max(entry.round_no for entry in item_assignments),
                            "primary_review_count": None,
                            "reviewer_count": None,
                            "final_decision": None,
                            "resolution": None,
                            "finalized_at": None,
                        },
                    )
                )
                continue
            primaries = [
                assignment
                for assignment in item_assignments
                if assignment.role == "primary"
            ]
            outcome = outcomes.get(item.item_id)
            if outcome is not None:
                workflow_state = f"finalized_{outcome.resolution}"
            elif own.role == "adjudicator":
                workflow_state = (
                    "needs_adjudication"
                    if own.state == "assigned"
                    else "standby"
                )
            elif own.state == "assigned":
                workflow_state = "pending"
            elif sum(value.state == "submitted" for value in primaries) < 2:
                workflow_state = "waiting_for_peer"
            else:
                workflow_state = "waiting_for_adjudication"
            details: dict[str, Any] = {
                "policy": MANAGED_REVIEW_POLICY,
                "state": workflow_state,
                "reviewer_id": reviewer.reviewer_id,
                "reviewer_name": reviewer.display_name,
                "assignment_id": own.assignment_id,
                "assignment_version": own.assignment_version,
                "assignment_role": own.role,
                "assignment_state": own.state,
                "own_decision": own.decision,
                "own_removal_reason": own.removal_reason,
                "can_revise": own.state == "submitted",
                "primary_review_count": sum(
                    value.state == "submitted" for value in primaries
                ),
                "final_decision": (
                    outcome.final_decision if outcome is not None else None
                ),
                "resolution": outcome.resolution if outcome is not None else None,
                "finalized_at": (
                    outcome.finalized_at if outcome is not None else None
                ),
            }
            if own.role == "adjudicator" and own.state in {"assigned", "submitted"}:
                details["primary_reviews"] = [
                    {
                        "reviewer_id": value.reviewer_id,
                        "reviewer_name": value.reviewer_name,
                        "decision": value.decision,
                        "removal_reason": value.removal_reason,
                        "follow_up_category": value.follow_up_category,
                        "note": value.note,
                    }
                    for value in primaries
                    if value.state == "submitted"
                ]
            queue.append((item, details))
        return queue

    def workflow_summary(self, collection_id: str) -> dict[str, Any]:
        """Return aggregate progress for one managed or legacy collection."""
        collection = self.get_collection(collection_id)
        reviewers = self.list_reviewers()
        if collection.review_policy not in QUEUE_REVIEW_POLICIES:
            return {
                "policy": collection.review_policy,
                "reviewers": [
                    {
                        "reviewer_id": reviewer.reviewer_id,
                        "display_name": reviewer.display_name,
                    }
                    for reviewer in reviewers
                ],
                "configured": False,
            }
        outcomes = self.list_outcomes(collection_id)
        assignments = self.list_assignments(collection_id)
        assigned_review = collection.review_policy in ASSIGNED_REVIEW_POLICIES
        member_ids = {assignment.reviewer_id for assignment in assignments}
        pool: dict[str, int] = {}
        if collection.review_policy == GENEROUS_REVIEW_POLICY:
            size, member_ids, remaining = self.review_pool(collection_id)
            pool = {"batch_size": size, "unclaimed": remaining, **self.pool_capture_counts(collection_id)}
        counts_by_reviewer: dict[str, dict[str, int]] = {}
        if assigned_review:
            for assignment in assignments:
                state = _independent_state(assignment)
                states = counts_by_reviewer.setdefault(assignment.reviewer_id, {})
                states[state] = states.get(state, 0) + 1
        else:
            for reviewer in reviewers:
                states = counts_by_reviewer.setdefault(reviewer.reviewer_id, {})
                for _item, details in self.reviewer_queue(collection_id, reviewer.reviewer_id):
                    if "policy" not in details:
                        continue
                    state = str(details["state"])
                    states[state] = states.get(state, 0) + 1
        if collection.review_policy in INDEPENDENT_REVIEW_POLICIES:
            enrolled_reviewers = [
                reviewer
                for reviewer in reviewers
                if reviewer.reviewer_id in member_ids
            ]
            proposals = self.list_geometry_proposals(collection_id)
            rounds = [
                {
                    "round_no": round_no,
                    "item_count": len({
                        assignment.item_id
                        for assignment in assignments
                        if assignment.round_no == round_no
                    }),
                    "assignment_count": sum(
                        assignment.round_no == round_no
                        for assignment in assignments
                    ),
                    "submitted": sum(
                        assignment.round_no == round_no
                        and assignment.state == "submitted"
                        for assignment in assignments
                    ),
                    "open": sum(
                        assignment.round_no == round_no
                        and assignment.state == "assigned"
                        for assignment in assignments
                    ),
                }
                for round_no in sorted({
                    assignment.round_no for assignment in assignments
                })
            ]
            initial_round = next(
                (round_state for round_state in rounds if round_state["round_no"] == 1),
                None,
            )
            latest_round_by_item: dict[str, int] = {}
            for assignment in assignments:
                latest_round_by_item[assignment.item_id] = max(
                    latest_round_by_item.get(assignment.item_id, 0), assignment.round_no,
                )
            outcome_rounds = {
                (outcome.item_id, outcome.round_no) for outcome in outcomes
            }
            disagreement_count = 0
            for item_id, round_no in ({} if assigned_review else latest_round_by_item).items():
                roster = [
                    assignment
                    for assignment in assignments
                    if assignment.item_id == item_id
                    and assignment.round_no == round_no
                    and assignment.state != "cancelled"
                ]
                if (
                    bool(roster)
                    and all(assignment.state == "submitted" for assignment in roster)
                    and (item_id, round_no) not in outcome_rounds
                ):
                    disagreement_count += 1
            return {
                "policy": collection.review_policy,
                "configured": True,
                **pool,
                "reviewers": [
                    {
                        "reviewer_id": reviewer.reviewer_id,
                        "display_name": reviewer.display_name,
                        "states": counts_by_reviewer.get(reviewer.reviewer_id, {}),
                        "proposals": {
                            state: sum(
                                proposal.reviewer_id == reviewer.reviewer_id
                                and proposal.state == state
                                for proposal in proposals
                            )
                            for state in (
                                "submitted", "accepted", "rejected", "superseded"
                            )
                        },
                    }
                    for reviewer in enrolled_reviewers
                ],
                "rounds": rounds,
                "initial_round_complete": bool(initial_round)
                and not pool.get("unclaimed")
                and int(initial_round["open"]) == 0,
                "item_count": pool.get("unclaimed", 0) + len({
                    assignment.item_id for assignment in assignments
                }),
                "assignment_count": len(assignments),
                "submitted": sum(
                    assignment.state == "submitted" for assignment in assignments
                ),
                "open": sum(
                    assignment.state == "assigned" for assignment in assignments
                ),
                "finalized": len(outcomes),
                "finalized_by_reviewer": (
                    len(outcomes) if assigned_review else 0
                ),
                "finalized_by_agreement": sum(
                    not assigned_review and outcome.resolution == "agreement" for outcome in outcomes
                ),
                "finalized_by_majority": sum(
                    outcome.resolution == "adjudication" for outcome in outcomes
                ),
                "proposals": {
                    "total": len(proposals),
                    **{
                        state: sum(proposal.state == state for proposal in proposals)
                        for state in (
                            "submitted", "accepted", "rejected", "superseded"
                        )
                    },
                },
                "disagreements": disagreement_count,
            }
        return {
            "policy": collection.review_policy,
            "configured": True,
            "reviewers": [
                {
                    "reviewer_id": reviewer.reviewer_id,
                    "display_name": reviewer.display_name,
                    "states": counts_by_reviewer.get(reviewer.reviewer_id, {}),
                }
                for reviewer in reviewers
                if any(
                    assignment.reviewer_id == reviewer.reviewer_id
                    for assignment in assignments
                )
            ],
            "item_count": len({assignment.item_id for assignment in assignments}),
            "primary_submitted": sum(
                assignment.role == "primary" and assignment.state == "submitted"
                for assignment in assignments
            ),
            "finalized_by_agreement": sum(
                outcome.resolution == "agreement" for outcome in outcomes
            ),
            "finalized_by_adjudication": sum(
                outcome.resolution == "adjudication" for outcome in outcomes
            ),
            "awaiting_adjudication": sum(
                assignment.role == "adjudicator"
                and assignment.state == "assigned"
                for assignment in assignments
            ),
        }
