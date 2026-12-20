"""Tests for multi-installation project outputs."""

from __future__ import annotations

import json
import sqlite3
from datetime import date
from pathlib import Path

import pytest
from shapely.geometry import Point, box

from salabret_pipeline.gis_outputs.metadata import _review_wms_descriptor
from salabret_pipeline.outputs import (
    write_project_outputs,
    write_run_metadata,
)
from salabret_pipeline.project_test import (
    consolidate_segmentations,
    deduplicate_segmentations,
)
from salabret_pipeline.segmentation import group_segmentations
from salabret_pipeline.types import (
    Consensus,
    Detection,
    Parcel,
    PreparedSample,
    Seed,
    Segmentation,
    SpatialContextFeature,
)


def test_review_wms_uses_canonical_imagery_provenance() -> None:
    """The reviewer identifies the configured orthophoto without a basemap fallback."""
    descriptor = _review_wms_descriptor(
        {
            "wms": {
                "url": "https://example.test/wms",
                "layers": "orthophoto_color_2024",
                "version": "1.3.0",
            }
        },
        {
            "provider": "Imagery authority",
            "product": "Territorial orthophoto",
            "year": 2024,
            "license": "CC-BY-4.0",
            "published_at": date(2025, 7, 10),
        },
    )

    assert descriptor == {
        "url": "https://example.test/wms",
        "layers": "orthophoto_color_2024",
        "version": "1.3.0",
        "provider": "Imagery authority",
        "product": "Territorial orthophoto",
        "year": 2024,
        "license": "CC-BY-4.0",
        "published_at": "2025-07-10",
        "format": "image/jpeg",
        "transparent": False,
    }


def test_review_wms_redacts_url_credentials() -> None:
    """A portable review workspace must not persist WMS access secrets."""
    descriptor = _review_wms_descriptor(
        {
            "wms": {
                "url": "https://user:secret@example.test/wms?token=value",
                "layers": "orthophoto",
            }
        },
        {},
    )

    assert descriptor["url"] == "https://example.test/wms?token=REDACTED"


def test_run_manifest_publication_preserves_existing_file_on_dump_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed YAML serialization never exposes a partial run manifest."""
    geopackage_path = tmp_path / "review.gpkg"
    manifest_path = tmp_path / "run.yaml"
    original = "run:\n  completed_at: old\n"
    manifest_path.write_text(original, encoding="utf-8")
    with sqlite3.connect(geopackage_path) as connection:
        connection.execute(
            """
            CREATE TABLE gpkg_contents (
                table_name TEXT PRIMARY KEY,
                data_type TEXT,
                identifier TEXT,
                description TEXT,
                last_change TEXT,
                srs_id INTEGER
            )
            """
        )
        connection.execute(
            "CREATE TABLE run_metadata "
            "(section TEXT PRIMARY KEY, value_json TEXT NOT NULL)"
        )
        connection.execute(
            "INSERT INTO run_metadata (section, value_json) VALUES (?, ?)",
            ("run", json.dumps({"completed_at": "old"})),
        )

    def fail_after_partial_write(
        _manifest: object,
        stream: object,
        **_kwargs: object,
    ) -> None:
        stream.write("partial")
        raise OSError("simulated serialization failure")

    monkeypatch.setattr(
        "salabret_pipeline.gis_outputs.metadata.yaml.safe_dump",
        fail_after_partial_write,
    )

    with pytest.raises(OSError, match="simulated serialization failure"):
        write_run_metadata(
            geopackage_path,
            manifest_path,
            {"run": {"completed_at": "new"}},
        )

    assert manifest_path.read_text(encoding="utf-8") == original
    assert not list(tmp_path.glob(".run.yaml.*.tmp"))
    with sqlite3.connect(geopackage_path) as connection:
        persisted = connection.execute(
            "SELECT value_json FROM run_metadata WHERE section = 'run'"
        ).fetchone()
    assert persisted is not None
    assert json.loads(persisted[0]) == {"completed_at": "old"}


def test_outputs_retain_multiple_masks_without_seed_priority(
    tmp_path: Path,
) -> None:
    """Every accepted installation candidate gets GIS and review records."""
    seed = Seed("seed-000001", 1, Point(5, 5))
    sample = PreparedSample(
        seed=seed,
        context_path=tmp_path / "context.tif",
        context_geometry=box(0, 0, 10, 10),
        buildings=(),
        chips=(),
        parcel=Parcel(
            "parcel-1",
            box(0, 0, 10, 10),
            True,
            {"attribution": "Dirección General del Catastro", "license": "CC-BY-4.0"},
        ),
        seeds=(seed, Seed("seed-000002", 2, Point(6, 5))),
        analysis_id="parcel-case",
        grouping_type="parcel",
        grouping_id="parcel-1",
        spatial_context=(
            SpatialContextFeature(
                context_id="municipality-1",
                geometry=box(0, 0, 10, 10),
                source_name="Municipis",
                spatial_predicate="intersects",
                matching_seed_ids=("seed-000001", "seed-000002"),
                properties={
                    "label": "Vila-seca",
                    "sample_id": "untrusted-source-value",
                },
            ),
        ),
    )
    geometries = (
        box(1, 1, 2, 2),
        box(2.5, 1, 3.5, 2),
        box(7, 7, 8, 8),
    )
    validation = Detection(
        detection_id="owlv2-validation-1",
        sample_id=sample.sample_id,
        chip_id="chip-1",
        building_id="context-grid",
        model="owlv2_crop",
        label="solar panel array",
        score=0.08,
        bbox_px=(0, 0, 4, 4),
        geometry=geometries[0],
        image_width=10,
        image_height=10,
        appearance={
            "validation_group": "group-001",
            "validation_source_detection_id": "solarseg-proposal-1",
            "validation_accepted": False,
            "validation_positive_label": None,
            "validation_negative_label": "building shadow",
            "validation_positive_score": 0.08,
        },
    )
    second_validation = Detection(
        detection_id="groundingdino-validation-1",
        sample_id=sample.sample_id,
        chip_id="groundingdino-crop-1",
        building_id="context-grid",
        model="groundingdino_crop",
        label="solar panel array",
        score=0.07,
        bbox_px=(0, 0, 4, 4),
        geometry=geometries[0],
        image_width=10,
        image_height=10,
        appearance={
            "validation_group": "group-001",
            "validation_source_detection_id": "solarseg-proposal-1",
            "validation_accepted": False,
            "validation_positive_label": None,
            "validation_negative_label": "building shadow",
            "validation_positive_score": 0.07,
            "crop_bounds": [0.0, 0.0, 10.0, 10.0],
            "crop_profile": {"padding_m": 16.0},
        },
    )
    proposal = Detection(
        detection_id="solarseg-proposal-1",
        sample_id=sample.sample_id,
        chip_id="chip-1",
        building_id="context-grid",
        model="solarseg",
        label="solar panel",
        score=0.91,
        bbox_px=(0, 0, 4, 4),
        geometry=geometries[0],
        image_width=10,
        image_height=10,
        appearance={"nms_kept": True},
        native_geometry=geometries[0].buffer(-0.05),
    )
    suppressed_proposal = Detection(
        detection_id="solarseg-proposal-suppressed",
        sample_id=sample.sample_id,
        chip_id="chip-1",
        building_id="context-grid",
        model="solarseg",
        label="solar panel",
        score=0.75,
        bbox_px=(0, 0, 4, 4),
        geometry=geometries[0],
        image_width=10,
        image_height=10,
        appearance={"nms_kept": False},
        native_geometry=geometries[0].buffer(-0.1),
    )
    low_proposal = Detection(
        detection_id="solarseg-low-proposal",
        sample_id=sample.sample_id,
        chip_id="solarseg-chip-2",
        building_id="context-grid",
        model="solarseg",
        label="solar panel",
        score=0.2,
        bbox_px=(0, 0, 4, 4),
        geometry=box(8, 1, 9, 2),
        image_width=10,
        image_height=10,
        appearance={"clear_proposal_score": 0.9},
        native_geometry=box(8, 1, 9, 2),
    )
    specialized_support = Detection(
        detection_id="agademer-support-1",
        sample_id=sample.sample_id,
        chip_id="agademer-chip-1",
        building_id="context-grid",
        model="agademer",
        label="solar panel",
        score=0.8,
        bbox_px=(0, 0, 4, 4),
        geometry=box(8, 1, 9, 2),
        image_width=10,
        image_height=10,
        appearance={"clear_proposal_score": 0.9},
    )
    consensuses = [
        Consensus(
            consensus_id=f"consensus-{index}",
            sample_id=sample.sample_id,
            chip_id="chip-1",
            building_id="context-grid",
            detection_ids=("solarseg-proposal-1", "owlv2-validation-1"),
            models=("owlv2_crop", "solarseg"),
            bbox_px=(0, 0, 4, 4),
            geometry=geometry,
            mean_iou=0.8,
            max_iom=1.0,
            is_consensus=True,
            prompt_detection_id="solarseg-proposal-1",
        )
        for index, geometry in enumerate(geometries, start=1)
    ]
    masks = group_segmentations(
        [
            Segmentation(
                mask_id=f"mask-{index}",
                consensus_id=consensus.consensus_id,
                sample_id=sample.sample_id,
                chip_id="chip-1",
                building_id="context-grid",
                geometry=consensus.geometry,
                area_m2=1.0,
            )
            for index, consensus in enumerate(consensuses, start=1)
        ],
        max_gap_m=1.0,
    )
    consensuses.append(
        Consensus(
            consensus_id="consensus-specialized-support",
            sample_id=sample.sample_id,
            chip_id="solarseg-chip-2",
            building_id="context-grid",
            detection_ids=("solarseg-low-proposal", "agademer-support-1"),
            models=("agademer", "solarseg"),
            bbox_px=(0, 0, 4, 4),
            geometry=low_proposal.geometry,
            mean_iou=1.0,
            max_iom=1.0,
            is_consensus=True,
            prompt_detection_id="solarseg-low-proposal",
        )
    )

    geopackage_path = write_project_outputs(
        tmp_path / "run",
        crs="EPSG:25831",
        samples=[sample],
        detections=[
            proposal,
            suppressed_proposal,
            validation,
            second_validation,
            low_proposal,
            specialized_support,
        ],
        consensuses=consensuses,
        segmentations=masks,
        deduplicated_masks=deduplicate_segmentations(
            masks,
            crs="EPSG:25831",
        ),
        installations=consolidate_segmentations(
            masks,
            crs="EPSG:25831",
        ),
        manifest={},
        proposal_models=("solarseg", "agademer"),
    )

    assert geopackage_path.name == "review.gpkg"

    canonical_mask_collection = json.loads(
        (tmp_path / "run" / "masks.geojson").read_text(encoding="utf-8")
    )
    assert len(canonical_mask_collection["features"]) == 3
    assert all(
        feature["properties"]["source_seed_ids"]
        == "seed-000001,seed-000002"
        for feature in canonical_mask_collection["features"]
    )
    assert all(
        feature["properties"]["source_fids"] == "1,2"
        for feature in canonical_mask_collection["features"]
    )
    assert not (tmp_path / "run" / "sam2_masks.geojson").exists()
    assert all(
        feature["properties"]["segmenter"] == "sam2"
        for feature in canonical_mask_collection["features"]
    )
    assert all(
        feature["properties"]["source_models"] == "owlv2_crop,solarseg"
        for feature in canonical_mask_collection["features"]
    )
    assert all(
        feature["properties"]["automatic_accepted"] is True
        for feature in canonical_mask_collection["features"]
    )
    assert all(
        feature["properties"]["prompt_model"] == "solarseg"
        and feature["properties"]["validator_rejected"] is True
        and feature["properties"]["validator_negative_labels"]
        == "building shadow"
        for feature in canonical_mask_collection["features"]
    )
    assert all(
        "seed_priority_rank" not in feature["properties"]
        for feature in canonical_mask_collection["features"]
    )
    detection_collection = json.loads(
        (tmp_path / "run" / "detections.geojson").read_text(encoding="utf-8")
    )
    detection_properties = next(
        feature["properties"]
        for feature in detection_collection["features"]
        if feature["properties"]["model"] == "owlv2_crop"
    )
    assert detection_properties["appearance_validation_group"] == "group-001"
    assert detection_properties["appearance_validation_positive_label"] is None
    assert (
        detection_properties["appearance_validation_negative_label"]
        == "building shadow"
    )
    grounding_properties = next(
        feature["properties"]
        for feature in detection_collection["features"]
        if feature["properties"]["model"] == "groundingdino_crop"
    )
    assert json.loads(grounding_properties["appearance_crop_bounds"]) == [
        0.0,
        0.0,
        10.0,
        10.0,
    ]
    assert json.loads(grounding_properties["appearance_crop_profile"]) == {
        "padding_m": 16.0
    }
    proposal_masks = json.loads(
        (tmp_path / "run" / "proposal_masks.geojson").read_text(
            encoding="utf-8"
        )
    )
    proposal_statuses = {
        feature["properties"]["detection_id"]: feature["properties"]
        for feature in proposal_masks["features"]
    }
    assert proposal_statuses["solarseg-proposal-1"]["validation_status"] == (
        "rejected"
    )
    assert proposal_statuses["solarseg-proposal-1"]["validation_models"] == (
        "groundingdino_crop,owlv2_crop"
    )
    assert len(
        json.loads(
            proposal_statuses["solarseg-proposal-1"]["validation_results"]
        )
    ) == 2
    assert (
        proposal_statuses["solarseg-proposal-1"]["automatic_consensus_grade"]
        == "orange"
    )
    assert proposal_statuses["solarseg-proposal-1"]["automatic_accepted"]
    assert (
        proposal_statuses["solarseg-proposal-1"]["automatic_acceptance_rule"]
        == "clear_proposal"
    )
    assert not proposal_statuses["solarseg-proposal-suppressed"]["nms_kept"]
    assert (
        proposal_statuses["solarseg-proposal-suppressed"]["validation_status"]
        == "not_evaluated"
    )
    assert (
        proposal_statuses["solarseg-proposal-suppressed"][
            "automatic_consensus_grade"
        ]
        == "orange"
    )
    assert proposal_statuses["solarseg-low-proposal"]["automatic_accepted"]
    assert (
        proposal_statuses["solarseg-low-proposal"]["automatic_consensus_grade"]
        == "green"
    )
    assert (
        proposal_statuses["solarseg-low-proposal"]["automatic_acceptance_rule"]
        == "specialized_model_support"
    )
    assert not proposal_statuses["agademer-support-1"]["automatic_accepted"]

    assert not (tmp_path / "run" / "review.csv").exists()
    installation_collection = json.loads(
        (tmp_path / "run" / "installations.geojson").read_text(
            encoding="utf-8"
        )
    )
    assert len(installation_collection["features"]) == 2
    assert all(
        feature["properties"]["segmenters"] == "sam2"
        for feature in installation_collection["features"]
    )
    assert all(
        feature["properties"]["source_fids"] == "1,2"
        for feature in installation_collection["features"]
    )

    import fiona

    assert {
        "origins",
        "cadastral_parcels",
        "spatial_context",
        "roi_bounds",
        "detections",
        "proposal_masks",
        "consensus",
        "masks",
        "installations",
        "review_items",
        "review_history",
        "run_metadata",
    }.issubset(fiona.listlayers(geopackage_path))
    with fiona.open(geopackage_path, layer="roi_bounds") as regions:
        assert len(regions) == 1
        assert regions.bounds == sample.context_geometry.bounds
    parcel_collection = json.loads(
        (tmp_path / "run" / "parcels.geojson").read_text(encoding="utf-8")
    )
    assert parcel_collection["features"][0]["properties"]["parcel_id"] == "parcel-1"
    context_collection = json.loads(
        (tmp_path / "run" / "context.geojson").read_text(encoding="utf-8")
    )
    assert context_collection["features"][0]["properties"] == {
        "label": "Vila-seca",
        "sample_id": "parcel-case",
        "context_id": "municipality-1",
        "source_name": "Municipis",
        "spatial_predicate": "intersects",
        "matching_seed_ids": ["seed-000001", "seed-000002"],
        "source_seed_ids": "seed-000001,seed-000002",
        "source_fids": "1,2",
    }
    origins = json.loads(
        (tmp_path / "run" / "origins.geojson").read_text(encoding="utf-8")
    )
    assert {
        feature["properties"]["source_seed_id"]
        for feature in origins["features"]
    } == {"seed-000001", "seed-000002"}
    with sqlite3.connect(geopackage_path) as connection:
        model_metadata = connection.execute(
            "SELECT value_json FROM run_metadata WHERE section = 'outputs'"
        ).fetchone()
    assert model_metadata is not None
    from salabret_review import GeoPackageReviewRepository

    repository = GeoPackageReviewRepository(geopackage_path)
    assert [item.collection_id for item in repository.list_collections()] == [
        "masks",
        "proposals",
    ]
    assert repository.get_collection("masks").purpose == "mask_output"
    assert repository.get_collection("proposals").purpose == "proposal_triage"
    review_items = repository.list_items("masks")
    assert len(review_items) == 3
    assert all(item.geometry.geom_type == "Polygon" for item in review_items)
    assert sum(item.geometry.area for item in review_items) == 3.0
    assert {tuple(item.properties["source_mask_ids"]) for item in review_items} == {
        ("mask-1",),
        ("mask-2",),
        ("mask-3",),
    }
    assert all(item.review_state == "pending" for item in review_items)
    assert all(item.properties["source_fids"] == [1, 2] for item in review_items)
    assert all(
        item.properties["automatic_consensus_grade"] == "orange"
        for item in review_items
    )
    assert all(
        item.properties["source_consensus_grades"] == ["orange"]
        and item.properties["validator_rejected_count"] == 2
        and item.properties["validator_negative_labels"] == ["building shadow"]
        and item.properties["automatic_review_grade"] == "orange"
        and item.properties["automatic_segmentation_quality_grade"] == "orange"
        and item.properties["segmentation_quality_flags"]
        == ["low_prompt_overlap"]
        for item in review_items
    )
    assert all(
        item.properties["representative_prompt_model"] == "solarseg"
        and item.properties["representative_segmenter"] == "sam2"
        and item.properties["proposal_models"] == ["solarseg"]
        and item.properties["validator_models"]
        == ["groundingdino_crop", "owlv2_crop"]
        for item in review_items
    )
    for item in review_items:
        contributions = {
            contribution["model"]: contribution
            for contribution in item.properties["model_contributions"]
        }
        assert contributions["solarseg"]["roles"] == [
            "representative_geometry",
            "proposal",
        ]
        assert contributions["solarseg"]["maximum_score"] == 0.91
        assert contributions["owlv2_crop"]["validator_rejected_count"] == 1
        assert (
            contributions["groundingdino_crop"]["validator_rejected_count"]
            == 1
        )
    proposal_items = repository.list_items("proposals")
    assert {item.item_id for item in proposal_items} == {
        "agademer-support-1",
        "solarseg-low-proposal",
        "solarseg-proposal-suppressed",
        "solarseg-proposal-1",
    }
    assert {
        item.properties["automatic_consensus_grade"] for item in proposal_items
    } == {"green", "orange"}
    with fiona.open(geopackage_path, layer="review_items") as reviewed:
        assert {feature["properties"]["collection_id"] for feature in reviewed} == {
            "masks",
            "proposals",
        }


def test_review_masks_keep_overlapping_representatives_separate(
    tmp_path: Path,
) -> None:
    """Manual review does not fuse distinct masks before human decisions."""
    sample = PreparedSample(
        seed=Seed("seed-000001", 1, Point(2, 2)),
        context_path=tmp_path / "context.tif",
        context_geometry=box(0, 0, 12, 12),
        buildings=(),
        chips=(),
    )
    masks = [
        Segmentation(
            mask_id="mask-a",
            consensus_id="consensus-a",
            sample_id=sample.seed.sample_id,
            chip_id="chip-a",
            building_id="context-grid",
            geometry=box(0, 0, 4, 4),
            area_m2=16.0,
        ),
        Segmentation(
            mask_id="mask-b",
            consensus_id="consensus-b",
            sample_id=sample.seed.sample_id,
            chip_id="chip-b",
            building_id="context-grid",
            geometry=box(2, 0, 6, 4),
            area_m2=16.0,
        ),
        Segmentation(
            mask_id="mask-c",
            consensus_id="consensus-c",
            sample_id=sample.seed.sample_id,
            chip_id="chip-c",
            building_id="context-grid",
            geometry=box(7, 0, 9, 2),
            area_m2=4.0,
        ),
    ]

    workspace = write_project_outputs(
        tmp_path / "run",
        crs="EPSG:25831",
        samples=[sample],
        detections=[],
        consensuses=[],
        segmentations=masks,
        deduplicated_masks=deduplicate_segmentations(
            masks,
            crs="EPSG:25831",
        ),
        installations=consolidate_segmentations(masks, crs="EPSG:25831"),
        manifest={},
        proposal_models=(),
    )

    raw_masks = json.loads(
        (tmp_path / "run" / "masks.geojson").read_text(encoding="utf-8")
    )
    assert len(raw_masks["features"]) == 3
    from salabret_review import GeoPackageReviewRepository, overlap_report

    review_masks = GeoPackageReviewRepository(workspace).list_items("masks")
    assert len(review_masks) == 3
    assert sum(item.properties["area_m2"] for item in review_masks) == 36.0
    assert not overlap_report(review_masks).is_valid
    assert {tuple(item.properties["source_mask_ids"]) for item in review_masks} == {
        ("mask-a",),
        ("mask-b",),
        ("mask-c",),
    }
    assert {
        item.properties["normalization_method"] for item in review_masks
    } == {"deduplicated_representative_explode"}


def test_outputs_keep_zero_shot_as_specialized_proposal_evidence(
    tmp_path: Path,
) -> None:
    """Zero-shot evidence is linked but never becomes a proposal or mask."""
    sample = PreparedSample(
        seed=Seed("seed-000001", 1, Point(2, 2)),
        context_path=tmp_path / "context.tif",
        context_geometry=box(0, 0, 10, 10),
        buildings=(),
        chips=(),
    )
    proposal = Detection(
        detection_id="solarseg-source-1",
        sample_id=sample.sample_id,
        chip_id="solarseg-chip-1",
        building_id="context-grid",
        model="solarseg",
        label="photovoltaic panel",
        score=0.82,
        bbox_px=(1, 1, 5, 5),
        geometry=box(1, 1, 5, 5),
        image_width=10,
        image_height=10,
        appearance={
            "nms_kept": True,
            "clear_proposal_score": 0.7,
        },
    )
    evidence = Detection(
        detection_id="owlv2-solarseg-source-1",
        sample_id=sample.sample_id,
        chip_id="solarseg-chip-1",
        building_id="context-grid",
        model="owlv2",
        label="solar panel array",
        score=0.42,
        bbox_px=(1, 1, 5, 5),
        geometry=box(1, 1, 5, 5),
        image_width=10,
        image_height=10,
        appearance={
            "validation_source_detection_id": "solarseg-source-1",
            "validation_accepted": True,
            "validation_positive_label": "solar panel array",
            "validation_positive_score": 0.42,
            "validation_negative_label": "roof shadow",
            "validation_negative_score": 0.11,
        },
    )
    consensus = Consensus(
        consensus_id="solarseg-consensus-1",
        sample_id=sample.sample_id,
        chip_id=proposal.chip_id,
        building_id="context-grid",
        detection_ids=(proposal.detection_id, evidence.detection_id),
        models=("owlv2", "solarseg"),
        bbox_px=proposal.bbox_px,
        geometry=proposal.geometry,
        mean_iou=1,
        max_iom=1,
        is_consensus=True,
        automatic_accepted=True,
        prompt_strategy="proposal_detection",
        prompt_detection_id=proposal.detection_id,
    )
    mask = Segmentation(
        mask_id=f"{consensus.consensus_id}-sam2",
        consensus_id=consensus.consensus_id,
        sample_id=sample.sample_id,
        chip_id=proposal.chip_id,
        building_id="context-grid",
        geometry=box(1.2, 1.2, 4.8, 4.8),
        area_m2=12.96,
        segmenter="sam2",
        proposal_model="solarseg",
    )

    write_project_outputs(
        tmp_path / "zero-shot-run",
        crs="EPSG:25831",
        samples=[sample],
        detections=[proposal, evidence],
        consensuses=[consensus],
        segmentations=[mask],
        deduplicated_masks=deduplicate_segmentations(
            [mask],
            crs="EPSG:25831",
        ),
        installations=consolidate_segmentations(
            [mask],
            crs="EPSG:25831",
        ),
        manifest={},
        proposal_models=("solarseg",),
    )

    proposals = json.loads(
        (tmp_path / "zero-shot-run" / "proposal_masks.geojson").read_text(
            encoding="utf-8"
        )
    )["features"]
    assert [item["properties"]["detection_id"] for item in proposals] == [
        proposal.detection_id
    ]
    proposal_properties = proposals[0]["properties"]
    assert proposal_properties["candidate_kind"] == "specialized_proposal"
    assert proposal_properties["validation_status"] == "accepted"
    assert proposal_properties["automatic_consensus_grade"] == "green"
    assert proposal_properties["validation_models"] == "owlv2"
    detections = json.loads(
        (tmp_path / "zero-shot-run" / "detections.geojson").read_text(
            encoding="utf-8"
        )
    )["features"]
    assert {
        item["properties"]["detection_id"]: item["properties"][
            "detection_kind"
        ]
        for item in detections
    } == {
        evidence.detection_id: "validator_evidence",
        proposal.detection_id: "specialized_proposal",
    }
    mask_properties = json.loads(
        (tmp_path / "zero-shot-run" / "masks.geojson").read_text(
            encoding="utf-8"
        )
    )["features"][0]["properties"]
    assert mask_properties["prompt_kind"] == "specialized_proposal"
    assert mask_properties["prompt_model"] == "solarseg"
    assert mask_properties["proposal_model"] == "solarseg"
    assert mask_properties["validator_accepted"] is True
    assert set(mask_properties["source_detection_ids"].split(",")) == {
        proposal.detection_id,
        evidence.detection_id,
    }
