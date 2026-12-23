"""Verify seam joins without changing nearby or original mask parts."""

from dataclasses import replace
from pathlib import Path

import fiona
from rasterio.transform import from_origin
from shapely.geometry import Point, box

from salabret_pipeline.chip_seams import stitch_chip_seams
from salabret_pipeline.outputs import write_project_outputs
from salabret_pipeline.project_test import deduplicate_segmentations
from salabret_pipeline.types import Chip, Detection, PreparedSample, Seed, Segmentation
from salabret_review import GeoPackageReviewRepository


def test_stitch_is_based_on_the_shared_view(tmp_path: Path) -> None:
    """Compare cuts in offset chips without joining unrelated nearby contours."""
    x, y = 335600, 4556800
    bounds = [(x, y, x + 80, y + 80), (x + 48, y + 5, x + 128, y + 85)]
    crops = tuple(
        Chip(
            name, "sample", "grid", tmp_path, box(*extent),
            from_origin(extent[0], extent[3], 0.25, 0.25), 320, 320, "deeppvmapper",
        )
        for name, extent in zip(("left", "right"), bounds)
    )
    sample = PreparedSample(
        Seed("sample", 1, Point(x + 40, y + 40)),
        tmp_path, box(x, y, x + 128, y + 85), (), crops,
    )

    def mask(name: str, chip: str, extent: tuple[float, float, float, float]) -> Segmentation:
        minx, miny, maxx, maxy = extent
        geometry = box(x + minx, y + miny, x + maxx, y + maxy)
        return Segmentation(
            name, name, "sample", chip, "grid", geometry, geometry.area,
            proposal_model="deeppvmapper", segmenter="deeppvmapper_native",
        )

    left = mask("first", "left", (10, 10, 80, 15))
    right = mask("second", "right", (48, 10, 120, 15))
    nearby = mask("nearby", "right", (48, 17, 112, 22))
    masks = [left, right, nearby]
    original = deduplicate_segmentations(masks, crs="EPSG:25831")
    assert len(original) == 3  # IoU over the full masks stays below the duplicate threshold.
    labels = {item.consensus_id: "panel" for item in masks}
    matching = {"edge_margin": 0.5, "pixel_area": 0.25**2, "minimum_overlap_iou": 0.8}
    stitched = stitch_chip_seams(original, [sample], labels, **matching)
    joined, untouched = stitched
    assert joined.member_ids == ("first", "second")
    assert joined.geometry.equals(left.geometry.union(right.geometry))
    assert joined.properties["chip_seam_links"][0]["shared_chip_iou"] == 1.0
    assert untouched.member_ids == ("nearby",)
    assert stitch_chip_seams(
        original, [sample], {**labels, "second": "other class"}, **matching,
    ) == original
    cross_model = deduplicate_segmentations(
        [left, replace(right, proposal_model="solarseg")], crs="EPSG:25831",
    )
    assert stitch_chip_seams(cross_model, [sample], labels, **matching) == cross_model
    alternative = mask("alternative", "right", (48, 10.25, 117, 15.25))
    ambiguous = deduplicate_segmentations(
        [left, right, alternative], crs="EPSG:25831",
        config={"duplicates": {"iou_threshold": 1.0, "iom_threshold": 1.0}},
    )
    assert len(ambiguous) == 3
    assert stitch_chip_seams(
        ambiguous, [sample], {**labels, "alternative": "panel"}, **matching,
    ) == ambiguous

    workspace = write_project_outputs(
        tmp_path / "run", crs="EPSG:25831", samples=[sample], detections=[],
        consensuses=[], segmentations=masks, deduplicated_masks=stitched,
        manifest={}, proposal_models=("deeppvmapper",),
    )
    with fiona.open(workspace, layer="masks") as raw_masks:
        assert len(raw_masks) == 3
    items = GeoPackageReviewRepository(workspace).list_items("masks")
    assert len(items) == 2
    item = next(item for item in items if item.properties.get("chip_seam_links"))
    assert item.geometry.equals(joined.geometry)
    assert item.properties["source_mask_ids"] == ["first", "second"]
    assert item.properties["source_chip_refs"] == ["sample:left", "sample:right"]
    assert item.properties["duplicate_count"] == 0
    assert item.properties["normalization_method"] == "chip_seam_union"

    full = mask("full", "left", (10, 27, 54, 32))
    clipped = mask("clipped", "right", (48, 27, 54, 32))
    broad = mask("broad", "left", (10, 36, 55, 61))
    different = mask("different", "right", (48, 38, 55, 43))
    masks = [full, clipped, broad, different]
    original = deduplicate_segmentations(masks, crs="EPSG:25831")
    assert len(original) == 4  # Both contained masks are too small for ordinary deduplication.
    stitched = stitch_chip_seams(
        original, [sample], {item.consensus_id: "panel" for item in masks}, **matching,
    )
    assert {item.member_ids for item in stitched} == {
        ("clipped", "full"), ("broad",), ("different",),
    }
    joined = next(item for item in stitched if item.properties.get("chip_seam_links"))
    assert joined.geometry.equals(full.geometry)
    link, = joined.properties["chip_seam_links"]
    assert link["method"] == "clipped_duplicate"
    assert link["visible_chip_iou"] == 1.0


def test_suppressed_native_continuation_keeps_original_proposal(tmp_path: Path) -> None:
    """Keep only an unambiguous extension using recorded native geometry."""
    x, y = 335600, 4556800
    chips = tuple(
        Chip(
            name, "sample", "grid", tmp_path, box(x + offset, y, x + offset + 80, y + 80),
            from_origin(x + offset, y + 80, 0.25, 0.25), 320, 320, "deeppvmapper",
        )
        for name, offset in (("left", 0), ("right", 48))
    )
    sample = PreparedSample(
        Seed("sample", 1, Point(x + 40, y + 40)), tmp_path,
        box(x, y, x + 128, y + 80), (), chips,
    )
    left = box(x + 42, y + 10, x + 80, y + 15)
    right = box(x + 48, y + 10, x + 94, y + 15)
    segmentation = Segmentation(
        "first", "first", "sample", "left", "grid", left, left.area,
        proposal_model="deeppvmapper", segmenter="deeppvmapper_native",
    )
    proposal = Detection(
        "suppressed", "sample", "right", "grid", "deeppvmapper", "panel", 0.9,
        (0, 260, 184, 280), right, 320, 320, transform=chips[1].transform,
        native_geometry=right, appearance={"nms_kept": False},
    )
    original = deduplicate_segmentations([segmentation], crs="EPSG:25831")
    matching = {"edge_margin": 0.5, "pixel_area": 0.25**2, "minimum_overlap_iou": 0.8}
    for ineligible in (
        [replace(proposal, native_geometry=None)],
        [replace(proposal, label="other class")],
        [proposal, replace(proposal, detection_id="alternative")],
    ):
        assert stitch_chip_seams(
            original, [sample], {"first": "panel"}, detections=ineligible, **matching,
        ) == original
    result = stitch_chip_seams(
        original, [sample], {"first": "panel"}, detections=[proposal], **matching,
    )
    assert len(result) == 1
    assert result[0].geometry.equals(left.union(right))
    assert result[0].member_ids == ("first",)
    assert result[0].lineage[-1].record_id == "suppressed"

    workspace = write_project_outputs(
        tmp_path / "run", crs="EPSG:25831", samples=[sample], detections=[proposal],
        consensuses=[], segmentations=[segmentation], deduplicated_masks=result,
        manifest={}, proposal_models=("deeppvmapper",),
    )
    with fiona.open(workspace, layer="proposal_masks") as proposals:
        stored, = list(proposals)
        assert stored.properties["automatic_acceptance_rule"] == "nms_suppressed"
    item, = GeoPackageReviewRepository(workspace).list_items("masks")
    assert item.properties["source_detection_ids"] == ["suppressed"]
    assert item.properties["source_chip_refs"] == ["sample:left", "sample:right"]
    assert item.properties["source_mask_ids"] == ["first"]
    assert item.properties["duplicate_count"] == 0
    assert item.properties["normalization_method"] == "chip_seam_union"
