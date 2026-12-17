"""Preparation orchestration, context windows, grouping and model chip layout."""

import threading
from pathlib import Path
import fiona
import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin
from shapely.geometry import Point, box, mapping
from shapely.ops import unary_union
from salabret_pipeline.config import project_path, project_relative_path
from salabret_pipeline.imagery import WmsImagerySource
from salabret_pipeline.prep.windows import _SeedResolution, _analysis_groups
from salabret_pipeline.preparation import (
    adaptive_context_bounds,
    aligned_context_bounds,
    create_context_chips,
    prepare_samples,
)
from salabret_pipeline.types import Building, Parcel, Seed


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
