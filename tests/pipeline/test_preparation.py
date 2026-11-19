"""Tests for project seed selection and chip preparation."""

import json
import threading
from pathlib import Path

import fiona
import numpy as np
import pytest
import rasterio
from pyproj import Transformer
from rasterio.transform import from_origin
from shapely.geometry import Point, box, mapping
from shapely.ops import unary_union

from salabret_pipeline.config import project_path, project_relative_path
from salabret_pipeline.imagery import WmsImagerySource
from salabret_pipeline.preparation import (
    _CadastralParcelReuseIndex,
    _SeedResolution,
    _analysis_groups,
    _context_property,
    adaptive_context_bounds,
    aligned_context_bounds,
    create_context_chips,
    fetch_candidate_buildings,
    fetch_cadastral_parcel,
    fetch_spatial_context,
    load_seed_candidates,
    maximin_select,
    prepare_samples,
    select_seeds,
    stratified_random_select,
)
from salabret_pipeline.types import Building, Parcel, Seed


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


def test_local_spatial_context_is_neutral_and_bounded(tmp_path: Path) -> None:
    """Generic context keeps source fields without assuming a domain type."""
    source_path = tmp_path / "context.gpkg"
    with fiona.open(
        source_path,
        "w",
        driver="GPKG",
        layer="municipalities",
        schema={
            "geometry": "Polygon",
            "properties": {"code": "str", "label": "str"},
        },
        crs="EPSG:25831",
    ) as sink:
        sink.write(
            {
                "geometry": mapping(box(0, 0, 10, 10)),
                "properties": {"code": "43171", "label": "Vila-seca"},
            }
        )
        sink.write(
            {
                "geometry": mapping(box(100, 100, 110, 110)),
                "properties": {"code": "outside", "label": "Elsewhere"},
            }
        )

    features, metadata = fetch_spatial_context(
        (Seed("seed-1", 1, Point(5, 5)),),
        (2, 2, 8, 8),
        {
            "enabled": True,
            "name": "Municipis",
            "buffer_m": 1,
            "spatial_predicate": "intersects",
            "source": {
                "type": "local",
                "path": str(source_path),
                "layer": "municipalities",
                "id_attribute": "code",
            },
        },
        tmp_path / "cache",
        "EPSG:25831",
        overwrite=False,
    )

    assert len(features) == 1
    assert features[0].context_id == "43171"
    assert features[0].source_name == "Municipis"
    assert features[0].spatial_predicate == "intersects"
    assert features[0].matching_seed_ids == ("seed-1",)
    assert features[0].properties["label"] == "Vila-seca"
    assert metadata["source_type"] == "local"
    assert metadata["spatial_predicate"] == "intersects"
    assert metadata["feature_count"] == 1


@pytest.mark.parametrize(
    ("predicate", "seed", "expected_count"),
    [
        ("intersects", Point(0, 5), 1),
        ("within", Point(0, 5), 0),
        ("covered_by", Point(0, 5), 1),
        ("touches", Point(0, 5), 1),
    ],
)
def test_spatial_context_applies_seed_geometry_predicates(
    tmp_path: Path,
    predicate: str,
    seed: Point,
    expected_count: int,
) -> None:
    """Configured predicates filter candidates after geometry loading."""
    source_path = tmp_path / f"context-{predicate}.gpkg"
    with fiona.open(
        source_path,
        "w",
        driver="GPKG",
        layer="context",
        schema={"geometry": "Polygon", "properties": {"id": "str"}},
        crs="EPSG:25831",
    ) as sink:
        sink.write(
            {"geometry": mapping(box(0, 0, 10, 10)), "properties": {"id": "a"}}
        )

    features, _ = fetch_spatial_context(
        (Seed("seed-1", 1, seed),),
        (-1, -1, 11, 11),
        {
            "enabled": True,
            "name": "Context",
            "spatial_predicate": predicate,
            "source": {
                "type": "local",
                "path": str(source_path),
                "layer": "context",
            },
        },
        tmp_path / "cache",
        "EPSG:25831",
        overwrite=False,
    )

    assert len(features) == expected_count


def test_ogc_api_features_context_is_filtered_and_cached(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OGC API Features uses a WGS84 bbox and a request-bound local cache."""
    data = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "id": "municipality-1",
                "geometry": mapping(box(0, 0, 2, 2)),
                "properties": {"name": "Vila-seca"},
            }
        ],
    }
    content = json.dumps(data).encode("utf-8")
    calls: list[dict[str, object]] = []

    class Response:
        headers: dict[str, str] = {}

        @staticmethod
        def json() -> dict[str, object]:
            return data

        @staticmethod
        def raise_for_status() -> None:
            return None

        @property
        def content(self) -> bytes:
            return content

    class Session:
        def get(self, url: str, **kwargs: object) -> Response:
            calls.append({"url": url, **kwargs})
            return Response()

    monkeypatch.setattr(
        "salabret_pipeline.preparation._http_session",
        lambda: Session(),
    )
    config = {
        "enabled": True,
        "name": "Municipis",
        "spatial_predicate": "intersects",
        "source": {
            "type": "ogc_api_features",
            "service_url": "https://example.test/collections/municipalities/items?token=secret",
            "filter": "status='active'",
        },
    }

    first, metadata = fetch_spatial_context(
        (Seed("seed-1", 1, Point(1, 1)),),
        (0, 0, 2, 2),
        config,
        tmp_path / "cache",
        "EPSG:4326",
        overwrite=False,
    )
    cached, _ = fetch_spatial_context(
        (Seed("seed-1", 1, Point(1, 1)),),
        (0, 0, 2, 2),
        config,
        tmp_path / "cache",
        "EPSG:4326",
        overwrite=False,
    )
    cache_path = next((tmp_path / "cache").glob("spatial-context-*.json"))
    cache_path.write_text("[]", encoding="utf-8")
    healed, _ = fetch_spatial_context(
        (Seed("seed-1", 1, Point(1, 1)),),
        (0, 0, 2, 2),
        config,
        tmp_path / "cache",
        "EPSG:4326",
        overwrite=False,
    )

    assert first == cached == healed
    assert first[0].matching_seed_ids == ("seed-1",)
    assert len(calls) == 2
    assert calls[0]["url"] == (
        "https://example.test/collections/municipalities/items"
    )
    params = calls[0]["params"]
    assert isinstance(params, dict)
    assert params["bbox"] == "0.0,0.0,2.0,2.0"
    assert params["filter"] == "status='active'"
    assert metadata["request"]["params"]["token"] == "<redacted>"


def test_wrong_shape_spatial_json_is_not_cached(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An API error payload cannot become reusable spatial context."""
    data: object = {"error": "upstream unavailable"}

    class Response:
        headers: dict[str, str] = {}
        content = json.dumps(data).encode("utf-8")

        @staticmethod
        def json() -> object:
            return data

        @staticmethod
        def raise_for_status() -> None:
            return None

    class Session:
        @staticmethod
        def get(_url: str, **_kwargs: object) -> Response:
            return Response()

    monkeypatch.setattr(
        "salabret_pipeline.preparation._http_session",
        lambda: Session(),
    )
    cache_dir = tmp_path / "cache"

    with pytest.raises(ValueError, match="FeatureCollection"):
        fetch_spatial_context(
            (Seed("seed-1", 1, Point(1, 1)),),
            (0, 0, 2, 2),
            {
                "enabled": True,
                "name": "Municipis",
                "source": {
                    "type": "ogc_api_features",
                    "service_url": "https://example.test/context",
                },
            },
            cache_dir,
            "EPSG:4326",
            overwrite=False,
        )

    assert not list(cache_dir.glob("spatial-context-*"))


def test_spatial_context_properties_are_output_safe() -> None:
    """Unusual Fiona values are normalized for GeoJSON and GeoPackage outputs."""
    assert _context_property(float("inf")) == "inf"
    assert _context_property(b"\x00\xff") == "00ff"
    assert _context_property({"labels": ["a", "b"]}) == (
        '{"labels": ["a", "b"]}'
    )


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


def test_context_bounds_align_to_native_resolution() -> None:
    """A 128 m context at 25 cm must contain exactly 512 pixels per side."""
    bounds = aligned_context_bounds(Point(346264.078, 4558068.047), 128, 0.25)
    assert (bounds[2] - bounds[0]) / 0.25 == 512
    assert (bounds[3] - bounds[1]) / 0.25 == 512
    assert all(value * 4 == round(value * 4) for value in bounds)


def test_adaptive_context_covers_complete_parcel_and_minimum_seed_context() -> None:
    """Parcel extents must expand outward without shrinking the seed context."""
    seed = Seed("seed-1", 1, Point(10, 10))
    parcel = Parcel("parcel-1", box(0.2, 0.2, 20.2, 30.2), True)
    imagery = {
        "crs": "EPSG:25831",
        "resolution_m": 1,
        "context_size_m": 4,
    }
    parcels = {
        "context_margin_m": 2,
        "max_context_width_px": 100,
        "max_context_height_px": 100,
    }

    bounds = adaptive_context_bounds(seed, imagery, parcel, parcels)

    assert bounds == (-2, -2, 23, 33)
    assert box(*bounds).covers(parcel.geometry.buffer(2))
    assert adaptive_context_bounds(seed, imagery, None, parcels) == (8, 8, 12, 12)


def test_adaptive_context_covers_minimum_context_for_every_grouped_seed() -> None:
    """Aggregation must not drop the search neighborhood of later seeds."""
    first = Seed("seed-1", 1, Point(0, 0))
    second = Seed("seed-2", 2, Point(100, 0))

    bounds = adaptive_context_bounds(
        first,
        {
            "crs": "EPSG:25831",
            "resolution_m": 1,
            "context_size_m": 10,
        },
        None,
        {},
        additional_seeds=[second],
    )

    assert bounds == (-5, -5, 105, 5)


def test_adaptive_context_rejects_oversized_parcel_without_clipping() -> None:
    """Configured raster limits must fail instead of truncating a parcel."""
    seed = Seed("seed-1", 1, Point(10, 10))
    parcel = Parcel("large-parcel", box(0, 0, 100, 100), True)

    with pytest.raises(ValueError, match="large-parcel.*not clipped"):
        adaptive_context_bounds(
            seed,
            {
                "crs": "EPSG:25831",
                "resolution_m": 1,
                "context_size_m": 4,
            },
            parcel,
            {
                "max_context_width_px": 50,
                "max_context_height_px": 50,
            },
        )


def test_adaptive_context_includes_building_crossing_parcel_boundary() -> None:
    """A complete industrial building may expand context beyond its parcel."""
    seed = Seed("seed-1", 1, Point(50, 50))
    parcel = Parcel("industrial-parcel", box(0, 0, 100, 100), True)
    building = box(-50, 20, 150, 80)

    bounds = adaptive_context_bounds(
        seed,
        {
            "crs": "EPSG:25831",
            "resolution_m": 1,
            "context_size_m": 4,
        },
        parcel,
        {
            "context_margin_m": 2,
            "max_context_width_px": 300,
            "max_context_height_px": 300,
        },
        additional_geometries=[building],
    )

    assert bounds == (-52, -2, 152, 102)
    assert box(*bounds).covers(parcel.geometry.buffer(2))
    assert box(*bounds).covers(building.buffer(2))


def test_output_paths_are_project_relative() -> None:
    """Persisted paths must remain usable outside the Docker mount point."""
    path = project_path("projects/test-project/cache/seed-000001/context.tif")
    assert (
        project_relative_path(path)
        == "projects/test-project/cache/seed-000001/context.tif"
    )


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


@pytest.mark.parametrize("config", [{"enabled": False}, {}])
def test_disabled_building_acquisition_makes_no_api_call(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    config: dict[str, object],
) -> None:
    """Disabled building acquisition must return before HTTP or cache access."""
    def unexpected_session() -> None:
        raise AssertionError("building API session was created")

    monkeypatch.setattr(
        "salabret_pipeline.preparation._http_session",
        unexpected_session,
    )
    sample_dir = tmp_path / "sample"

    buildings = fetch_candidate_buildings(
        Seed(sample_id="seed-1", source_fid=1, point=Point(1, 1)),
        (0, 0, 2, 2),
        config,
        sample_dir,
        "EPSG:25831",
    )

    assert buildings == []
    assert not sample_dir.exists()


def test_building_api_query_is_limited_to_seed_search_radius(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Large parcel extents must not create unnecessarily large API requests."""
    calls: list[dict[str, object]] = []

    class Response:
        @staticmethod
        def raise_for_status() -> None:
            return None

        @staticmethod
        def json() -> dict[str, object]:
            return {"type": "FeatureCollection", "features": []}

    class Session:
        def get(self, url: str, **kwargs: object) -> Response:
            calls.append({"url": url, **kwargs})
            return Response()

    monkeypatch.setattr(
        "salabret_pipeline.preparation._http_session",
        lambda: Session(),
    )
    seed = Seed("seed-1", 1, Point(344_000, 4_553_000))

    buildings = fetch_candidate_buildings(
        seed,
        (343_000, 4_552_000, 345_000, 4_554_000),
        {
            "enabled": True,
            "collection_url": "https://example.test/buildings",
            "search_radius_m": 50,
        },
        tmp_path / "sample",
        "EPSG:25831",
    )

    transformer = Transformer.from_crs(
        "EPSG:25831", "EPSG:4326", always_xy=True
    )
    expected_west, expected_south = transformer.transform(343_950, 4_552_950)
    expected_east, expected_north = transformer.transform(344_050, 4_553_050)
    params = calls[0]["params"]
    assert isinstance(params, dict)
    assert [float(value) for value in str(params["bbox"]).split(",")] == pytest.approx(
        [expected_west, expected_south, expected_east, expected_north]
    )
    assert buildings == []


def test_wrong_shape_building_json_is_not_cached(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Building API payloads are validated before cache publication."""
    class Response:
        @staticmethod
        def raise_for_status() -> None:
            return None

        @staticmethod
        def json() -> object:
            return {"features": {"error": "not a list"}}

    class Session:
        @staticmethod
        def get(_url: str, **_kwargs: object) -> Response:
            return Response()

    monkeypatch.setattr(
        "salabret_pipeline.preparation._http_session",
        lambda: Session(),
    )
    sample_dir = tmp_path / "sample"

    with pytest.raises(ValueError, match="FeatureCollection"):
        fetch_candidate_buildings(
            Seed("seed-1", 1, Point(1, 1)),
            (0, 0, 2, 2),
            {
                "enabled": True,
                "collection_url": "https://example.test/buildings",
            },
            sample_dir,
            "EPSG:4326",
        )

    assert not (sample_dir / "buildings-api.json").exists()
    assert not (sample_dir / "buildings-api-request.json").exists()


def test_malformed_building_cache_fetches_once_and_self_heals(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A malformed matching building cache is invalidated and fetched once."""
    calls = 0

    class Response:
        @staticmethod
        def raise_for_status() -> None:
            return None

        @staticmethod
        def json() -> dict[str, object]:
            return {"type": "FeatureCollection", "features": []}

    class Session:
        def get(self, _url: str, **_kwargs: object) -> Response:
            nonlocal calls
            calls += 1
            return Response()

    monkeypatch.setattr(
        "salabret_pipeline.preparation._http_session",
        lambda: Session(),
    )
    sample_dir = tmp_path / "sample"
    config = {
        "enabled": True,
        "collection_url": "https://example.test/buildings",
    }
    seed = Seed("seed-1", 1, Point(1, 1))

    assert fetch_candidate_buildings(
        seed, (0, 0, 2, 2), config, sample_dir, "EPSG:4326"
    ) == []
    (sample_dir / "buildings-api.json").write_text("[]", encoding="utf-8")
    assert fetch_candidate_buildings(
        seed, (0, 0, 2, 2), config, sample_dir, "EPSG:4326"
    ) == []

    assert calls == 2
    assert json.loads(
        (sample_dir / "buildings-api.json").read_text(encoding="utf-8")
    )["type"] == "FeatureCollection"


def test_cadastral_wfs_selects_complete_parcel_and_binds_cache_to_request(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cadastre GML must preserve the full parcel and invalidate changed queries."""
    gml = b"""<?xml version="1.0" encoding="UTF-8"?>
    <wfs:FeatureCollection
      xmlns:wfs="http://www.opengis.net/wfs/2.0"
      xmlns:gml="http://www.opengis.net/gml/3.2"
      xmlns:cp="urn:x-inspire:specification:gmlas:CadastralParcels:3.0">
      <wfs:member>
        <cp:CadastralParcel gml:id="ES.SDGC.CP.123">
          <cp:nationalCadastralReference>43001A00100001</cp:nationalCadastralReference>
          <cp:label>1</cp:label>
          <cp:geometry>
            <gml:MultiSurface srsName="EPSG::25831" srsDimension="2">
              <gml:surfaceMember>
                <gml:Surface>
                  <gml:patches>
                    <gml:PolygonPatch>
                      <gml:exterior><gml:LinearRing><gml:posList>0 0 20 0 20 10 0 10 0 0</gml:posList></gml:LinearRing></gml:exterior>
                    </gml:PolygonPatch>
                  </gml:patches>
                </gml:Surface>
              </gml:surfaceMember>
            </gml:MultiSurface>
          </cp:geometry>
        </cp:CadastralParcel>
      </wfs:member>
    </wfs:FeatureCollection>"""
    calls: list[dict[str, object]] = []

    class Response:
        content = gml

        @staticmethod
        def raise_for_status() -> None:
            return None

    class Session:
        def get(self, url: str, **kwargs: object) -> Response:
            calls.append({"url": url, **kwargs})
            return Response()

    session_options: list[dict[str, object]] = []

    def session_factory(**kwargs: object) -> Session:
        session_options.append(kwargs)
        return Session()

    monkeypatch.setattr(
        "salabret_pipeline.preparation._http_session",
        session_factory,
    )
    seed = Seed("seed-1", 1, Point(5, 5))
    config = {
        "enabled": True,
        "service_url": "https://example.test/wfsCP.aspx",
        "type_name": "cp:CadastralParcel",
        "query_buffer_m": 5,
        "retry_total": 6,
        "retry_backoff_factor_s": 2.0,
    }

    parcel = fetch_cadastral_parcel(
        seed,
        config,
        tmp_path / "sample",
        "EPSG:25831",
    )
    cached = fetch_cadastral_parcel(
        seed,
        config,
        tmp_path / "sample",
        "EPSG:25831",
    )
    changed = fetch_cadastral_parcel(
        seed,
        {**config, "query_buffer_m": 6},
        tmp_path / "sample",
        "EPSG:25831",
    )

    assert parcel is not None
    assert parcel.parcel_id == "43001A00100001"
    assert parcel.contains_seed is True
    assert parcel.geometry.equals(box(0, 0, 20, 10))
    assert cached == parcel
    assert changed == parcel
    assert len(calls) == 2
    assert session_options == [
        {"retry_total": 6, "backoff_factor": 2.0},
        {"retry_total": 6, "backoff_factor": 2.0},
    ]
    assert calls[0]["url"] == "https://example.test/wfsCP.aspx"
    params = calls[0]["params"]
    assert isinstance(params, dict)
    assert params["service"] == "WFS"
    assert params["version"] == "2.0.0"
    assert params["srsName"] == "EPSG::25831"
    assert params["bbox"] == "0.0,0.0,10.0,10.0"


def test_cadastral_wfs_reuses_a_known_containing_parcel(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A complete parcel response must satisfy later seeds without more HTTP."""
    gml = b"""<?xml version="1.0" encoding="UTF-8"?>
    <wfs:FeatureCollection
      xmlns:wfs="http://www.opengis.net/wfs/2.0"
      xmlns:gml="http://www.opengis.net/gml/3.2"
      xmlns:cp="urn:x-inspire:specification:gmlas:CadastralParcels:3.0">
      <wfs:member>
        <cp:CadastralParcel gml:id="ES.SDGC.CP.123">
          <cp:nationalCadastralReference>43001A00100001</cp:nationalCadastralReference>
          <cp:geometry><gml:Polygon srsName="EPSG::25831"><gml:exterior><gml:LinearRing>
            <gml:posList>0 0 20 0 20 10 0 10 0 0</gml:posList>
          </gml:LinearRing></gml:exterior></gml:Polygon></cp:geometry>
        </cp:CadastralParcel>
      </wfs:member>
    </wfs:FeatureCollection>"""
    calls = 0

    class Response:
        content = gml

        @staticmethod
        def raise_for_status() -> None:
            return None

    class Session:
        def get(self, _url: str, **_kwargs: object) -> Response:
            nonlocal calls
            calls += 1
            return Response()

    monkeypatch.setattr(
        "salabret_pipeline.preparation._http_session",
        lambda **_kwargs: Session(),
    )
    seeds = (
        Seed("seed-a", 1, Point(5, 5)),
        Seed("seed-b", 2, Point(15, 5)),
    )
    config = {
        "enabled": True,
        "service_url": "https://example.test/parcels",
        "type_name": "cp:CadastralParcel",
        "query_buffer_m": 1,
        "spatial_predicate": "covered_by",
    }
    reuse_index = _CadastralParcelReuseIndex(seeds, config)

    first = fetch_cadastral_parcel(
        seeds[0],
        config,
        tmp_path / "seed-a",
        "EPSG:25831",
        reuse_index=reuse_index,
    )
    second = fetch_cadastral_parcel(
        seeds[1],
        config,
        tmp_path / "seed-b",
        "EPSG:25831",
        reuse_index=reuse_index,
    )

    assert first is not None and first.contains_seed
    assert second is not None and second.contains_seed
    assert calls == 1
    assert reuse_index.manifest() == {
        "network_requests": 1,
        "exact_cache_hits": 0,
        "spatial_reuse_hits": 1,
        "validated_responses": 1,
    }
    reused_metadata = json.loads(
        (tmp_path / "seed-b" / "parcel-wfs-request.json").read_text(
            encoding="utf-8"
        )
    )
    assert reused_metadata["cache_origin"] == "spatial_reuse"
    assert reused_metadata["lookup_request"]["params"]["bbox"] == (
        "14.0,4.0,16.0,6.0"
    )
    assert reused_metadata["response_request"]["params"]["bbox"] == (
        "4.0,4.0,6.0,6.0"
    )
    fresh_index = _CadastralParcelReuseIndex(seeds, config)
    assert fetch_cadastral_parcel(
        seeds[1],
        config,
        tmp_path / "seed-b",
        "EPSG:25831",
        reuse_index=fresh_index,
    ) == second
    assert fresh_index.manifest()["exact_cache_hits"] == 1
    assert calls == 1


def test_local_cadastral_snapshot_bypasses_wfs_cache_and_http(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A local parcel source must ignore stale WFS state and avoid HTTP."""
    parcel_path = tmp_path / "parcels.gpkg"
    with fiona.open(
        parcel_path,
        "w",
        driver="GPKG",
        layer="parcels",
        schema={"geometry": "Polygon", "properties": {"parcel_id": "str"}},
        crs="EPSG:25831",
    ) as destination:
        destination.write(
            {
                "geometry": mapping(box(0, 0, 10, 10)),
                "properties": {"parcel_id": "local-1"},
            }
        )
    sample_dir = tmp_path / "sample"
    sample_dir.mkdir()
    stale_gml = sample_dir / "parcel-wfs.gml"
    stale_request = sample_dir / "parcel-wfs-request.json"
    stale_gml.write_bytes(b"stale")
    stale_request.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(
        "salabret_pipeline.preparation._http_session",
        lambda **_kwargs: (_ for _ in ()).throw(
            AssertionError("local parcel lookup opened HTTP")
        ),
    )

    parcel = fetch_cadastral_parcel(
        Seed("seed-local", 1, Point(5, 5)),
        {
            "enabled": True,
            "path": str(parcel_path),
            "layer": "parcels",
            "id_attribute": "parcel_id",
            "service_url": "https://example.test/ignored",
            "spatial_predicate": "covered_by",
        },
        sample_dir,
        "EPSG:25831",
    )

    assert parcel is not None
    assert parcel.parcel_id == "local-1"
    assert stale_gml.read_bytes() == b"stale"
    assert stale_request.read_text(encoding="utf-8") == "{}"


def test_invalid_parcel_xml_is_not_cached(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A parseable XML error page is rejected before parcel cache publication."""
    class Response:
        content = b"<html><body>upstream error</body></html>"

        @staticmethod
        def raise_for_status() -> None:
            return None

    class Session:
        @staticmethod
        def get(_url: str, **_kwargs: object) -> Response:
            return Response()

    monkeypatch.setattr(
        "salabret_pipeline.preparation._http_session",
        lambda **_kwargs: Session(),
    )
    sample_dir = tmp_path / "sample"

    with pytest.raises(ValueError, match="FeatureCollection"):
        fetch_cadastral_parcel(
            Seed("seed-1", 1, Point(1, 1)),
            {
                "enabled": True,
                "service_url": "https://example.test/parcels",
            },
            sample_dir,
            "EPSG:25831",
        )

    assert not (sample_dir / "parcel-wfs.gml").exists()
    assert not (sample_dir / "parcel-wfs-request.json").exists()


def test_malformed_parcel_cache_fetches_once_and_self_heals(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A malformed matching parcel cache is replaced by one valid response."""
    valid_gml = (
        b'<wfs:FeatureCollection xmlns:wfs="http://www.opengis.net/wfs/2.0" />'
    )
    calls = 0

    class Response:
        content = valid_gml

        @staticmethod
        def raise_for_status() -> None:
            return None

    class Session:
        def get(self, _url: str, **_kwargs: object) -> Response:
            nonlocal calls
            calls += 1
            return Response()

    monkeypatch.setattr(
        "salabret_pipeline.preparation._http_session",
        lambda **_kwargs: Session(),
    )
    sample_dir = tmp_path / "sample"
    config = {
        "enabled": True,
        "service_url": "https://example.test/parcels",
    }
    seed = Seed("seed-1", 1, Point(1, 1))

    assert fetch_cadastral_parcel(seed, config, sample_dir, "EPSG:25831") is None
    (sample_dir / "parcel-wfs.gml").write_bytes(b"<broken")
    assert fetch_cadastral_parcel(seed, config, sample_dir, "EPSG:25831") is None

    assert calls == 2
    assert (sample_dir / "parcel-wfs.gml").read_bytes() == valid_gml


def test_local_cadastral_snapshot_groups_one_hundred_seeds_before_imagery(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One hundred clustered seeds create ten parcel rasters and chip sets."""
    source_path = tmp_path / "seeds.gpkg"
    with fiona.open(
        source_path,
        "w",
        driver="GPKG",
        layer="seeds",
        schema={"geometry": "Point", "properties": {}},
        crs="EPSG:25831",
    ) as destination:
        destination.writerecords(
            [
                {
                    "geometry": mapping(
                        Point(parcel_index * 200 + seed_index + 1, 10)
                    ),
                    "properties": {},
                }
                for parcel_index in range(10)
                for seed_index in range(10)
            ]
        )

    parcels_path = tmp_path / "parcels.gpkg"
    with fiona.open(
        parcels_path,
        "w",
        driver="GPKG",
        layer="parcels",
        schema={
            "geometry": "Polygon",
            "properties": {"parcel_id": "str"},
        },
        crs="EPSG:25831",
    ) as destination:
        destination.writerecords(
            [
                {
                    "geometry": mapping(
                        box(parcel_index * 200, 0, parcel_index * 200 + 20, 20)
                    ),
                    "properties": {"parcel_id": f"parcel-{parcel_index:02d}"},
                }
                for parcel_index in range(10)
            ]
        )

    context_calls: list[tuple[str, tuple[float, ...]]] = []
    context_sources: list[object] = []
    chip_calls: list[str] = []
    second_download_started = threading.Event()
    first_crop_started = threading.Event()

    def fake_context(
        seed: Seed,
        imagery_config: dict[str, object],
        sample_dir: Path,
        **kwargs: object,
    ) -> tuple[Path, dict[str, object]]:
        bounds = tuple(kwargs["bounds"])
        context_calls.append((sample_dir.name, bounds))
        context_sources.append(kwargs["source"])
        if len(context_calls) == 2:
            second_download_started.set()
            assert first_crop_started.wait(timeout=2)
        return sample_dir / "context.tif", {
            "bounds": list(bounds),
            "source": {"name": "fixture"},
            "contributors": [],
            "coverage": {"fraction": 1.0},
        }

    def fake_chips(
        seed: Seed,
        context_path: Path,
        chip_config: dict[str, object],
        sample_dir: Path,
        **kwargs: object,
    ) -> list[object]:
        chip_calls.append(str(kwargs["sample_id"]))
        if len(chip_calls) == 1:
            first_crop_started.set()
        return []

    imagery_source = WmsImagerySource(
        "fixture",
        "https://example.test/wms",
        "ortho",
        "EPSG:25831",
        request_interval_s=0,
    )
    monkeypatch.setattr(
        "salabret_pipeline.preparation.build_imagery_source",
        lambda *args, **kwargs: imagery_source,
    )
    monkeypatch.setattr(
        "salabret_pipeline.preparation.fetch_context_ortho",
        fake_context,
    )
    monkeypatch.setattr(
        "salabret_pipeline.preparation.create_context_chips",
        fake_chips,
    )
    samples, manifest = prepare_samples(
        {
            "source": {
                "path": str(source_path),
                "layer": "seeds",
                "crs": "EPSG:25831",
            },
            "imagery": {
                "source": "fixture",
                "sources": [
                    {
                        "type": "wms",
                        "name": "fixture",
                        "service_url": "https://example.test/wms",
                        "layer": "ortho",
                    }
                ],
                "crs": "EPSG:25831",
                "resolution_m": 1,
                "context_size_m": 32,
                "minimum_coverage": 1.0,
            },
            "parcels": {
                "enabled": True,
                "path": str(parcels_path),
                "layer": "parcels",
                "id_attribute": "parcel_id",
                "query_buffer_m": 5,
                "context_margin_m": 2,
                "max_context_width_px": 100,
                "max_context_height_px": 100,
            },
            "buildings": {"enabled": False},
            "chips": {
                "strategy": "regular_grid",
                "size_m": 16,
                "overlap_m": 4,
            },
            "paths": {"cache_dir": str(tmp_path / "cache")},
        },
        count=100,
        model_names=("solarseg",),
        selection_strategy="source_order",
    )

    assert len(samples) == 10
    assert len(context_calls) == 10
    assert context_sources == [imagery_source] * 10
    assert len(chip_calls) == 10
    assert second_download_started.is_set()
    assert all(bounds[2] - bounds[0] >= 80 for _, bounds in context_calls)
    assert all(len(sample.source_seeds) == 10 for sample in samples)
    assert all(sample.grouping_type == "parcel" for sample in samples)
    assert {sample.sample_id for sample in samples} == set(chip_calls)
    assert manifest["source"]["selected_seed_count"] == 100
    assert manifest["source"]["analysis_unit_count"] == 10
    assert manifest["parcels"]["source"] == "local_snapshot"
    assert manifest["parcels"]["layer"] == "parcels"
    assert len(manifest["parcels"]["sha256"]) == 64
    assert all(len(item["source_seed_ids"]) == 10 for item in manifest["samples"])


def test_only_containing_parcels_or_buildings_group_seeds() -> None:
    """Nearby contextual geometries must not merge unrelated search seeds."""
    first = Seed("seed-1", 1, Point(0, 0))
    second = Seed("seed-2", 2, Point(1, 0))
    nearby_parcel = Parcel("parcel-a", box(10, 10, 20, 20), False)
    nearby_building = Building("building-a", box(5, 5, 6, 6), 5, False)

    separate = _analysis_groups(
        [
            _SeedResolution(first, nearby_parcel, (nearby_building,)),
            _SeedResolution(second, nearby_parcel, (nearby_building,)),
        ]
    )
    shared_building = Building("building-a", box(-1, -1, 2, 1), 0, True)
    grouped = _analysis_groups(
        [
            _SeedResolution(first, None, (shared_building,)),
            _SeedResolution(second, None, (shared_building,)),
        ]
    )
    different_context_parcels = _analysis_groups(
        [
            _SeedResolution(first, nearby_parcel, (shared_building,)),
            _SeedResolution(
                second,
                Parcel("parcel-b", box(30, 30, 40, 40), False),
                (shared_building,),
            ),
        ]
    )

    assert [group.grouping_type for group in separate] == ["seed", "seed"]
    assert all(group.parcel == nearby_parcel for group in separate)
    assert len(grouped) == 1
    assert grouped[0].grouping_type == "building"
    assert grouped[0].seeds == (first, second)
    assert different_context_parcels[0].parcel is None
    assert {
        parcel.parcel_id
        for parcel in different_context_parcels[0].context_parcels
    } == {"parcel-a", "parcel-b"}


def test_context_grid_covers_complete_image_and_seed(tmp_path: Path) -> None:
    """Regular chips must cover the context regardless of building candidates."""
    context_path = tmp_path / "context.tif"
    with rasterio.open(
        context_path,
        "w",
        driver="GTiff",
        width=512,
        height=512,
        count=3,
        dtype="uint8",
        crs="EPSG:25831",
        transform=from_origin(0, 128, 0.25, 0.25),
    ) as destination:
        destination.write(np.zeros((3, 512, 512), dtype=np.uint8))

    seed = Seed(sample_id="seed-1", source_fid=1, point=Point(64, 64))
    chips = create_context_chips(
        seed,
        context_path,
        {"strategy": "regular_grid", "size_m": 80, "overlap_m": 32},
        tmp_path,
    )

    assert [chip.chip_id for chip in chips] == [
        "chip-r01-c01",
        "chip-r01-c02",
        "chip-r02-c01",
        "chip-r02-c02",
    ]
    assert {(chip.width, chip.height) for chip in chips} == {(320, 320)}
    assert all(chip.geometry.covers(seed.point) for chip in chips)
    assert unary_union([chip.geometry for chip in chips]).equals(box(0, 0, 128, 128))


def test_context_grid_scales_beyond_four_chips_for_large_parcel(
    tmp_path: Path,
) -> None:
    """An expanded parcel context must be tiled completely, not capped at four."""
    context_path = tmp_path / "context.tif"
    with rasterio.open(
        context_path,
        "w",
        driver="GTiff",
        width=1024,
        height=512,
        count=3,
        dtype="uint8",
        crs="EPSG:25831",
        transform=from_origin(0, 128, 0.25, 0.25),
    ) as destination:
        destination.write(np.zeros((3, 512, 1024), dtype=np.uint8))

    chips = create_context_chips(
        Seed("seed-1", 1, Point(64, 64)),
        context_path,
        {"strategy": "regular_grid", "size_m": 80, "overlap_m": 32},
        tmp_path,
    )

    assert len(chips) == 10
    assert unary_union([chip.geometry for chip in chips]).equals(
        box(0, 0, 256, 128)
    )


def test_model_crops_use_namespaced_physical_profiles(tmp_path: Path) -> None:
    """Specialized models must not share one grid or overwrite each other."""
    context_path = tmp_path / "context.tif"
    with rasterio.open(
        context_path,
        "w",
        driver="GTiff",
        width=768,
        height=768,
        count=3,
        dtype="uint8",
        crs="EPSG:25831",
        transform=from_origin(0, 192, 0.25, 0.25),
    ) as destination:
        destination.write(np.zeros((3, 768, 768), dtype=np.uint8))
    seed = Seed("seed-1", 1, Point(96, 96))

    solarseg = create_context_chips(
        seed,
        context_path,
        {"strategy": "regular_grid", "size_m": 80, "overlap_m": 32},
        tmp_path,
        model_name="solarseg",
    )
    agademer = create_context_chips(
        seed,
        context_path,
        {"strategy": "regular_grid", "size_m": 192, "overlap_m": 48},
        tmp_path,
        model_name="agademer",
    )

    assert len(solarseg) == 16
    assert {(chip.width, chip.height) for chip in solarseg} == {(320, 320)}
    assert [chip.chip_id for chip in agademer] == ["agademer-r01-c01"]
    assert (agademer[0].width, agademer[0].height) == (768, 768)
    assert all(chip.model_name == "solarseg" for chip in solarseg)
    assert solarseg[0].path.parent == tmp_path / "crops" / "solarseg"
    assert agademer[0].path.parent == tmp_path / "crops" / "agademer"
