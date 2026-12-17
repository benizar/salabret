"""Tests for seed selection."""

from pathlib import Path
import fiona
import pytest
from pyproj import Transformer
from shapely.geometry import Point, mapping
from salabret_pipeline.region import SelectionRegion
from salabret_pipeline.preparation import (
    load_seed_candidates,
    maximin_select,
    select_seeds,
    stratified_random_select,
)
from salabret_pipeline.types import Seed


def _seeds() -> list[Seed]:
    coordinates = [(0, 0), (10, 0), (0, 10), (10, 10), (5, 5)]
    return [
        Seed(sample_id=f"seed-{index}", source_fid=index, point=Point(*coordinate))
        for index, coordinate in enumerate(coordinates, start=1)
    ]


def test_maximin_selection_is_deterministic_and_nested() -> None:
    """Increasing the sample count must retain the earlier smoke sequence."""
    first_three = maximin_select(_seeds(), 3)
    first_four = maximin_select(_seeds(), 4)
    assert [seed.source_fid for seed in first_three] == [5, 1, 2]
    assert first_four[:3] == first_three


def test_explicit_fids_preserve_requested_order() -> None:
    """Configured smoke FIDs override the spatial sampling algorithm."""
    selected = select_seeds(_seeds(), count=2, source_fids=[4, 2, 1])
    assert [seed.source_fid for seed in selected] == [4, 2]


def test_seeded_random_selection_is_reproducible() -> None:
    """Repository-scale random samples must be stable for a recorded seed."""
    first = select_seeds(
        _seeds(),
        count=3,
        strategy="random",
        random_seed=17,
    )
    repeated = select_seeds(
        _seeds(),
        count=3,
        strategy="random",
        random_seed=17,
    )
    different = select_seeds(
        _seeds(),
        count=3,
        strategy="random",
        random_seed=18,
    )

    assert first == repeated
    assert first != different
    assert first[:2] == select_seeds(
        _seeds(),
        count=2,
        strategy="random",
        random_seed=17,
    )
    assert select_seeds(_seeds(), count=None) == _seeds()


def test_stratified_random_selection_is_balanced_nested_and_reproducible() -> None:
    """A total quota is distributed round-robin across source categories."""
    candidates = [
        Seed(
            f"seed-{index}",
            index,
            Point(index, 0),
            selection_stratum=stratum,
        )
        for index, stratum in enumerate(
            ["A", "A", "A", "A", "B", "B", "B", "C"],
            start=1,
        )
    ]

    first_five = stratified_random_select(candidates, 5, 12)
    first_seven = stratified_random_select(candidates, 7, 12)
    counts = {
        value: sum(seed.selection_stratum == value for seed in first_five)
        for value in ("A", "B", "C")
    }

    assert first_seven[:5] == first_five
    assert counts == {"A": 2, "B": 2, "C": 1}
    assert len({seed.source_fid for seed in first_seven}) == 7
    assert first_five == select_seeds(
        candidates,
        count=5,
        strategy="random",
        random_seed=12,
        stratify_by="municipality",
    )


def test_seed_loader_retains_the_selected_stratification_attribute(
    tmp_path: Path,
) -> None:
    """Only the requested source attribute is carried into seed selection."""
    source_path = tmp_path / "seeds.geojson"
    schema = {
        "geometry": "Point",
        "properties": {"municipality": "str"},
    }
    with fiona.open(
        source_path,
        "w",
        driver="GeoJSON",
        schema=schema,
        crs="EPSG:25831",
    ) as sink:
        sink.write(
            {
                "geometry": mapping(Point(1, 2)),
                "properties": {"municipality": "Vila-seca"},
            }
        )

    seeds = load_seed_candidates(
        source_path,
        "seeds",
        source_crs="EPSG:25831",
        target_crs="EPSG:25831",
        stratify_by="municipality",
    )

    assert seeds[0].selection_stratum == "Vila-seca"
    with pytest.raises(ValueError, match="stratification attribute not found"):
        load_seed_candidates(
            source_path,
            "seeds",
            source_crs="EPSG:25831",
            target_crs="EPSG:25831",
            stratify_by="missing",
        )


def test_region_precedes_all_sampling_in_its_own_crs(tmp_path: Path) -> None:
    """Both edges count; attribute, explicit and random subsets use only eligible FIDs."""
    path = tmp_path / 'points.gpkg'
    with fiona.open(path, 'w', driver='GPKG', layer='points', crs='EPSG:4326',
                    schema={'geometry': 'Point', 'properties': {'keep': 'int'}}) as dst:
        for i, x in enumerate([0, 1, 1.5, 1.7, 2, 2.5]):
            dst.write({'geometry': mapping(Point(x, 41)), 'properties': {'keep': int(i != 2)}})

    kwargs = dict(source_crs='EPSG:4326', target_crs='EPSG:25831', attribute_filters={'keep': 1})
    native = SelectionRegion('epsg:4326', (1, 40, 2, 41))
    candidates = load_seed_candidates(path, 'points', **kwargs, region=native)
    assert [s.source_fid for s in select_seeds(candidates, count=None)] == [2, 4, 5]
    transform = Transformer.from_crs('EPSG:4326', 'EPSG:3857', always_xy=True)
    bounds = (*transform.transform(1, 40), *transform.transform(2, 41))
    projected = load_seed_candidates(path, 'points', **kwargs, region=SelectionRegion('EPSG:3857', bounds))
    assert projected == candidates
    assert select_seeds(projected, count=2, strategy='random', random_seed=42) == select_seeds(
        candidates, count=2, strategy='random', random_seed=42)
    assert len(select_seeds(candidates, count=99)) == 3
    with pytest.raises(ValueError, match=r'FIDs.*\[6\]'):
        select_seeds(candidates, count=None, source_fids=[5, 6])


def test_configured_smoke_can_be_extended_by_nested_maximin() -> None:
    """A larger project keeps baseline FIDs before adding dispersed cases."""
    first_four = select_seeds(
        _seeds(),
        count=4,
        source_fids=[4, 2],
        fill_requested=True,
    )
    first_five = select_seeds(
        _seeds(),
        count=5,
        source_fids=[4, 2],
        fill_requested=True,
    )

    assert [seed.source_fid for seed in first_four[:2]] == [4, 2]
    assert first_five[:4] == first_four


def test_seed_reliability_is_loaded_only_from_an_explicit_attribute(
    tmp_path: Path,
) -> None:
    """Optional priority may use a normalized, explicitly named source field."""
    source_path = tmp_path / "seeds.gpkg"
    schema = {
        "geometry": "Point",
        "properties": {"confidence": "float"},
    }
    with fiona.open(
        source_path,
        "w",
        driver="GPKG",
        layer="seeds",
        schema=schema,
        crs="EPSG:25831",
    ) as destination:
        destination.write(
            {
                "geometry": mapping(Point(1, 2)),
                "properties": {"confidence": 0.75},
            }
        )

    neutral = load_seed_candidates(
        source_path,
        "seeds",
        source_crs="EPSG:25831",
        target_crs="EPSG:25831",
    )
    prioritized = load_seed_candidates(
        source_path,
        "seeds",
        source_crs="EPSG:25831",
        target_crs="EPSG:25831",
        reliability_attribute="confidence",
    )

    assert neutral[0].priority_reliability is None
    assert prioritized[0].priority_reliability == 0.75


def test_seed_attribute_filter_is_applied_before_selection(tmp_path: Path) -> None:
    """A project may constrain the seed source by an explicit source field."""
    source_path = tmp_path / "municipalities.gpkg"
    schema = {
        "geometry": "Point",
        "properties": {"municipality": "str", "muni_code": "int"},
    }
    with fiona.open(
        source_path,
        "w",
        driver="GPKG",
        layer="seeds",
        schema=schema,
        crs="EPSG:25831",
    ) as destination:
        destination.writerecords(
            [
                {
                    "geometry": mapping(Point(1, 2)),
                    "properties": {
                        "municipality": "Vila-seca",
                        "muni_code": 431711,
                    },
                },
                {
                    "geometry": mapping(Point(3, 4)),
                    "properties": {
                        "municipality": "Tarragona",
                        "muni_code": 431482,
                    },
                },
                {
                    "geometry": mapping(Point(1, 2)),
                    "properties": {
                        "municipality": "Vila-seca",
                        "muni_code": 431711,
                    },
                },
            ]
        )

    diagnostics: dict[str, object] = {}
    candidates = load_seed_candidates(
        source_path,
        "seeds",
        source_crs="EPSG:25831",
        target_crs="EPSG:25831",
        attribute_filters={"municipality": "Vila-seca"},
        diagnostics=diagnostics,
    )

    assert len(candidates) == 2
    assert candidates[0].point.equals(Point(1, 2))
    assert diagnostics == {
        "filtered_feature_count": 2,
        "valid_geometry_count": 2,
        "geometry_duplicate_groups": [
            {
                "source_fids": [1, 3],
            }
        ],
    }
    with pytest.raises(ValueError, match="not found"):
        load_seed_candidates(
            source_path,
            "seeds",
            source_crs="EPSG:25831",
            target_crs="EPSG:25831",
            attribute_filters={"missing": "value"},
        )


def test_seed_attribute_filters_support_comparisons_and_booleans(
    tmp_path: Path,
) -> None:
    """Structured filters compare typed source values before sampling."""
    source_path = tmp_path / "typed-seeds.gpkg"
    with fiona.open(
        source_path,
        "w",
        driver="GPKG",
        layer="seeds",
        schema={
            "geometry": "Point",
            "properties": {"active": "bool", "score": "float"},
        },
        crs="EPSG:25831",
    ) as destination:
        destination.writerecords(
            [
                {
                    "geometry": mapping(Point(1, 1)),
                    "properties": {"active": True, "score": 0.9},
                },
                {
                    "geometry": mapping(Point(2, 2)),
                    "properties": {"active": True, "score": 0.7},
                },
                {
                    "geometry": mapping(Point(3, 3)),
                    "properties": {"active": False, "score": 0.95},
                },
            ]
        )

    candidates = load_seed_candidates(
        source_path,
        "seeds",
        source_crs="EPSG:25831",
        target_crs="EPSG:25831",
        attribute_filters={
            "active": {"operator": "eq", "value": True},
            "score": {"operator": "gte", "value": 0.8},
        },
    )

    assert [candidate.point.x for candidate in candidates] == [1]
    with pytest.raises(ValueError, match="finite number"):
        load_seed_candidates(
            source_path,
            "seeds",
            source_crs="EPSG:25831",
            target_crs="EPSG:25831",
            attribute_filters={
                "active": {"operator": "gt", "value": True},
            },
        )


def test_seed_coordinates_are_transformed_to_imagery_crs(tmp_path: Path) -> None:
    """Configured source coordinates must be transformed before selection."""
    source_path = tmp_path / "geographic-seeds.gpkg"
    schema = {"geometry": "Point", "properties": {}}
    with fiona.open(
        source_path,
        "w",
        driver="GPKG",
        layer="seeds",
        schema=schema,
        crs="EPSG:4326",
    ) as destination:
        destination.write(
            {
                "geometry": mapping(Point(1.25, 41.1)),
                "properties": {},
            }
        )
    expected_x, expected_y = Transformer.from_crs(
        "EPSG:4326",
        "EPSG:25831",
        always_xy=True,
    ).transform(1.25, 41.1)

    candidates = load_seed_candidates(
        source_path,
        "seeds",
        source_crs="EPSG:4326",
        target_crs="EPSG:25831",
    )

    assert candidates[0].point.x == pytest.approx(expected_x)
    assert candidates[0].point.y == pytest.approx(expected_y)
