"""Tests for read-only portable workspace statistics."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from shapely.geometry import box

from salabret_review import (
    GeoPackageReviewRepository,
    ImportItem,
    ReviewService,
)
from salabret_web.analysis import workspace_statistics


def _schema(path: Path) -> list[tuple[object, ...]]:
    """Return the persistent SQLite schema for mutation checks."""
    with sqlite3.connect(path) as connection:
        return connection.execute(
            "SELECT type, name, tbl_name, sql FROM sqlite_master "
            "ORDER BY type, name"
        ).fetchall()


def _workspace(path: Path) -> tuple[GeoPackageReviewRepository, ReviewService]:
    """Create a real mask review workspace with varied current states."""
    repository = GeoPackageReviewRepository(path)
    service = ReviewService(repository)
    service.create_collection(
        "Synthetic masks",
        collection_id="masks",
        working_crs="EPSG:25831",
        purpose="mask_output",
    )
    service.import_items(
        "masks",
        [
            ImportItem(
                "green-accepted",
                box(0, 0, 2, 2),
                {
                    "automatic_consensus_grade": "green",
                    "model_scores": {"solarseg": 0.9, "owlv2": 0.8},
                },
            ),
            ImportItem(
                "orange-removed",
                box(4, 0, 7, 3),
                {
                    "automatic_consensus_grade": "orange",
                    "model_scores": {"solarseg": 0.4, "owlv2": 0.1},
                },
            ),
            ImportItem(
                "red-follow-up",
                box(10, 0, 14, 4),
                {
                    "automatic_consensus_grade": "red",
                    "model_scores": {"solarseg": 0.2, "owlv2": 0.05},
                },
            ),
            ImportItem(
                "ungraded-edited",
                box(20, 0, 22, 2),
                {"model_scores": {"solarseg": 0.7, "owlv2": 0.4}},
            ),
        ],
        source_crs="EPSG:25831",
    )
    service.accept("masks", "green-accepted", expected_version=1)
    service.remove(
        "masks",
        "orange-removed",
        reason="shadow; duplicate",
        expected_version=1,
    )
    service.flag_for_follow_up(
        "masks",
        "red-follow-up",
        category="fieldwork",
        note="Inspect roof access",
        expected_version=1,
    )
    service.edit_geometry(
        "masks",
        "ungraded-edited",
        box(20, 0, 23, 2),
        geometry_crs="EPSG:25831",
        expected_version=1,
    )
    service.create_manual(
        "masks",
        box(30, 0, 32, 2),
        geometry_crs="EPSG:25831",
        properties={"automatic_consensus_grade": "orange"},
        item_id="manual-mask",
    )
    return repository, service


def test_model_review_separates_alternatives_and_compares_accepted_edits(tmp_path: Path) -> None:
    """Keep one origin per mask and pair accepted edits with the first version."""
    path = tmp_path / "review.gpkg"
    service = ReviewService(GeoPackageReviewRepository(path))
    service.create_collection("Masks", collection_id="masks", working_crs="EPSG:25831")
    geometry = box(350000, 4550000, 350002, 4550002)
    service.import_items("masks", [
        ImportItem("edited", geometry, {
            "representative_prompt_model": "solarseg",
            "proposal_models": ["deeppvmapper", "solarseg"],
        }),
        ImportItem("alternative", geometry, {"proposal_models": ["deeppvmapper"]}),
        ImportItem("omitted", geometry, {"proposal_models": ["deeppvmapper"]}),
        ImportItem("mixed-discard", geometry, {"proposal_models": ["deeppvmapper"]}),
        ImportItem("ambiguous", geometry, {"proposal_models": ["deeppvmapper", "solarseg"]}),
    ], source_crs="EPSG:25831")
    service.edit_geometry("masks", "edited", box(350000, 4550000, 350003, 4550002),
                          geometry_crs="EPSG:25831", expected_version=1)
    service.edit_geometry("masks", "edited", box(350001, 4550000, 350003, 4550002),
                          geometry_crs="EPSG:25831", expected_version=2)
    service.accept("masks", "edited", expected_version=3)
    service.remove("masks", "alternative", reason="valid_alternative", expected_version=1)
    service.remove("masks", "omitted", reason="model_omitted", expected_version=1)
    service.remove("masks", "mixed-discard", reason="duplicate; false_positive", expected_version=1)
    service.create_manual("masks", geometry, geometry_crs="EPSG:25831", item_id="manual")
    service.accept("masks", "manual", expected_version=1)

    series = workspace_statistics(path)["model_review"]["series"]
    assert sum(sum(row["outcomes"].values()) for row in series) == 6
    by_origin = {(row["origin"], row["model"]): row for row in series}
    solarseg = by_origin["model", "solarseg"]
    assert solarseg["outcomes"] == {"accepted_edited": 1}
    assert solarseg["edit_iou"]["count"] == 1
    assert solarseg["edit_iou"]["median"] == pytest.approx(1 / 3, abs=1e-6)
    assert solarseg["edit_dice"]["median"] == 0.5
    assert by_origin["model", "deeppvmapper"]["outcomes"] == {
        "alternative": 1, "omitted": 1, "removed": 1,
    }
    assert by_origin["manual", None]["outcomes"] == {"accepted": 1}
    assert by_origin["unattributed", None]["outcomes"] == {"pending": 1}
    assert by_origin["unattributed", None]["edit_iou"] is None


def test_statistics_reports_recorded_duplicate_policy(tmp_path: Path) -> None:
    """Make the consolidation scope and thresholds visible without guessing legacy scope."""
    path = tmp_path / "review.gpkg"
    _workspace(path)
    assert workspace_statistics(path)["duplicate_policy"] is None
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE run_metadata (section TEXT PRIMARY KEY, value_json TEXT)")
        connection.execute("INSERT INTO run_metadata VALUES (?, ?)", (
            "consolidation", json.dumps({
                "duplicates": {"scope": "proposal_model", "iou_threshold": 0.6}
            }),
        ))
    assert workspace_statistics(path)["duplicate_policy"] == {
        "scope": "proposal_model",
        "iou_threshold": 0.6,
        "iom_threshold": 0.8,
        "max_area_ratio": 4.0,
        "min_intersection_area_m2": 0.0,
        "min_mask_area_m2": 0.0,
        "max_mask_area_m2": None,
    }


def test_workspace_statistics_reports_review_and_run_metrics(
    tmp_path: Path,
) -> None:
    """Current review state, history, audit, and run metadata are summarized."""
    path = tmp_path / "review.gpkg"
    repository, _ = _workspace(path)
    events = repository.list_audit_events("masks")
    segmenter = {
        "status": "ok",
        "device": "cuda",
        "time_s": 1.25,
        "consensus_count": 5,
        "mask_count": 5,
        "model_name": "sam2_b.pt",
        "errors": [],
    }
    with sqlite3.connect(path) as connection:
        connection.execute(
            "CREATE TABLE run_metadata "
            "(section TEXT PRIMARY KEY, value_json TEXT NOT NULL)"
        )
        connection.executemany(
            "INSERT INTO run_metadata (section, value_json) VALUES (?, ?)",
            [
                (
                    "project",
                    json.dumps({"slug": "synthetic", "name": "Synthetic roofs"}),
                ),
                (
                    "run",
                    json.dumps(
                        {
                            "run_id": "manual-review",
                            "run_kind": "project",
                            "created_at": "2026-08-25T12:00:00+00:00",
                            "started_at": "2026-08-25T12:00:00+00:00",
                            "completed_at": "2026-08-25T12:03:20+00:00",
                            "duration_s": 200.0,
                            "prepare_only": False,
                            "operators": ["reviewer", "assistant"],
                            "device_requested": "cuda",
                        }
                    ),
                ),
                (
                    "source",
                    json.dumps(
                        {
                            "selection_count": 5,
                            "selected_seed_count": 5,
                            "analysis_unit_count": 4,
                        }
                    ),
                ),
                (
                    "parcels",
                    json.dumps(
                        {
                            "source": "wfs",
                            "request_interval_s": 2.0,
                            "cache": {
                                "network_requests": 3,
                                "exact_cache_hits": 2,
                                "spatial_reuse_hits": 1,
                                "validated_responses": 3,
                            },
                        }
                    ),
                ),
                (
                    "models",
                    json.dumps(
                        {
                            "solarseg": {
                                "status": "ok",
                                "device": "cuda",
                                "time_s": 2.5,
                                "raw_count": 7,
                                "detection_count": 5,
                                "errors": ["not exposed"],
                                "parameters": {"threshold": 0.5},
                            }
                        }
                    ),
                ),
                ("segmenter", json.dumps(segmenter)),
                ("outputs", json.dumps({"counts": {"review_masks": 5}})),
                ("hardware", json.dumps({"cuda_device": "Test GPU"})),
                ("malformed_optional_section", "{not-json"),
            ],
        )

    schema_before = _schema(path)
    mtime_before = path.stat().st_mtime_ns
    statistics = workspace_statistics(path)

    assert statistics["summary"] == {
        "total": 5,
        "pending": 2,
        "accepted": 2,
        "removed": 1,
        "follow_up": 1,
        "edited": 1,
        "manual": 1,
        "reviewed_percent": 60.0,
        "active_area_m2": 30.0,
        "accepted_area_m2": 10.0,
        "accepted_area_known_count": 2,
        "reviewed_area_m2": 19.0,
        "area_known_count": 5,
        "area_missing_count": 0,
    }
    assert statistics["automatic_grades"] == {
        "counts": {"green": 1, "orange": 2, "red": 1, "none": 1},
        "decision_matrix": {
            "green": {"accepted": 1, "removed": 0, "pending": 0},
            "orange": {"accepted": 0, "removed": 1, "pending": 1},
            "red": {"accepted": 0, "removed": 0, "pending": 1},
            "none": {"accepted": 1, "removed": 0, "pending": 0},
        },
    }
    assert statistics["provenance"] == {
        "counts": {"original": 3, "edited": 1, "manual": 1},
        "decision_matrix": {
            "original": {"accepted": 1, "removed": 1, "pending": 1},
            "edited": {"accepted": 1, "removed": 0, "pending": 0},
            "manual": {"accepted": 0, "removed": 0, "pending": 1},
        },
        "area_m2": {"original": 29.0, "edited": 6.0, "manual": 4.0},
    }
    distributions = {
        entry["model"]: entry
        for entry in statistics["confidence_distributions"]["series"]
    }
    solarseg_distribution = distributions["solarseg"]
    assert solarseg_distribution["metric"] == "score"
    assert solarseg_distribution["coverage"] == {
        "with_score": 4,
        "without_score": 1,
    }
    assert solarseg_distribution["overall"] == {
        "count": 4,
        "min": 0.2,
        "p25": 0.35,
        "median": 0.55,
        "p75": 0.75,
        "max": 0.9,
        "mean": 0.55,
    }
    assert solarseg_distribution["by_human_decision"]["accepted"]["median"] == 0.8
    assert solarseg_distribution["by_human_decision"]["removed"]["median"] == 0.4
    assert solarseg_distribution["by_provenance"]["manual"] is None
    assert statistics["removal_reasons"] == {"duplicate": 1, "shadow": 1}
    assert statistics["audit"] == {
        "event_count": 10,
        "first_event_at": events[0].created_at,
        "last_event_at": events[-1].created_at,
        "action_counts": {
            "accepted": 1,
            "collection_created": 1,
            "flagged_for_follow_up": 1,
            "geometry_edited": 1,
            "imported": 4,
            "manual_created": 1,
            "removed": 1,
        },
    }
    assert statistics["run"] == {
        "project_slug": "synthetic",
        "project_name": "Synthetic roofs",
        "run_id": "manual-review",
        "run_kind": "project",
        "created_at": "2026-08-25T12:00:00+00:00",
        "started_at": "2026-08-25T12:00:00+00:00",
        "completed_at": "2026-08-25T12:03:20+00:00",
        "duration_s": 200.0,
        "prepare_only": False,
        "operators": ["reviewer", "assistant"],
        "device_requested": "cuda",
        "git_revision": None,
        "models_requested": [],
    }
    assert statistics["experiment"] == {
        "source_sha256": None,
        "source_selection_sha256": None,
        "source_layer": None,
        "source_crs": None,
        "selection_strategy": None,
        "selection_count": 5,
        "selected_seed_count": 5,
        "analysis_unit_count": 4,
        "random_seed": None,
        "imagery_source": None,
        "imagery_provider": None,
        "imagery_product": None,
        "imagery_year": None,
        "imagery_configuration_sha256": None,
    }
    assert statistics["outputs"] == {"counts": {"review_masks": 5}}
    assert statistics["hardware"] == {"cuda_device": "Test GPU"}
    assert statistics["performance"] == {
        "models": {
            "solarseg": {
                "status": "ok",
                "device": "cuda",
                "time_s": 2.5,
                "raw_count": 7,
                "detection_count": 5,
                "parameters": {"threshold": 0.5},
            }
        },
        "segmenter": segmenter,
    }
    assert statistics["duration_projection"] == {
        "available": True,
        "unavailable_reason": None,
        "method": "linear_wall_time_per_selected_seed",
        "formula": "T(n) = n * D / N",
        "basis": {
            "duration_s": 200.0,
            "selected_seed_count": 5,
            "analysis_unit_count": 4,
            "prepare_only": False,
            "parcel_source": "wfs",
            "parcel_request_interval_s": 2.0,
            "parcel_cache": {
                "network_requests": 3,
                "exact_cache_hits": 2,
                "spatial_reuse_hits": 1,
                "validated_responses": 3,
            },
        },
        "seconds_per_seed": 40.0,
        "presets": [
            {"seed_count": 100, "estimated_duration_s": 4_000},
            {"seed_count": 1_000, "estimated_duration_s": 40_000},
            {"seed_count": 10_000, "estimated_duration_s": 400_000},
            {"seed_count": 25_000, "estimated_duration_s": 1_000_000},
        ],
    }
    assert statistics["model_consensus"] is None
    assert statistics["review_workflow"] is None
    json.dumps(statistics, allow_nan=False)
    assert _schema(path) == schema_before
    assert path.stat().st_mtime_ns == mtime_before


def test_workspace_statistics_tolerates_malformed_run_operators(
    tmp_path: Path,
) -> None:
    """Invalid optional operator metadata cannot make analysis unavailable."""
    path = tmp_path / "review.gpkg"
    _workspace(path)
    with sqlite3.connect(path) as connection:
        connection.execute(
            "CREATE TABLE run_metadata "
            "(section TEXT PRIMARY KEY, value_json TEXT NOT NULL)"
        )
        connection.execute(
            "INSERT INTO run_metadata (section, value_json) VALUES (?, ?)",
            ("run", json.dumps({"operators": "reviewer"})),
        )

    statistics = workspace_statistics(path)

    assert statistics["run"]["operators"] == []


@pytest.mark.parametrize(
    ("run", "source", "reason"),
    [
        (
            {"completed_at": "2026-08-25T12:00:00+00:00", "duration_s": 0},
            {"selected_seed_count": 5},
            "duration_unavailable",
        ),
        (
            {"completed_at": "2026-08-25T12:00:00+00:00", "duration_s": 10},
            {"selected_seed_count": 0},
            "seed_count_unavailable",
        ),
        (
            {"duration_s": 10},
            {"selected_seed_count": 5},
            "run_not_completed",
        ),
    ],
)
def test_workspace_statistics_explains_unavailable_duration_projection(
    tmp_path: Path,
    run: dict[str, object],
    source: dict[str, object],
    reason: str,
) -> None:
    """Incomplete projection bases remain explicit instead of guessing."""
    path = tmp_path / f"{reason}.gpkg"
    _workspace(path)
    with sqlite3.connect(path) as connection:
        connection.execute(
            "CREATE TABLE run_metadata "
            "(section TEXT PRIMARY KEY, value_json TEXT NOT NULL)"
        )
        connection.executemany(
            "INSERT INTO run_metadata (section, value_json) VALUES (?, ?)",
            [("run", json.dumps(run)), ("source", json.dumps(source))],
        )

    projection = workspace_statistics(path)["duration_projection"]

    assert projection["available"] is False
    assert projection["unavailable_reason"] == reason
    assert projection["seconds_per_seed"] is None
    assert projection["presets"] == []


def test_workspace_statistics_reports_managed_review_progress(
    tmp_path: Path,
) -> None:
    """Managed progress is derived from every registered reviewer and role."""
    path = tmp_path / "managed-review.gpkg"
    repository = GeoPackageReviewRepository(path)
    service = ReviewService(repository)
    reviewers = [
        service.create_reviewer(name)
        for name in ("Ada", "Bernat", "Carla", "Dídac")
    ]
    service.create_collection(
        "Managed masks",
        collection_id="masks",
        working_crs="EPSG:25831",
        purpose="mask_output",
    )
    service.import_items(
        "masks",
        [
            ImportItem("agreement", box(0, 0, 2, 2)),
            ImportItem("disagreement", box(3, 0, 5, 2)),
            ImportItem("pending", box(6, 0, 8, 2)),
        ],
        source_crs="EPSG:25831",
    )
    service.configure_review_workflow(
        "masks",
        [reviewer.reviewer_id for reviewer in reviewers[:3]],
    )
    assignments = repository.list_assignments("masks")
    agreement = [
        assignment
        for assignment in assignments
        if assignment.item_id == "agreement" and assignment.role == "primary"
    ]
    for assignment in agreement:
        service.submit_reviews(
            "masks",
            assignment.reviewer_id,
            [{"item_id": "agreement", "assignment_version": 1}],
            decision="include",
        )
    disagreement = [
        assignment
        for assignment in assignments
        if assignment.item_id == "disagreement" and assignment.role == "primary"
    ]
    service.submit_reviews(
        "masks",
        disagreement[0].reviewer_id,
        [{"item_id": "disagreement", "assignment_version": 1}],
        decision="include",
    )
    service.submit_reviews(
        "masks",
        disagreement[1].reviewer_id,
        [{"item_id": "disagreement", "assignment_version": 1}],
        decision="remove",
        reason="false_positive",
    )
    pending = next(
        assignment
        for assignment in assignments
        if assignment.item_id == "pending" and assignment.role == "primary"
    )
    service.submit_reviews(
        "masks",
        pending.reviewer_id,
        [{"item_id": "pending", "assignment_version": 1}],
        decision="include",
    )
    schema_before = _schema(path)
    mtime_before = path.stat().st_mtime_ns

    statistics = workspace_statistics(path)

    workflow = statistics["review_workflow"]
    assert workflow is not None
    assert workflow["collection_count"] == 1
    assert workflow["reviewer_count"] == 4
    assert workflow["assigned_reviewer_count"] == 3
    assert workflow["item_count"] == 3
    assert workflow["finalized_items"] == 1
    assert workflow["finalization_percent"] == 33.3
    assert workflow["awaiting_adjudication"] == 1
    assert workflow["disagreements"] == 1
    assert workflow["item_states"] == {
        "awaiting_adjudication": 1,
        "finalized_agreement": 1,
        "waiting_for_peer": 1,
    }
    assert workflow["assignments"] == {
        "total": 9,
        "submitted": 5,
        "open": 2,
        "blocked": 2,
        "cancelled": 0,
        "completion_percent": 71.4,
        "decisions": {"include": 4, "remove": 1},
        "roles": {
            "adjudicator": {
                "total": 3,
                "states": {"assigned": 1, "blocked": 2},
            },
            "primary": {
                "total": 6,
                "states": {"assigned": 1, "submitted": 5},
            },
        },
        "states": {"assigned": 2, "blocked": 2, "submitted": 5},
    }
    assert workflow["outcomes"] == {
        "total": 1,
        "resolutions": {"agreement": 1},
        "decisions": {"include": 1},
    }
    assert workflow["collections"] == [
        {
            "collection_id": "masks",
            "name": "Managed masks",
            "policy": "double_independent_adjudication",
            "item_count": 3,
            "finalized_items": 1,
            "finalization_percent": 33.3,
            "assignments": 9,
            "submitted": 5,
            "open": 2,
            "awaiting_adjudication": 1,
            "disagreements": 1,
            "states": {
                "awaiting_adjudication": 1,
                "finalized_agreement": 1,
                "waiting_for_peer": 1,
            },
            "rounds": [{
                "collection_id": "masks",
                "round_no": 1,
                "kind": "initial",
                "item_count": 3,
                "assignments": 9,
                "submitted": 5,
                "open": 2,
                "outcomes": 1,
            }],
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
    ]
    idle = next(
        reviewer
        for reviewer in workflow["reviewers"]
        if reviewer["display_name"] == "Dídac"
    )
    assert idle["assignments"] == 0
    assert idle["roles"] == {}
    assert idle["decisions"] == {}
    assert idle["proposals"]["total"] == 0
    assert workflow["rounds"][0]["kind"] == "initial"
    assert workflow["proposals"]["total"] == 0
    assert _schema(path) == schema_before
    assert path.stat().st_mtime_ns == mtime_before


def test_workspace_statistics_supports_legacy_review_schema(
    tmp_path: Path,
) -> None:
    """A package without managed-review tables retains canonical statistics."""
    path = tmp_path / "legacy-review.gpkg"
    _workspace(path)
    with sqlite3.connect(path) as connection:
        connection.execute("DROP TABLE gr_review_outcomes")
        connection.execute("DROP TABLE gr_review_assignments")
        connection.execute("DROP TABLE gr_reviewers")
        connection.execute("ALTER TABLE gr_collections DROP COLUMN review_policy")

    statistics = workspace_statistics(path)

    assert statistics["summary"]["total"] == 5
    assert statistics["summary"]["reviewed_percent"] == 60.0
    assert statistics["review_workflow"] is None


def test_workspace_statistics_reports_contributions_and_revalidation(
    tmp_path: Path,
) -> None:
    """Accepted reviewer geometry is attributed and keeps round two unfinished."""
    path = tmp_path / "all-reviewers.gpkg"
    repository = GeoPackageReviewRepository(path)
    service = ReviewService(repository)
    service.create_collection(
        "All-reviewer masks",
        collection_id="masks",
        working_crs="EPSG:25831",
        purpose="mask_output",
    )
    service.import_items(
        "masks",
        [ImportItem("candidate", box(0, 0, 2, 2))],
        source_crs="EPSG:25831",
    )
    reviewers = [
        service.create_reviewer(name)
        for name in ("Ada", "Bernat", "Carla")
    ]
    proposal = service.propose_geometry_edits(
        "masks",
        reviewers[0].reviewer_id,
        [("candidate", 1, box(0, 0, 3, 3))],
        geometry_crs="EPSG:25831",
    )[0]
    for reviewer in reviewers:
        service.submit_reviews(
            "masks",
            reviewer.reviewer_id,
            [{"item_id": "candidate", "assignment_version": 1}],
            decision="include",
        )
    service.resolve_geometry_proposal(
        "masks",
        proposal.proposal_id,
        reviewers[1].reviewer_id,
        accept=True,
    )
    schema_before = _schema(path)
    mtime_before = path.stat().st_mtime_ns

    workflow = workspace_statistics(path)["review_workflow"]

    assert workflow is not None
    assert workflow["finalized_items"] == 0
    assert workflow["finalization_percent"] == 0.0
    assert workflow["item_states"] == {"awaiting_review": 1}
    assert workflow["assignments"]["decisions"] == {"include": 3}
    assert workflow["proposals"] == {
        "total": 1,
        "edit": 1,
        "new": 0,
        "submitted": 0,
        "accepted": 1,
        "rejected": 0,
        "superseded": 0,
        "materialized": 1,
    }
    assert [(value["round_no"], value["kind"], value["open"])
            for value in workflow["rounds"]] == [
        (1, "initial", 0),
        (2, "revalidation", 3),
    ]
    ada = next(
        reviewer
        for reviewer in workflow["reviewers"]
        if reviewer["display_name"] == "Ada"
    )
    assert ada["decisions"] == {"include": 1}
    assert ada["proposals"]["edit"] == 1
    assert ada["proposals"]["materialized"] == 1
    assert workflow["proposal_items"][0] == {
        "proposal_id": proposal.proposal_id,
        "collection_id": "masks",
        "reviewer_id": reviewers[0].reviewer_id,
        "reviewer_name": "Ada",
        "kind": "edit",
        "source_item_id": "candidate",
        "state": "accepted",
        "materialized_item_id": "candidate",
        "materialized_item_version": 3,
        "created_at": workflow["proposal_items"][0]["created_at"],
        "resolved_at": workflow["proposal_items"][0]["resolved_at"],
    }
    assert _schema(path) == schema_before
    assert path.stat().st_mtime_ns == mtime_before


def test_workspace_statistics_describes_inter_model_consensus(
    tmp_path: Path,
) -> None:
    """Consensus overlap is reported separately from ground-truth metrics."""
    path = tmp_path / "model-consensus.gpkg"
    _workspace(path)
    prompt_models = {
        "green-accepted": ["solarseg", "agademer"],
        "orange-removed": ["solarseg"],
        "red-follow-up": ["solarseg", "agademer", "deeppvmapper"],
        "ungraded-edited": ["solarseg", "agademer"],
        "manual-mask": [],
    }
    with sqlite3.connect(path) as connection:
        connection.row_factory = sqlite3.Row
        connection.execute(
            "CREATE TABLE consensus ("
            "models TEXT, model_count INTEGER, mean_iou REAL, max_iom REAL, "
            "accepted INTEGER, cross_model_consensus INTEGER)"
        )
        connection.executemany(
            "INSERT INTO consensus VALUES (?, ?, ?, ?, ?, ?)",
            [
                ("solarseg", 1, 0.0, 0.0, 1, 0),
                ("agademer", 1, 0.0, 0.0, 0, 0),
                ("agademer,solarseg", 2, 0.4, 0.8, 1, 1),
                ("agademer,deeppvmapper,solarseg", 3, 0.6, 1.0, 1, 1),
            ],
        )
        for item_id, models in prompt_models.items():
            row = connection.execute(
                "SELECT properties_json FROM gr_items WHERE item_id = ?",
                (item_id,),
            ).fetchone()
            properties = json.loads(str(row["properties_json"]))
            properties["prompt_models"] = models
            connection.execute(
                "UPDATE gr_items SET properties_json = ? WHERE item_id = ?",
                (json.dumps(properties), item_id),
            )
        connection.execute(
            "CREATE TABLE run_metadata "
            "(section TEXT PRIMARY KEY, value_json TEXT NOT NULL)"
        )
        connection.executemany(
            "INSERT INTO run_metadata VALUES (?, ?)",
            [
                (
                    "model_roles",
                    json.dumps(
                        {
                            "proposal": [
                                "solarseg",
                                "agademer",
                                "deeppvmapper",
                            ],
                            "evidence": ["owlv2"],
                        }
                    ),
                ),
                (
                    "agreement",
                    json.dumps(
                        {
                            "strategy": "proposal_support",
                            "min_models": 2,
                            "iou_threshold": 0.3,
                            "iom_threshold": 0.5,
                        }
                    ),
                ),
            ],
        )

    consensus = workspace_statistics(path)["model_consensus"]

    assert consensus is not None
    assert consensus["candidate_count"] == 4
    assert consensus["accepted_count"] == 3
    assert consensus["accepted_percent"] == 75.0
    assert consensus["cross_model_count"] == 2
    assert consensus["cross_model_percent"] == 50.0
    assert consensus["single_model_accepted"] == 1
    assert consensus["mean_iou"]["median"] == 0.5
    assert consensus["max_iom"]["median"] == 0.9
    assert consensus["by_model_count"] == [
        {"model_count": 1, "candidates": 2, "accepted": 1, "cross_model": 0},
        {"model_count": 2, "candidates": 1, "accepted": 1, "cross_model": 1},
        {"model_count": 3, "candidates": 1, "accepted": 1, "cross_model": 1},
    ]
    assert consensus["review_items_by_proposal_model_count"] == [
        {
            "model_count": 0,
            "total": 1,
            "accepted": 0,
            "removed": 0,
            "pending": 1,
        },
        {
            "model_count": 1,
            "total": 1,
            "accepted": 0,
            "removed": 1,
            "pending": 0,
        },
        {
            "model_count": 2,
            "total": 2,
            "accepted": 2,
            "removed": 0,
            "pending": 0,
        },
        {
            "model_count": 3,
            "total": 1,
            "accepted": 0,
            "removed": 0,
            "pending": 1,
        },
    ]
    assert consensus["agreement"] == {
        "strategy": "proposal_support",
        "min_models": 2,
        "iou_threshold": 0.3,
        "iom_threshold": 0.5,
    }


def test_workspace_statistics_fingerprints_the_exact_experiment(
    tmp_path: Path,
) -> None:
    """Comparison fingerprints include selected seeds and effective imagery."""
    path = tmp_path / "review.gpkg"
    _workspace(path)
    with sqlite3.connect(path) as connection:
        connection.execute(
            "CREATE TABLE run_metadata "
            "(section TEXT PRIMARY KEY, value_json TEXT NOT NULL)"
        )
        connection.executemany(
            "INSERT INTO run_metadata (section, value_json) VALUES (?, ?)",
            [
                (
                    "source",
                    json.dumps(
                        {
                            "sha256": "source-hash",
                            "layer": "search_points",
                            "source_crs": "EPSG:4326",
                            "target_crs": "EPSG:25831",
                            "filters": {"category": "target"},
                            "selection_strategy": "random",
                            "selection_count": 1,
                            "random_seed": 7,
                        }
                    ),
                ),
                (
                    "imagery",
                    json.dumps(
                        {
                            "source": "reference",
                            "resolution_m": 0.25,
                            "sources": [
                                {
                                    "name": "reference",
                                    "type": "wms",
                                    "service_url": "https://example.test/wms",
                                    "layer": "imagery",
                                }
                            ],
                        }
                    ),
                ),
                (
                    "samples",
                    json.dumps(
                        [
                            {
                                "sample_id": "sample-1",
                                "source_fids": [4],
                                "source_seed_ids": ["seed-4"],
                                "points": [[1.0, 2.0]],
                                "imagery": {"source": "reference"},
                            }
                        ]
                    ),
                ),
            ],
        )

    experiment = workspace_statistics(path)["experiment"]

    assert experiment["source_sha256"] == "source-hash"
    assert len(experiment["source_selection_sha256"]) == 64
    assert len(experiment["imagery_configuration_sha256"]) == 64

    region = {'crs':'EPSG:4326', 'bbox':[0,0,3,3]}
    with sqlite3.connect(path) as connection:
        value, = connection.execute("SELECT value_json FROM run_metadata WHERE section='source'").fetchone()
        connection.execute("UPDATE run_metadata SET value_json=? WHERE section='source'",
                           (json.dumps({**json.loads(value), 'region': region}),))
    limited = workspace_statistics(path)['experiment']
    assert limited['region'] == region and limited['source_selection_sha256'] != experiment['source_selection_sha256']


def test_workspace_statistics_tolerates_malformed_item_json(
    tmp_path: Path,
) -> None:
    """Audit state remains usable when optional current properties are malformed."""
    path = tmp_path / "review.gpkg"
    repository = GeoPackageReviewRepository(path)
    service = ReviewService(repository)
    service.create_collection(
        "Masks",
        collection_id="masks",
        working_crs="EPSG:25831",
    )
    service.import_items(
        "masks",
        [ImportItem("candidate", box(0, 0, 2, 2))],
        source_crs="EPSG:25831",
    )
    service.flag_for_follow_up(
        "masks",
        "candidate",
        category="documentation",
        note=None,
        expected_version=1,
    )
    with sqlite3.connect(path) as connection:
        connection.execute(
            "UPDATE gr_items SET properties_json = '{broken' "
            "WHERE collection_id = 'masks' AND item_id = 'candidate'"
        )

    statistics = workspace_statistics(path)

    assert statistics["summary"]["follow_up"] == 1
    assert statistics["summary"]["active_area_m2"] is None
    assert statistics["automatic_grades"]["counts"] == {
        "green": 0,
        "orange": 0,
        "red": 0,
        "none": 1,
    }


def test_workspace_statistics_links_model_scores_from_evidence(
    tmp_path: Path,
) -> None:
    """Review masks inherit detector scores through consensus lineage."""
    path = tmp_path / "evidence.gpkg"
    repository = GeoPackageReviewRepository(path)
    service = ReviewService(repository)
    service.create_collection(
        "Masks",
        collection_id="masks",
        working_crs="EPSG:25831",
    )
    service.import_items(
        "masks",
        [
            ImportItem(
                "candidate",
                box(0, 0, 2, 2),
                {"consensus_ids": ["consensus-1"]},
            )
        ],
        source_crs="EPSG:25831",
    )
    service.accept("masks", "candidate", expected_version=1)
    with sqlite3.connect(path) as connection:
        connection.execute(
            "CREATE TABLE consensus (consensus_id TEXT, detection_ids TEXT)"
        )
        connection.execute(
            "CREATE TABLE detections ("
            "detection_id TEXT, model TEXT, score REAL, "
            "appearance_validation_positive_score REAL)"
        )
        connection.execute(
            "INSERT INTO consensus VALUES (?, ?)",
            ("consensus-1", "solar-1,owl-1"),
        )
        connection.executemany(
            "INSERT INTO detections VALUES (?, ?, ?, ?)",
            [
                ("solar-1", "solarseg", 0.72, None),
                ("owl-1", "owlv2_crop", 0.2, 0.61),
            ],
        )

    distributions = {
        (entry["model"], entry["metric"], entry["source"]): entry
        for entry in workspace_statistics(path)["confidence_distributions"][
            "series"
        ]
    }

    assert distributions[("solarseg", "score", "linked_detections")]["overall"][
        "median"
    ] == 0.72
    owl = distributions[
        ("owlv2_crop", "validation_positive_score", "linked_detections")
    ]
    assert owl["overall"]["median"] == 0.61


def test_workspace_statistics_never_merges_incompatible_score_series(
    tmp_path: Path,
) -> None:
    """Metric and lineage remain separate even when the model name is shared."""
    path = tmp_path / "mixed-scores.gpkg"
    repository = GeoPackageReviewRepository(path)
    service = ReviewService(repository)
    service.create_collection(
        "Masks",
        collection_id="masks",
        working_crs="EPSG:25831",
    )
    service.import_items(
        "masks",
        [
            ImportItem(
                "candidate",
                box(0, 0, 2, 2),
                {
                    "consensus_ids": ["consensus-1"],
                    "model_scores": {"owlv2": 0.9},
                },
            )
        ],
        source_crs="EPSG:25831",
    )
    with sqlite3.connect(path) as connection:
        connection.execute(
            "CREATE TABLE consensus (consensus_id TEXT, detection_ids TEXT)"
        )
        connection.execute(
            "CREATE TABLE detections ("
            "detection_id TEXT, model TEXT, score REAL, "
            "appearance_validation_positive_score REAL)"
        )
        connection.execute(
            "INSERT INTO consensus VALUES ('consensus-1', 'owl-raw,owl-positive')"
        )
        connection.executemany(
            "INSERT INTO detections VALUES (?, ?, ?, ?)",
            [
                ("owl-raw", "owlv2", 0.2, None),
                ("owl-positive", "owlv2", 0.1, 0.6),
            ],
        )

    series = workspace_statistics(path)["confidence_distributions"]["series"]

    assert {
        (entry["model"], entry["metric"], entry["source"])
        for entry in series
    } == {
        ("owlv2", "score", "linked_detections"),
        ("owlv2", "validation_positive_score", "linked_detections"),
        ("owlv2", "score", "item_properties"),
    }


def test_workspace_statistics_rejects_invalid_or_maskless_sqlite(
    tmp_path: Path,
) -> None:
    """Invalid databases and review packages without masks fail read-only."""
    invalid = tmp_path / "invalid.gpkg"
    invalid.write_bytes(b"not a sqlite database")
    invalid_contents = invalid.read_bytes()

    with pytest.raises(ValueError, match="Invalid review GeoPackage"):
        workspace_statistics(invalid)

    assert invalid.read_bytes() == invalid_contents

    maskless = tmp_path / "maskless.gpkg"
    repository = GeoPackageReviewRepository(maskless)
    ReviewService(repository).create_collection(
        "Proposals",
        collection_id="proposals",
        working_crs="EPSG:25831",
        purpose="proposal_triage",
    )
    schema_before = _schema(maskless)

    with pytest.raises(ValueError, match="no mask_output collection"):
        workspace_statistics(maskless)

    assert _schema(maskless) == schema_before
