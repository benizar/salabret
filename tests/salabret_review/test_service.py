"""Tests for the GeoPackage review repository and service."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
import fiona
from shapely import from_wkb
from shapely.geometry import Point, box, mapping

import salabret_review.export as review_export

from salabret_review import (
    ExportTopologyError,
    GeoPackageReviewRepository,
    ImportItem,
    ReviewRepositoryError,
    ReviewService,
    VersionConflictError,
    evidence_feature_collection,
    overlap_report,
    prepare_review_workspace,
)


def _service(tmp_path: Path) -> tuple[ReviewService, GeoPackageReviewRepository]:
    """Create a file-backed service suitable for multiple connections."""
    repository = GeoPackageReviewRepository(tmp_path / "review.gpkg")
    return ReviewService(repository), repository


def _collection(service: ReviewService) -> str:
    """Create the standard projected test collection."""
    return service.create_collection(
        "Tarragona review",
        collection_id="review",
        working_crs="EPSG:25831",
        wms={"url": "https://example.test/wms", "layers": "ortho"},
    ).collection_id


def test_feature_collection_reuses_one_crs_transformer(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Large review responses must not initialize pyproj per geometry."""
    service, _repository = _service(tmp_path)
    collection_id = _collection(service)
    service.import_items(
        collection_id,
        [
            ImportItem(f"mask-{index}", box(index, 0, index + 1, 1))
            for index in range(3)
        ],
        source_crs="EPSG:25831",
    )
    original = review_export.Transformer.from_crs
    calls = 0

    def counting_transformer(*args: object, **kwargs: object) -> object:
        nonlocal calls
        calls += 1
        return original(*args, **kwargs)

    monkeypatch.setattr(review_export.Transformer, "from_crs", counting_transformer)

    document = service.feature_collection(collection_id)

    assert len(document["features"]) == 3
    assert calls == 1


def _write_evidence_layer(
    path: Path,
    layer: str,
    geometry,
    properties: dict[str, object],
) -> None:
    """Append one compact evidence layer to a test GeoPackage."""
    schema = {
        "geometry": geometry.geom_type,
        "properties": {
            key: "str" if isinstance(value, str) else "int"
            for key, value in properties.items()
        },
    }
    with fiona.open(
        path,
        mode="w",
        driver="GPKG",
        layer=layer,
        crs="EPSG:25831",
        schema=schema,
    ) as destination:
        destination.write(
            {"geometry": mapping(geometry), "properties": properties}
        )


def test_workspace_supports_mask_and_proposal_review_collections(
    tmp_path: Path,
) -> None:
    """Proposal triage stays separate from editable, topology-checked masks."""
    service, repository = _service(tmp_path)
    masks = service.create_collection(
        "Masks",
        collection_id="masks",
        working_crs="EPSG:25831",
        purpose="mask_output",
    )
    proposals = service.create_collection(
        "Proposals",
        collection_id="proposals",
        working_crs="EPSG:25831",
        purpose="proposal_triage",
    )
    service.import_items(
        masks.collection_id,
        [ImportItem("same-id", box(0, 0, 2, 2))],
        source_crs="EPSG:25831",
    )
    proposal = service.import_items(
        proposals.collection_id,
        [
            ImportItem(
                "same-id",
                box(0, 0, 2, 2),
                {"automatic_consensus_grade": "red"},
            ),
            ImportItem(
                "green-id",
                box(3, 0, 5, 2),
                {"automatic_consensus_grade": "green"},
            ),
        ],
        source_crs="EPSG:25831",
    )
    red_proposal = proposal[0]
    green_proposal = proposal[1]

    assert red_proposal.properties["area_m2"] == 4.0
    assert [item.purpose for item in repository.list_collections()] == [
        "mask_output",
        "proposal_triage",
    ]
    with fiona.open(repository.path, layer="review_items") as source:
        assert {item["properties"]["collection_id"] for item in source} == {
            "masks",
            "proposals",
        }
    with pytest.raises(ValueError, match="immutable"):
        service.edit_geometry(
            "proposals",
            red_proposal.item_id,
            box(0, 0, 3, 3),
            geometry_crs="EPSG:25831",
            expected_version=1,
        )
    with pytest.raises(ValueError, match="reviewed_only"):
        service.export_feature_collection("proposals")
    accepted_red = service.accept(
        "proposals",
        red_proposal.item_id,
        expected_version=1,
    )
    removed_green = service.remove(
        "proposals",
        green_proposal.item_id,
        reason="Human reviewer rejected the automatic green grade",
        expected_version=1,
    )
    exported = service.export_feature_collection(
        "proposals",
        reviewed_only=True,
    )

    assert accepted_red.decision == "include"
    assert removed_green.decision == "remove"
    assert [feature["id"] for feature in exported["features"]] == ["same-id"]


def test_workspace_preserves_all_evidence_and_soft_removed_geometry(
    tmp_path: Path,
) -> None:
    """Review initialization copies every evidence layer without destructive edits."""
    source = tmp_path / "run.gpkg"
    workspace = tmp_path / "review.gpkg"
    _write_evidence_layer(source, "origins", Point(0, 0), {"sample_id": "s1"})
    _write_evidence_layer(
        source,
        "spatial_context",
        box(-1, -1, 11, 11),
        {"sample_id": "s1", "context_id": "context-1"},
    )
    _write_evidence_layer(
        source,
        "detections",
        box(0, 0, 10, 10),
        {"detection_id": "d1", "model": "solarseg"},
    )
    _write_evidence_layer(
        source,
        "proposal_masks",
        box(1, 1, 9, 9),
        {
            "detection_id": "d1",
            "sample_id": "s1",
            "validation_status": "rejected",
        },
    )
    _write_evidence_layer(
        source,
        "masks",
        box(1, 1, 8, 8),
        {"mask_id": "m1", "consensus_id": "c1"},
    )
    _write_evidence_layer(
        source,
        "installations",
        box(1, 1, 8, 8),
        {"installation_id": "i1", "source_mask_ids": "m1"},
    )

    records = prepare_review_workspace(
        source,
        workspace,
        working_crs="EPSG:25831",
    )
    repository = GeoPackageReviewRepository(workspace)
    service = ReviewService(repository)
    collection_id = _collection(service)
    item = service.import_items(
        collection_id,
        [
            ImportItem(
                record.source_feature_id,
                record.geometry,
                record.properties,
                record.record_id,
            )
            for record in records
        ],
        source_crs="EPSG:25831",
    )[0]
    service.remove(
        collection_id,
        item.item_id,
        reason="dubious shadow",
        expected_version=1,
    )

    layers = set(fiona.listlayers(workspace))
    assert {
        "origins",
        "spatial_context",
        "detections",
        "proposal_masks",
        "masks",
        "installations",
        "review_items",
        "review_history",
    }.issubset(layers)
    with fiona.open(workspace, layer="proposal_masks") as evidence:
        assert next(iter(evidence))["properties"]["validation_status"] == "rejected"
    with fiona.open(workspace, layer="review_items") as reviewed:
        feature = next(iter(reviewed))
        assert feature["properties"]["decision"] == "remove"
        assert feature["geometry"] is not None
    with fiona.open(workspace, layer="installations") as originals:
        assert len(originals) == 1
    evidence = evidence_feature_collection(workspace, "proposal_masks")
    assert len(evidence["features"]) == 1
    selected_evidence = evidence_feature_collection(
        workspace,
        "proposal_masks",
        sample_ids={"s1"},
    )
    excluded_evidence = evidence_feature_collection(
        workspace,
        "proposal_masks",
        sample_ids={"other"},
    )
    assert len(selected_evidence["features"]) == 1
    assert excluded_evidence["features"] == []


def test_deferred_gis_mirrors_flush_from_canonical_review_state(
    tmp_path: Path,
) -> None:
    """Web saves can defer derived GIS layers without losing canonical state."""
    repository = GeoPackageReviewRepository(
        tmp_path / "deferred.gpkg",
        defer_layer_sync=True,
    )
    service = ReviewService(repository)
    collection_id = _collection(service)
    imported = service.import_items(
        collection_id,
        [ImportItem("candidate", box(0, 0, 2, 2))],
        source_crs="EPSG:25831",
    )[0]
    repository.flush_review_layers()

    accepted = service.accept(
        collection_id,
        imported.item_id,
        expected_version=1,
    )
    manual = service.create_manual(
        collection_id,
        box(3, 0, 5, 2),
        geometry_crs="EPSG:25831",
        item_id="manual",
    )

    assert accepted.review_state == "reviewed"
    assert manual.manually_created
    assert len(repository.list_items(collection_id)) == 2
    with fiona.open(repository.path, layer="review_items") as source:
        stale = list(source)
    with fiona.open(repository.path, layer="review_history") as source:
        stale_history = list(source)
    assert len(stale) == 1
    assert stale[0]["properties"]["state"] == "pending"
    assert len(stale_history) == 1

    repository.flush_review_layers()
    repository.flush_review_layers()

    with fiona.open(repository.path, layer="review_items") as source:
        current = {
            feature["properties"]["item_id"]: feature
            for feature in source
        }
    with fiona.open(repository.path, layer="review_history") as source:
        history = list(source)
    assert set(current) == {"candidate", "manual"}
    assert current["candidate"]["properties"]["state"] == "reviewed"
    assert len(history) == 3


def test_import_defaults_lifecycle_audit_and_optimistic_versions(
    tmp_path: Path,
) -> None:
    """Decision mutations are soft, reasoned, versioned, and audited."""
    service, repository = _service(tmp_path)
    collection_id = _collection(service)
    imported = service.import_items(
        collection_id,
        [
            ImportItem(
                "candidate-1",
                box(1.0, 41.0, 1.001, 41.001),
                {"model": "sam2"},
                "mask-1",
            )
        ],
        source_crs="EPSG:4326",
    )[0]

    assert imported.decision == "include"
    assert imported.review_state == "pending"
    assert imported.version == 1
    assert imported.geometry.bounds[0] > 300_000

    with pytest.raises(ValueError, match="reason"):
        service.remove(
            collection_id,
            imported.item_id,
            reason="  ",
            expected_version=1,
        )

    removed = service.remove(
        collection_id,
        imported.item_id,
        reason="shadow",
        expected_version=1,
    )
    assert removed.decision == "remove"
    assert removed.removal_reason == "shadow"
    assert removed.version == 2

    with pytest.raises(VersionConflictError) as conflict:
        service.accept(
            collection_id,
            imported.item_id,
            expected_version=1,
        )
    assert conflict.value.actual == 2

    restored = service.restore(
        collection_id,
        imported.item_id,
        expected_version=2,
    )
    assert restored.decision == "include"
    assert restored.review_state == "pending"
    assert restored.removal_reason is None
    assert restored.version == 3

    with pytest.raises(ValueError, match="Follow-up category"):
        service.flag_for_follow_up(
            collection_id,
            imported.item_id,
            category="unknown",
            note=None,
            expected_version=3,
        )
    flagged = service.flag_for_follow_up(
        collection_id,
        imported.item_id,
        category="fieldwork",
        note="Roof access required",
        expected_version=3,
    )
    assert flagged.review_state == "pending"
    assert flagged.decision == "include"
    assert flagged.properties["review_follow_up"] == "fieldwork"
    assert flagged.properties["review_follow_up_note"] == "Roof access required"
    assert flagged.version == 4

    accepted = service.accept(
        collection_id,
        imported.item_id,
        expected_version=4,
    )
    assert accepted.review_state == "reviewed"
    assert "review_follow_up" not in accepted.properties
    assert "review_follow_up_note" not in accepted.properties
    assert accepted.version == 5

    events = repository.list_audit_events(
        collection_id,
        item_id=imported.item_id,
    )
    assert [event.action for event in events] == [
        "imported",
        "removed",
        "restored",
        "flagged_for_follow_up",
        "accepted",
    ]
    assert events[1].payload["before"]["review_state"] == "pending"
    assert events[1].payload["after"]["decision"] == "remove"
    assert events[2].payload["before"]["decision"] == "remove"
    assert events[2].payload["after"] == {
        "decision": "include",
        "removal_reason": None,
        "review_state": "pending",
        "version": 3,
    }
    assert events[3].payload["category"] == "fieldwork"
    assert events[3].payload["note"] == "Roof access required"
    assert events[4].payload["after"]["review_state"] == "reviewed"


def test_batch_review_is_atomic_and_audited(tmp_path: Path) -> None:
    """Bulk review commits all item versions together or rolls every item back."""
    service, repository = _service(tmp_path)
    collection_id = _collection(service)
    first, second = service.import_items(
        collection_id,
        [
            ImportItem("first", box(0, 0, 2, 2)),
            ImportItem("second", box(3, 0, 5, 2)),
        ],
        source_crs="EPSG:25831",
    )

    with pytest.raises(VersionConflictError):
        service.review_many(
            collection_id,
            [(first.item_id, 1), (second.item_id, 2)],
            action="accept",
        )

    assert [item.version for item in repository.list_items(collection_id)] == [1, 1]
    assert [
        event.action for event in repository.list_audit_events(collection_id)
    ] == ["collection_created", "imported", "imported"]

    reviewed = service.review_many(
        collection_id,
        [(first.item_id, 1), (second.item_id, 1)],
        action="follow-up",
        category="fieldwork",
        note="Inspect both roofs",
    )

    assert [item.version for item in reviewed] == [2, 2]
    assert all(item.review_state == "pending" for item in reviewed)
    assert all(
        item.properties["review_follow_up"] == "fieldwork"
        for item in reviewed
    )
    assert [
        event.action for event in repository.list_audit_events(collection_id)
    ][-2:] == ["flagged_for_follow_up", "flagged_for_follow_up"]


def test_multiple_geometry_edits_are_atomic(tmp_path: Path) -> None:
    """A multi-selection saves all changed geometries or none of them."""
    service, repository = _service(tmp_path)
    collection_id = _collection(service)
    first, second = service.import_items(
        collection_id,
        [
            ImportItem("first", box(0, 0, 2, 2)),
            ImportItem("second", box(3, 0, 5, 2)),
        ],
        source_crs="EPSG:25831",
    )

    with pytest.raises(VersionConflictError):
        service.edit_geometries(
            collection_id,
            [
                (first.item_id, 1, box(0, 0, 2.5, 2.5)),
                (second.item_id, 2, box(3, 0, 5.5, 2.5)),
            ],
            geometry_crs="EPSG:25831",
        )

    unchanged = repository.list_items(collection_id)
    assert [item.version for item in unchanged] == [1, 1]
    assert unchanged[0].geometry.equals(first.geometry)
    assert unchanged[1].geometry.equals(second.geometry)

    edited = service.edit_geometries(
        collection_id,
        [
            (first.item_id, 1, box(0, 0, 2.5, 2.5)),
            (second.item_id, 1, box(3, 0, 5.5, 2.5)),
        ],
        geometry_crs="EPSG:25831",
    )

    assert [item.version for item in edited] == [2, 2]
    assert all(item.geometry_edited for item in edited)
    assert [item.properties["area_m2"] for item in edited] == [6.25, 6.25]
    assert [
        event.action for event in repository.list_audit_events(collection_id)
    ][-2:] == ["geometry_edited", "geometry_edited"]


def test_multiple_undo_restores_snapshots_without_deleting_history(
    tmp_path: Path,
) -> None:
    """Repeated undo walks effective history and appends audited snapshots."""
    service, repository = _service(tmp_path)
    collection_id = _collection(service)
    first, second = service.import_items(
        collection_id,
        [
            ImportItem("first", box(0, 0, 2, 2)),
            ImportItem("second", box(3, 0, 5, 2)),
        ],
        source_crs="EPSG:25831",
    )
    edited = service.edit_geometries(
        collection_id,
        [
            (first.item_id, 1, box(0, 0, 2.5, 2.5)),
            (second.item_id, 1, box(3, 0, 5.5, 2.5)),
        ],
        geometry_crs="EPSG:25831",
    )
    removed = service.review_many(
        collection_id,
        [(item.item_id, item.version) for item in edited],
        action="remove",
        reason="duplicate",
    )

    first_undo = service.undo_many(
        collection_id,
        [(item.item_id, item.version) for item in removed],
    )

    assert [item.version for item in first_undo] == [4, 4]
    assert all(item.last_action == "undone" for item in first_undo)
    assert all(item.review_state == "reviewed" and item.decision == "include" for item in first_undo)
    assert all(item.can_undo for item in first_undo)
    assert first_undo[0].geometry.equals(edited[0].geometry)

    second_undo = service.undo_many(
        collection_id,
        [(item.item_id, item.version) for item in first_undo],
    )

    assert [item.version for item in second_undo] == [5, 5]
    assert not any(item.can_undo for item in second_undo)
    assert second_undo[0].geometry.equals(first.geometry)
    assert second_undo[1].geometry.equals(second.geometry)
    with pytest.raises(ValueError, match="No earlier version"):
        service.undo_many(
            collection_id,
            [(item.item_id, item.version) for item in second_undo],
        )
    assert [
        version.action
        for version in repository.list_versions(
            collection_id,
            item_id=first.item_id,
        )
    ] == ["imported", "geometry_edited", "removed", "undone", "undone"]


def test_geometry_edits_and_manual_items_store_working_crs_wkb(
    tmp_path: Path,
) -> None:
    """Client geometries are normalized before direct WKB persistence."""
    service, repository = _service(tmp_path)
    collection_id = _collection(service)
    original = service.import_items(
        collection_id,
        [ImportItem("candidate", box(1, 41, 1.001, 41.001))],
        source_crs="EPSG:4326",
    )[0]
    removed = service.remove(
        collection_id,
        original.item_id,
        reason="geometry needs correction",
        expected_version=1,
    )
    edited = service.edit_geometry(
        collection_id,
        original.item_id,
        box(1.01, 41.01, 1.012, 41.012),
        geometry_crs="EPSG:4326",
        expected_version=removed.version,
    )
    manual = service.create_manual(
        collection_id,
        box(1.02, 41.02, 1.021, 41.021),
        geometry_crs="EPSG:4326",
        properties={"operator": "reviewer"},
        item_id="manual-test",
    )

    assert edited.version == 3
    assert edited.decision == "include"
    assert edited.review_state == "reviewed"
    assert edited.removal_reason is None
    assert edited.geometry.bounds[0] > 300_000
    assert edited.geometry_edited
    assert not edited.manually_created
    assert edited.last_action == "geometry_edited"
    assert manual.decision == "include"
    assert manual.review_state == "pending"
    assert manual.source_id is None
    assert not manual.geometry_edited
    assert manual.manually_created
    assert manual.last_action == "manual_created"

    completed_manual = service.accept(
        collection_id,
        manual.item_id,
        expected_version=1,
    )
    assert completed_manual.review_state == "reviewed"
    assert completed_manual.manually_created
    assert completed_manual.last_action == "accepted"
    edited_feature = service.feature_collection(
        collection_id,
        [edited],
    )["features"][0]
    assert edited_feature["properties"]["_review_geometry_edited"] is True
    assert edited_feature["properties"]["_review_last_action"] == (
        "geometry_edited"
    )

    with sqlite3.connect(repository.path) as connection:
        raw_wkb = connection.execute(
            """
            SELECT geometry_wkb FROM gr_items
            WHERE collection_id = ? AND item_id = ?
            """,
            (collection_id, edited.item_id),
        ).fetchone()[0]
    assert from_wkb(raw_wkb).equals_exact(edited.geometry, tolerance=0)
    versions = repository.list_versions(collection_id, item_id=edited.item_id)
    assert [item.action for item in versions] == [
        "imported",
        "removed",
        "geometry_edited",
    ]
    assert versions[0].geometry.equals_exact(original.geometry, tolerance=0)
    assert versions[-1].geometry.equals_exact(edited.geometry, tolerance=0)

    import fiona

    assert {"review_items", "review_history"}.issubset(
        fiona.listlayers(repository.path)
    )
    with fiona.open(repository.path, layer="review_items") as source:
        current = {feature["properties"]["item_id"]: feature for feature in source}
    assert current[edited.item_id]["properties"]["state"] == "reviewed"
    with fiona.open(repository.path, layer="review_history") as source:
        assert len(source) == 5
    event = repository.list_audit_events(
        collection_id,
        item_id=edited.item_id,
    )[-1]
    assert event.action == "geometry_edited"
    assert event.payload["old_geometry_wkb_hex"]
    assert event.payload["new_geometry_wkb_hex"]
    assert event.payload["geometry_changed"] is True
    assert event.payload["before"]["decision"] == "remove"
    assert event.payload["after"]["review_state"] == "reviewed"


def test_solo_reviewer_can_finalize_export_and_resume_after_roster_changes(
    tmp_path: Path,
) -> None:
    """One named reviewer can export while uncertainty stays pending."""
    service, repository = _service(tmp_path)
    collection_id = _collection(service)
    service.import_items(
        collection_id,
        [
            ImportItem("accepted", box(0, 0, 2, 2)),
            ImportItem("removed", box(3, 0, 5, 2)),
            ImportItem("doubt", box(6, 0, 8, 2)),
        ],
        source_crs="EPSG:25831",
    )
    reviewer = service.create_reviewer("Ada")
    for item_id, decision in (
        ("accepted", "include"), ("removed", "remove"), ("doubt", "uncertain"),
    ):
        service.submit_reviews(
            collection_id,
            reviewer.reviewer_id,
            [{"item_id": item_id, "assignment_version": 1}],
            decision=decision,
            reason="false_positive" if decision == "remove" else None,
            category="documentation" if decision == "uncertain" else None,
        )
    exported = service.export_feature_collection(collection_id, reviewed_only=True)
    assert [feature["id"] for feature in exported["features"]] == ["accepted"]
    assert repository.get_item(collection_id, "removed").review_state == "reviewed"
    assert repository.get_item(collection_id, "doubt").review_state == "pending"
    assert repository.workflow_summary(collection_id)["finalized"] == 2

    second = service.create_reviewer("Bernat")
    assert service.export_feature_collection(collection_id, reviewed_only=True)[
        "features"
    ] == []
    service.delete_reviewer(second.reviewer_id)
    restored = service.export_feature_collection(collection_id, reviewed_only=True)
    assert [feature["id"] for feature in restored["features"]] == ["accepted"]
    assert repository.workflow_summary(collection_id)["finalized"] == 2


def test_all_reviewers_receive_every_item_and_geometry_stays_frozen(
    tmp_path: Path,
) -> None:
    """A dynamic roster reviews one frozen cohort and proposes geometry separately."""
    service, repository = _service(tmp_path)
    collection_id = _collection(service)
    service.import_items(
        collection_id,
        [
            ImportItem("agreement", box(0, 0, 2, 2)),
            ImportItem("disagreement", box(3, 0, 5, 2)),
            ImportItem("pending", box(6, 0, 8, 2)),
        ],
        source_crs="EPSG:25831",
    )
    reviewers = [service.create_reviewer(name) for name in ("Ada", "Bernat")]
    assert repository.get_collection(collection_id).review_policy == (
        "all_reviewers_independent"
    )
    assignments = repository.list_assignments(collection_id)
    assert len(assignments) == 6
    assert all(
        sum(
            assignment.reviewer_id == reviewer.reviewer_id
            for assignment in assignments
            if assignment.item_id in {"agreement", "disagreement", "pending"}
        )
        == 3
        for reviewer in reviewers
    )
    for reviewer in reviewers:
        assignment = next(
            value
            for value in assignments
            if value.item_id == "agreement"
            and value.reviewer_id == reviewer.reviewer_id
        )
        service.submit_reviews(
            collection_id,
            reviewer.reviewer_id,
            [{"item_id": "agreement", "assignment_version": 1}],
            decision="include",
        )
    agreed = repository.get_item(collection_id, "agreement")
    outcome = repository.list_outcomes(
        collection_id,
        item_id="agreement",
    )[0]
    assert agreed.review_state == "reviewed"
    assert agreed.decision == "include"
    assert outcome.resolution == "agreement"
    assert outcome.decided_by_assignment_id is None

    for reviewer, decision in zip(reviewers, ("include", "remove"), strict=True):
        service.submit_reviews(
            collection_id,
            reviewer.reviewer_id,
            [{"item_id": "disagreement", "assignment_version": 1}],
            decision=decision,
            reason="false_positive" if decision == "remove" else None,
        )
    disputed = repository.get_item(collection_id, "disagreement")
    assert disputed.review_state == "pending"
    queue = service.reviewer_feature_collection(
        collection_id, reviewers[0].reviewer_id
    )
    disputed_feature = next(
        feature
        for feature in queue["features"]
        if feature["id"] == "disagreement"
    )
    assert disputed_feature["properties"]["_review_workflow_state"] == (
        "accepted"
    )
    assert "_review_primary_reviews" not in disputed_feature["properties"]
    assert "_review_primary_count" not in disputed_feature["properties"]
    assert "_review_final_decision" not in disputed_feature["properties"]

    third = service.create_reviewer("Carla")
    assert len(repository.list_assignments(collection_id)) == 9
    assert repository.get_item(collection_id, "agreement").review_state == "pending"
    third_assignments = repository.list_assignments(
        collection_id,
        reviewer_id=third.reviewer_id,
    )
    service.submit_reviews(
        collection_id,
        third.reviewer_id,
        [{"item_id": "agreement", "assignment_version": 1}],
        decision="include",
    )
    service.submit_reviews(
        collection_id,
        third.reviewer_id,
        [{"item_id": "disagreement", "assignment_version": 1}],
        decision="remove",
        reason="false_positive",
    )
    adjudicated = repository.get_item(collection_id, "disagreement")
    adjudicated_outcome = repository.list_outcomes(
        collection_id,
        item_id="disagreement",
    )[0]
    assert adjudicated.review_state == "reviewed"
    assert adjudicated.decision == "remove"
    assert adjudicated_outcome.resolution == "adjudication"
    assert adjudicated_outcome.decided_by_assignment_id is None

    original = repository.get_item(collection_id, "pending")
    proposals = service.propose_geometry_edits(
        collection_id,
        reviewers[0].reviewer_id,
        [("pending", original.version, box(6, 0, 9, 3))],
        geometry_crs="EPSG:25831",
    )
    manual = service.propose_new_geometry(
        collection_id,
        reviewers[0].reviewer_id,
        box(10, 0, 12, 2),
        geometry_crs="EPSG:25831",
    )
    assert proposals[0].reviewer_name == "Ada"
    assert proposals[0].kind == "edit"
    assert proposals[0].base_item_version == original.version
    assert manual.kind == "new"
    assert repository.get_item(collection_id, "pending").geometry.equals(
        original.geometry
    )
    assert len(repository.list_geometry_proposals(collection_id)) == 2

    unused = service.create_reviewer("Dídac")
    service.delete_reviewer(unused.reviewer_id)
    assert len(repository.list_reviewers()) == 3

    accepted = service.resolve_geometry_proposal(
        collection_id,
        proposals[0].proposal_id,
        reviewers[1].reviewer_id,
        accept=True,
    )
    rejected = service.resolve_geometry_proposal(
        collection_id,
        manual.proposal_id,
        third.reviewer_id,
        accept=False,
    )
    materialized = repository.get_item(collection_id, "pending")
    assert accepted.state == "accepted"
    assert accepted.materialized_item_id == "pending"
    assert accepted.materialized_item_version == 2
    assert rejected.state == "rejected"
    assert materialized.version == 2
    assert materialized.review_state == "pending"
    assert materialized.geometry.equals(box(6, 0, 9, 3))
    assert materialized.properties["review_contribution_reviewer_name"] == "Ada"
    revalidation = [
        assignment
        for assignment in repository.list_assignments(
            collection_id,
            item_id="pending",
        )
        if assignment.round_no == 2
    ]
    assert len(revalidation) == 3
    own_view = service.reviewer_feature_collection(
        collection_id,
        reviewers[0].reviewer_id,
    )
    peer_view = service.reviewer_feature_collection(
        collection_id,
        reviewers[1].reviewer_id,
    )
    own_pending = next(
        feature for feature in own_view["features"] if feature["id"] == "pending"
    )
    peer_pending = next(
        feature for feature in peer_view["features"] if feature["id"] == "pending"
    )
    assert own_pending["properties"]["review_contribution_reviewer_name"] == "Ada"
    assert "review_contribution_reviewer_name" not in peer_pending["properties"]
    for assignment in revalidation:
        service.submit_reviews(
            collection_id,
            assignment.reviewer_id,
            [{"item_id": "pending", "assignment_version": 1}],
            decision="include",
        )
    revalidated = repository.get_item(collection_id, "pending")
    assert revalidated.review_state == "reviewed"
    assert repository.list_outcomes(
        collection_id,
        item_id="pending",
    )[0].round_no == 2

    second_manual = service.propose_new_geometry(
        collection_id,
        third.reviewer_id,
        box(13, 0, 15, 2),
        geometry_crs="EPSG:25831",
    )
    accepted_manual = service.resolve_geometry_proposal(
        collection_id,
        second_manual.proposal_id,
        reviewers[1].reviewer_id,
        accept=True,
    )
    created = repository.get_item(
        collection_id,
        str(accepted_manual.materialized_item_id),
    )
    assert accepted_manual.state == "accepted"
    assert created.version == 1
    assert created.manually_created is True
    assert created.properties["review_contribution_reviewer_name"] == "Carla"
    assert len([
        assignment
        for assignment in repository.list_assignments(
            collection_id,
            item_id=created.item_id,
        )
        if assignment.round_no == 2
    ]) == 3

    with pytest.raises(ReviewRepositoryError, match="submitted decisions"):
        service.delete_reviewer(reviewers[0].reviewer_id)

    with pytest.raises(ValueError, match="independent review assignments"):
        service.accept(collection_id, "pending", expected_version=1)
    assert {value.item_id for value in third_assignments} == {
        "agreement",
        "disagreement",
        "pending",
    }


def test_active_and_reviewed_exports_exclude_soft_removed_items(
    tmp_path: Path,
) -> None:
    """Export modes include pending active items only when requested."""
    service, _ = _service(tmp_path)
    collection_id = _collection(service)
    first, second = service.import_items(
        collection_id,
        [
            ImportItem("pending", box(300_000, 4_500_000, 300_010, 4_500_010)),
            ImportItem("accepted", box(300_020, 4_500_000, 300_030, 4_500_010)),
        ],
        source_crs="EPSG:25831",
    )
    service.remove(
        collection_id,
        first.item_id,
        reason="false positive",
        expected_version=1,
    )
    service.accept(collection_id, second.item_id, expected_version=1)
    manual = service.create_manual(
        collection_id,
        box(300_040, 4_500_000, 300_050, 4_500_010),
        geometry_crs="EPSG:25831",
        item_id="manual",
    )
    assert manual.review_state == "pending"
    service.accept(collection_id, manual.item_id, expected_version=1)

    path = service.export_geojson(
        collection_id,
        tmp_path / "reviewed.geojson",
        reviewed_only=True,
        exported_by='Núria',
    )
    document = json.loads(path.read_text(encoding="utf-8"))
    exported_ids = {
        feature["properties"]["_review_item_id"]
        for feature in document["features"]
    }
    assert exported_ids == {"accepted", "manual"}
    assert document['salabret_export']['exported_by'] == 'Núria'
    assert "crs" not in document

    pytest.importorskip("fiona")
    gpkg_path = service.export_geopackage(
        collection_id,
        tmp_path / "reviewed.gpkg",
        reviewed_only=True,
        exported_by='Josep',
    )
    import fiona

    with fiona.open(gpkg_path, layer="reviewed_installations") as source:
        assert len(source) == 2
        assert source.tags()['exported_by'] == 'Josep'
        assert source.crs.to_epsg() == 25831


def test_empty_reviewed_geopackage_export_is_valid(tmp_path: Path) -> None:
    """A collection can be exported before any item has completed review."""
    pytest.importorskip("fiona")
    service, _ = _service(tmp_path)
    collection_id = _collection(service)
    service.import_items(
        collection_id,
        [ImportItem("pending", box(300_000, 4_500_000, 300_010, 4_500_010))],
        source_crs="EPSG:25831",
    )

    geojson_path = service.export_geojson(
        collection_id,
        tmp_path / "empty-reviewed.geojson",
        reviewed_only=True,
    )
    document = json.loads(geojson_path.read_text(encoding="utf-8"))
    assert document == {"type": "FeatureCollection", "features": []}

    path = service.export_geopackage(
        collection_id,
        tmp_path / "empty-reviewed.gpkg",
        reviewed_only=True,
    )

    import fiona

    with fiona.open(path, layer="reviewed_installations") as source:
        assert len(source) == 0


def test_overlap_report_blocks_invalid_active_exports_with_tolerance(
    tmp_path: Path,
) -> None:
    """Only positive overlap above tolerance prevents active export."""
    service, repository = _service(tmp_path)
    collection_id = _collection(service)
    first, second, touching = service.import_items(
        collection_id,
        [
            ImportItem("first", box(0, 0, 10, 10)),
            ImportItem("second", box(5, 0, 15, 10)),
            ImportItem("touching", box(15, 0, 20, 10)),
        ],
        source_crs="EPSG:25831",
    )

    report = overlap_report(
        service.active_items(collection_id),
        area_tolerance=49.0,
    )
    assert not report.is_valid
    assert report.area_tolerance == 49.0
    assert len(report.overlaps) == 1
    assert report.overlaps[0].first_item_id == first.item_id
    assert report.overlaps[0].second_item_id == second.item_id
    assert report.overlaps[0].intersection_area == 50.0

    with pytest.raises(ExportTopologyError, match="first/second") as error:
        service.export_geojson(
            collection_id,
            tmp_path / "invalid.geojson",
        )
    assert error.value.report.overlaps == report.overlaps

    allowed_path = service.export_geojson(
        collection_id,
        tmp_path / "tolerated.geojson",
        overlap_area_tolerance=50.0,
    )
    assert allowed_path.exists()
    assert "crs" not in json.loads(allowed_path.read_text(encoding="utf-8"))

    service.remove(
        collection_id,
        second.item_id,
        reason="overlapping duplicate",
        expected_version=1,
    )
    valid_report = overlap_report(repository.list_items(collection_id))
    assert valid_report.is_valid
    assert touching.decision == "include"

    with pytest.raises(ValueError, match="finite non-negative"):
        overlap_report([], area_tolerance=float("nan"))
