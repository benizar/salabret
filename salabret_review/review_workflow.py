"""Review strategies independent of HTTP and storage."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass


MANAGED_REVIEW_POLICY = "double_independent_adjudication"
ALL_REVIEW_POLICY = "all_reviewers_independent"
DISTRIBUTED_REVIEW_POLICY = "distributed_independent"
GENEROUS_REVIEW_POLICY = "generous"
ASSIGNED_REVIEW_POLICIES = frozenset({DISTRIBUTED_REVIEW_POLICY, GENEROUS_REVIEW_POLICY})
INDEPENDENT_REVIEW_POLICIES = ASSIGNED_REVIEW_POLICIES | {ALL_REVIEW_POLICY}
QUEUE_REVIEW_POLICIES = INDEPENDENT_REVIEW_POLICIES | {MANAGED_REVIEW_POLICY}

Assignment = tuple[str, str, int, str]


@dataclass(frozen=True)
class CaptureRights:
    """Actions available on one capture for the current participant."""

    decide: bool
    doubt: bool
    publish_contour: bool
    propose_contour: bool


@dataclass(frozen=True)
class ReviewStrategy:
    """Separate what a round decides from campaign roles and the editing tools."""

    policy: str

    def __post_init__(self) -> None:
        if self.policy != "single" and self.policy not in QUEUE_REVIEW_POLICIES:
            raise ValueError(f"Unknown review strategy: {self.policy}")

    @property
    def managed(self) -> bool:
        """Return whether review requires a participant and a scoped queue."""
        return self.policy != "single"

    @property
    def shared_pool(self) -> bool:
        """Return whether the round reserves work on demand."""
        return self.policy == GENEROUS_REVIEW_POLICY

    @property
    def individual_decision(self) -> bool:
        """Return whether one assignment can publish a final contour."""
        return not self.managed or self.policy in ASSIGNED_REVIEW_POLICIES

    def rights(
        self, *, state: str | None = None, role: str | None = None,
        revisable: bool = False, authored: bool = False,
    ) -> CaptureRights:
        """Derive the same commands for assigned work, corrections and direct contributions."""
        decide = not self.managed or authored or state == "assigned" or revisable
        publish = authored or self.individual_decision
        return CaptureRights(
            decide=decide, doubt=decide and role != "adjudicator",
            publish_contour=decide and publish, propose_contour=decide and not publish,
        )


def validate_review_roster(policy: str, reviewer_ids: Sequence[str]) -> None:
    """Check that the chosen strategy can run with these participants."""
    if not ReviewStrategy(policy).managed:
        raise ValueError(f"Unknown review strategy: {policy}")
    if not reviewer_ids or any(not reviewer_id for reviewer_id in reviewer_ids):
        raise ValueError("Select at least one reviewer")
    if len(set(reviewer_ids)) != len(reviewer_ids):
        raise ValueError("Select each reviewer only once")
    if policy == MANAGED_REVIEW_POLICY and len(reviewer_ids) != 3:
        raise ValueError("Crossed review requires exactly three reviewers")


def plan_assignments(
    policy: str, reviewer_ids: Sequence[str], item_count: int,
) -> Iterator[tuple[Assignment, ...]]:
    """Yield the assignment slots for each item in spatial navigation order."""
    if policy == MANAGED_REVIEW_POLICY:
        rotations = ((0, 1, 2), (0, 2, 1), (1, 2, 0))
        for index in range(item_count):
            first, second, adjudicator = rotations[index % len(rotations)]
            yield (
                (reviewer_ids[first], "primary", 1, "assigned"),
                (reviewer_ids[second], "primary", 2, "assigned"),
                (reviewer_ids[adjudicator], "adjudicator", 1, "blocked"),
            )
    elif policy == ALL_REVIEW_POLICY:
        roster = tuple(
            (reviewer_id, "primary", slot, "assigned")
            for slot, reviewer_id in enumerate(reviewer_ids, start=1)
        )
        for _ in range(item_count):
            yield roster
    elif policy == DISTRIBUTED_REVIEW_POLICY:
        if len(reviewer_ids) > item_count:
            raise ValueError("Distributed review needs at least one capture per reviewer")
        base_size, remainder = divmod(item_count, len(reviewer_ids))
        for index, reviewer_id in enumerate(reviewer_ids):
            for _ in range(base_size + (index < remainder)):
                yield ((reviewer_id, "primary", 1, "assigned"),)
