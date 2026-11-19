"""Tests for neutral mask ingestion and spatial normalization."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from shapely.geometry import MultiPolygon, box

from salabret_masks import (
    DuplicateConfig,
    MaskRecord,
    deduplicate_masks,
    group_installations,
    load_masks,
    write_geojson,
    write_geopackage,
)


def _record(
    identifier: str,
    bounds: tuple[float, float, float, float],
    *,
    seed: str,
    score: float | None = None,
) -> MaskRecord:
    """Build one concise projected test record."""
    return MaskRecord(
        record_id=identifier,
        geometry=box(*bounds),
        crs="EPSG:25831",
        source=f"source-{seed}",
        source_feature_id=identifier,
        seed_id=seed,
        score=score,
        properties={"source_value": identifier},
    )


def test_geojson_ingestion_requires_explicit_crs_and_maps_attributes(
    tmp_path: Path,
) -> None:
    """GeoJSON cannot silently rely on a driver's assumed CRS."""
    path = tmp_path / "masks.geojson"
    path.write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "id": "driver-id",
                        "geometry": {
                            "type": "Polygon",
                            "coordinates": [
                                [
                                    [1.0, 41.0],
                                    [1.001, 41.0],
                                    [1.001, 41.001],
                                    [1.0, 41.0],
                                ]
                            ],
                        },
                        "properties": {
                            "mask_key": "source-mask-7",
                            "seed": "seed-2",
                            "confidence": 0.91,
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="Invalid or missing CRS"):
        load_masks(path)

    records = load_masks(
        path,
        source_crs="EPSG:4326",
        target_crs="EPSG:25831",
        source_name="source-a",
        id_property="mask_key",
        seed_property="seed",
        score_property="confidence",
    )

    assert len(records) == 1
    assert records[0].crs == "EPSG:25831"
    assert records[0].source_feature_id == "source-mask-7"
    assert records[0].seed_id == "seed-2"
    assert records[0].score == 0.91
    assert records[0].geometry.bounds[0] > 300_000


def test_duplicate_clustering_is_global_deterministic_and_keeps_lineage() -> None:
    """Masks from separate seeds participate in one global STRtree cluster."""
    lower_score = _record("mask-b", (0, 0, 10, 10), seed="one", score=0.7)
    representative = _record("mask-a", (0.5, 0, 10.5, 10), seed="two", score=0.9)
    separate = _record("mask-c", (30, 0, 32, 2), seed="three", score=0.99)

    forward = deduplicate_masks([lower_score, representative, separate])
    reverse = deduplicate_masks([separate, representative, lower_score])

    assert [item.mask_id for item in forward] == [item.mask_id for item in reverse]
    assert [item.member_ids for item in forward] == [
        item.member_ids for item in reverse
    ]
    duplicate = next(item for item in forward if len(item.member_ids) == 2)
    assert duplicate.representative.record_id == "mask-a"
    assert duplicate.member_ids == ("mask-a", "mask-b")
    assert {entry.seed_id for entry in duplicate.lineage} == {"one", "two"}
    assert {entry.properties["source_value"] for entry in duplicate.lineage} == {
        "mask-a",
        "mask-b",
    }
    assert len(duplicate.duplicate_links) == 1


def test_iom_containment_obeys_configurable_area_safeguard() -> None:
    """A tiny contained mask cannot merge into a broad mask by IoM alone."""
    broad = _record("broad", (0, 0, 10, 10), seed="one")
    tiny = _record("tiny", (1, 1, 2, 2), seed="two")

    protected = deduplicate_masks(
        [broad, tiny],
        config=DuplicateConfig(
            iou_threshold=0.9,
            iom_threshold=0.8,
            max_area_ratio=4,
        ),
    )
    permissive = deduplicate_masks(
        [broad, tiny],
        config=DuplicateConfig(
            iou_threshold=0.9,
            iom_threshold=0.8,
            max_area_ratio=100,
        ),
    )

    assert len(protected) == 2
    assert len(permissive) == 1


def test_touching_boundaries_are_not_duplicate_overlap() -> None:
    """Thresholds of zero still require positive shared area."""
    touching = deduplicate_masks(
        [
            _record("left", (0, 0, 1, 1), seed="one"),
            _record("right", (1, 0, 2, 1), seed="two"),
        ],
        config=DuplicateConfig(iou_threshold=0, iom_threshold=0),
    )

    assert len(touching) == 2


def test_grouping_uses_buffers_only_for_lookup() -> None:
    """Nearby parts group while output retains their exact unbuffered area."""
    left = _record("left", (0, 0, 1, 1), seed="one")
    right = _record("right", (2, 0, 3, 1), seed="two")
    far = _record("far", (10, 0, 11, 1), seed="three")

    forward = group_installations([left, right, far], max_gap=1)
    reverse = group_installations([far, right, left], max_gap=1)

    assert [item.installation_id for item in forward] == [
        item.installation_id for item in reverse
    ]
    grouped = next(item for item in forward if len(item.part_ids) == 2)
    assert grouped.part_ids == ("left", "right")
    assert grouped.geometry.area == 2.0
    assert isinstance(grouped.geometry, MultiPolygon)
    assert grouped.geometry.distance(box(1, 0, 2, 1)) == 0
    assert not grouped.geometry.covers(box(1, 0, 2, 1).centroid)


def test_exports_preserve_provenance_and_round_trip_geopackage(
    tmp_path: Path,
) -> None:
    """Both supported exports retain stable identity and lineage."""
    results = deduplicate_masks(
        [
            _record("one", (300_000, 4_500_000, 300_010, 4_500_010), seed="a"),
            _record("two", (300_001, 4_500_000, 300_011, 4_500_010), seed="b"),
        ]
    )
    geojson_path = write_geojson(results, tmp_path / "masks.geojson")
    document = json.loads(geojson_path.read_text(encoding="utf-8"))

    assert "crs" not in document
    assert len(document["features"][0]["properties"]["lineage"]) == 2
    assert document["features"][0]["geometry"]["coordinates"][0][0][0] < 10

    pytest.importorskip("fiona")
    gpkg_path = write_geopackage(results, tmp_path / "masks.gpkg")
    loaded = load_masks(
        gpkg_path,
        layer="masks",
        id_property="item_id",
        source_name="round-trip",
    )
    assert len(loaded) == 1
    assert loaded[0].crs == "EPSG:25831"
