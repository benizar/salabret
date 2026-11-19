"""Tests for reusable local and WMS imagery sources."""

from __future__ import annotations

import os
from pathlib import Path

import numpy as np
import pytest
import rasterio
import yaml
from pyproj import Transformer
from rasterio.transform import from_origin
from shapely.geometry import Point

import salabret_pipeline.imagery.catalog as catalog_module
import salabret_pipeline.imagery.cached_wms as cached_wms_module
import salabret_pipeline.imagery.wms as wms_module
from salabret_pipeline.imagery import (
    Coord1kWmsImagerySource,
    InvalidRasterError,
    LocalImagerySource,
    RasterCatalog,
    RasterGrid,
    WmsImagerySource,
    build_imagery_source,
    coord1k_id,
    coord1k_tiles_for_grid,
    materialize_context,
    normalize_imagery_config,
)
from salabret_pipeline.preparation import fetch_context_ortho
from salabret_pipeline.types import Seed


def _write_raster(
    path: Path,
    *,
    value: int,
    transform: rasterio.Affine,
    width: int = 4,
    height: int = 2,
    crs: str | None = "EPSG:25831",
    mask: np.ndarray | None = None,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=width,
        height=height,
        count=3,
        dtype="uint8",
        crs=crs,
        transform=transform,
    ) as destination:
        destination.write(
            np.full((3, height, width), value, dtype=np.uint8)
        )
        if mask is not None:
            destination.write_mask(mask)


def test_catalog_recursively_discovers_and_spatially_queries_rasters(
    tmp_path: Path,
) -> None:
    """Catalog queries must return only intersecting recursive assets."""
    imagery_dir = tmp_path / "imagery"
    west = imagery_dir / "nested" / "west.tif"
    east = imagery_dir / "east.TIFF"
    _write_raster(west, value=10, transform=from_origin(0, 2, 1, 1))
    _write_raster(east, value=20, transform=from_origin(100, 2, 1, 1))
    (imagery_dir / "not-a-raster.txt").write_text("ignored", encoding="utf-8")
    catalog = RasterCatalog(tmp_path / "catalog.sqlite")

    refresh = catalog.refresh([imagery_dir])
    matches = catalog.query((0.25, 0.25, 1.75, 1.75), "EPSG:25831")

    assert refresh.added == 2
    assert refresh.updated == 0
    assert [record.path for record in matches] == [west.resolve()]


def test_catalog_refresh_uses_stats_and_reopens_only_changed_headers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An unchanged refresh must not read or reopen raster content."""
    imagery_dir = tmp_path / "imagery"
    raster_path = imagery_dir / "image.tif"
    _write_raster(raster_path, value=10, transform=from_origin(0, 2, 1, 1))
    catalog = RasterCatalog(tmp_path / "catalog.sqlite")
    catalog.refresh([imagery_dir])

    def unexpected_open(*args: object, **kwargs: object) -> None:
        raise AssertionError("unchanged raster header was reopened")

    monkeypatch.setattr(catalog_module.rasterio, "open", unexpected_open)
    refresh = catalog.refresh([imagery_dir])

    assert refresh.unchanged == 1
    assert refresh.added == refresh.updated == refresh.removed == 0


def test_catalog_refresh_updates_changed_and_removes_deleted_assets(
    tmp_path: Path,
) -> None:
    """Stat changes and removals must invalidate catalog records."""
    imagery_dir = tmp_path / "imagery"
    changed_path = imagery_dir / "changed.tif"
    deleted_path = imagery_dir / "deleted.tif"
    _write_raster(changed_path, value=10, transform=from_origin(0, 2, 1, 1))
    _write_raster(deleted_path, value=20, transform=from_origin(20, 2, 1, 1))
    catalog = RasterCatalog(tmp_path / "catalog.sqlite")
    catalog.refresh([imagery_dir])
    previous_mtime = changed_path.stat().st_mtime_ns

    _write_raster(changed_path, value=30, transform=from_origin(40, 2, 1, 1))
    os.utime(
        changed_path,
        ns=(previous_mtime + 1_000_000_000, previous_mtime + 1_000_000_000),
    )
    deleted_path.unlink()
    refresh = catalog.refresh([imagery_dir])

    assert refresh.updated == 1
    assert refresh.removed == 1
    assert catalog.query((0, 0, 4, 2), "EPSG:25831") == []
    assert [
        record.path
        for record in catalog.query((40, 0, 44, 2), "EPSG:25831")
    ] == [changed_path.resolve()]


def test_local_source_builds_deterministic_first_valid_mosaic(
    tmp_path: Path,
) -> None:
    """Lexically earlier valid pixels must win while masked gaps are filled."""
    imagery_dir = tmp_path / "imagery"
    first_mask = np.zeros((2, 4), dtype=np.uint8)
    first_mask[:, :2] = 255
    _write_raster(
        imagery_dir / "a-first.tif",
        value=10,
        transform=from_origin(0, 2, 1, 1),
        mask=first_mask,
    )
    _write_raster(
        imagery_dir / "b-second.tif",
        value=20,
        transform=from_origin(0, 2, 1, 1),
    )
    grid = RasterGrid(
        crs="EPSG:25831",
        transform=from_origin(0, 2, 1, 1),
        width=4,
        height=2,
    )
    source = LocalImagerySource(
        "local",
        [imagery_dir],
        tmp_path / "catalog.sqlite",
        resampling="nearest",
    )

    result = source.read(grid)

    assert np.all(result.data[:, :, :2] == 10)
    assert np.all(result.data[:, :, 2:] == 20)
    assert result.valid_mask.all()
    assert [Path(item["asset"]).name for item in result.contributors] == [
        "a-first.tif",
        "b-second.tif",
    ]


def test_materializer_never_fills_from_an_unselected_source(
    tmp_path: Path,
) -> None:
    """Insufficient selected coverage must fail instead of using another source."""
    first_dir = tmp_path / "first"
    second_dir = tmp_path / "second"
    first_mask = np.zeros((2, 4), dtype=np.uint8)
    first_mask[:, :2] = 255
    _write_raster(
        first_dir / "partial.tif",
        value=10,
        transform=from_origin(0, 2, 1, 1),
        mask=first_mask,
    )
    _write_raster(
        second_dir / "complete.tif",
        value=20,
        transform=from_origin(0, 2, 1, 1),
    )
    grid = RasterGrid(
        crs="EPSG:25831",
        transform=from_origin(0, 2, 1, 1),
        width=4,
        height=2,
    )
    config = normalize_imagery_config(
        {
            "source": "first",
            "crs": "EPSG:25831",
            "resolution_m": 1,
            "context_size_m": 4,
            "sources": [
                {
                    "type": "geotiff_collection",
                    "name": "first",
                    "folders": [str(first_dir)],
                    "catalog_path": str(tmp_path / "first.sqlite"),
                },
                {
                    "type": "geotiff_collection",
                    "name": "second",
                    "folders": [str(second_dir)],
                    "catalog_path": str(tmp_path / "second.sqlite"),
                },
            ],
        }
    )
    source = build_imagery_source(config, base_dir=tmp_path)
    output_path = tmp_path / "sample" / "context.tif"
    metadata_path = tmp_path / "sample" / "context.yaml"

    materialize_context(source, grid, output_path, metadata_path)

    with rasterio.open(output_path) as dataset:
        data = dataset.read()
        assert dataset.transform == grid.transform
        assert dataset.crs == grid.crs
    metadata = yaml.safe_load(metadata_path.read_text(encoding="utf-8"))
    assert metadata["cache_key"]["materialization_schema"] == 2
    assert np.all(data[:, :, :2] == 10)
    assert metadata["coverage"]["fraction"] == 0.5
    assert metadata["source"]["name"] == "first"
    assert [item["source"] for item in metadata["contributors"]] == ["first"]
    assert [item["pixel_count"] for item in metadata["contributors"]] == [4]
    with pytest.raises(RuntimeError, match="0.500000.*0.750000"):
        materialize_context(
            source,
            grid,
            tmp_path / "strict" / "context.tif",
            tmp_path / "strict" / "context.yaml",
            minimum_coverage=0.75,
        )


def test_materializer_enforces_configured_minimum_coverage(tmp_path: Path) -> None:
    """Partial imagery must fail clearly only when a higher minimum is set."""
    imagery_dir = tmp_path / "imagery"
    partial_mask = np.zeros((2, 4), dtype=np.uint8)
    partial_mask[:, :2] = 255
    _write_raster(
        imagery_dir / "partial.tif",
        value=10,
        transform=from_origin(0, 2, 1, 1),
        mask=partial_mask,
    )
    source = LocalImagerySource(
        "partial",
        [imagery_dir],
        tmp_path / "catalog.sqlite",
    )
    grid = RasterGrid(
        "EPSG:25831",
        from_origin(0, 2, 1, 1),
        width=4,
        height=2,
    )
    default_path = tmp_path / "default" / "context.tif"
    _, default_metadata = materialize_context(
        source,
        grid,
        default_path,
        tmp_path / "default" / "context.yaml",
    )

    assert default_metadata["coverage"]["fraction"] == 0.5
    with pytest.raises(RuntimeError, match="0.500000.*0.750000"):
        materialize_context(
            source,
            grid,
            tmp_path / "strict" / "context.tif",
            tmp_path / "strict" / "context.yaml",
            minimum_coverage=0.75,
        )
    assert not (tmp_path / "strict" / "context.tif").exists()


def test_materializer_reuses_pixels_when_only_provenance_metadata_changes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Attribution updates enrich a valid cache hit without reading imagery."""
    imagery_dir = tmp_path / "imagery"
    _write_raster(
        imagery_dir / "source.tif",
        value=10,
        transform=from_origin(0, 2, 1, 1),
    )
    source = LocalImagerySource(
        "local",
        [imagery_dir],
        tmp_path / "catalog.sqlite",
    )
    grid = RasterGrid(
        "EPSG:25831",
        from_origin(0, 2, 1, 1),
        width=4,
        height=2,
    )
    output_path = tmp_path / "cache" / "context.tif"
    metadata_path = tmp_path / "cache" / "context.yaml"
    materialize_context(
        source,
        grid,
        output_path,
        metadata_path,
        metadata={"provider": "ICGC", "product": "Ortofoto", "year": 2024},
    )

    def unexpected_read(*args: object, **kwargs: object) -> None:
        raise AssertionError("valid cached imagery was read again")

    monkeypatch.setattr(source, "read", unexpected_read)
    _, metadata = materialize_context(
        source,
        grid,
        output_path,
        metadata_path,
        metadata={
            "provider": "ICGC",
            "product": "Ortofoto",
            "year": 2024,
            "license": "CC-BY-4.0",
        },
    )

    assert metadata["license"] == "CC-BY-4.0"


@pytest.mark.parametrize("value", [-0.1, 1.1, float("nan"), True, "invalid"])
def test_imagery_rejects_invalid_minimum_coverage(
    value: object,
    tmp_path: Path,
) -> None:
    """Coverage thresholds must be finite numeric fractions."""
    with pytest.raises(ValueError, match="minimum_coverage"):
        normalize_imagery_config(
            {
                "crs": "EPSG:25831",
                "resolution_m": 1,
                "context_size_m": 4,
                "minimum_coverage": value,
                "service_url": "https://example.invalid/wms",
                "layer": "orthophoto",
            }
        )
    with pytest.raises(ValueError, match="minimum_coverage"):
        materialize_context(
            None,  # type: ignore[arg-type]
            RasterGrid(
                "EPSG:25831",
                from_origin(0, 1, 1, 1),
                width=1,
                height=1,
            ),
            tmp_path / "context.tif",
            tmp_path / "context.yaml",
            minimum_coverage=value,  # type: ignore[arg-type]
        )


def test_local_sources_can_share_one_catalog(tmp_path: Path) -> None:
    """Refreshing one source must not remove another source's catalog rows."""
    first_dir = tmp_path / "first"
    second_dir = tmp_path / "second"
    _write_raster(
        first_dir / "first.tif",
        value=10,
        transform=from_origin(0, 2, 1, 1),
    )
    _write_raster(
        second_dir / "second.tif",
        value=20,
        transform=from_origin(10, 2, 1, 1),
    )
    catalog_path = tmp_path / "shared.sqlite"
    first = LocalImagerySource("first", [first_dir], catalog_path)
    second = LocalImagerySource("second", [second_dir], catalog_path)
    first.refresh()
    second.refresh()
    first_grid = RasterGrid(
        "EPSG:25831", from_origin(0, 2, 1, 1), width=4, height=2
    )
    second_grid = RasterGrid(
        "EPSG:25831", from_origin(10, 2, 1, 1), width=4, height=2
    )

    assert np.all(first.read(first_grid).data == 10)
    assert np.all(second.read(second_grid).data == 20)


def test_local_source_queries_and_reprojects_across_crs(tmp_path: Path) -> None:
    """Catalog selection and reading must transform both bbox and pixels."""
    imagery_dir = tmp_path / "imagery"
    source_path = imagery_dir / "geographic.tif"
    source_transform = from_origin(1.0, 1.0, 0.01, 0.01)
    _write_raster(
        source_path,
        value=77,
        transform=source_transform,
        width=2,
        height=2,
        crs="EPSG:4326",
    )
    transformer = Transformer.from_crs(
        "EPSG:4326", "EPSG:3857", always_xy=True
    )
    minx, miny, maxx, maxy = transformer.transform_bounds(1.0, 0.98, 1.02, 1.0)
    grid = RasterGrid(
        crs="EPSG:3857",
        transform=from_origin(
            minx,
            maxy,
            (maxx - minx) / 2,
            (maxy - miny) / 2,
        ),
        width=2,
        height=2,
    )
    source = LocalImagerySource(
        "local",
        [imagery_dir],
        tmp_path / "catalog.sqlite",
        resampling="nearest",
    )

    result = source.read(grid)

    assert result.valid_mask.all()
    assert np.all(result.data == 77)
    assert Path(result.contributors[0]["asset"]) == source_path.resolve()


def test_catalog_rejects_missing_crs(tmp_path: Path) -> None:
    """Spatially invalid raster headers must not enter the catalog."""
    imagery_dir = tmp_path / "imagery"
    _write_raster(
        imagery_dir / "missing-crs.tif",
        value=1,
        transform=from_origin(10, 20, 1, 1),
        crs=None,
    )
    catalog = RasterCatalog(tmp_path / "catalog.sqlite")

    with pytest.raises(InvalidRasterError, match="no CRS"):
        catalog.refresh([imagery_dir])


def test_config_builds_only_the_explicit_wms_source(tmp_path: Path) -> None:
    """Configured alternatives remain unused unless explicitly selected."""
    config = {
        "source": "icgc-wms",
        "provider": "ICGC",
        "product": "Ortofoto",
        "year": 2024,
        "crs": "EPSG:25831",
        "resolution_m": 0.25,
        "context_size_m": 128,
        "timeout_s": 9,
        "sources": [
            {
                "type": "geotiff_collection",
                "name": "local-collection",
                "folders": ["orthophotos"],
                "catalog_path": "catalog.sqlite",
            },
            {
                "type": "wms",
                "name": "icgc-wms",
                "service_url": "https://example.invalid/wms",
                "layer": "orthophoto",
            },
        ],
    }

    normalized = normalize_imagery_config(config)
    source = build_imagery_source(normalized, base_dir=tmp_path)

    assert normalized["source"] == "icgc-wms"
    assert isinstance(source, WmsImagerySource)
    assert source.name == "icgc-wms"
    assert source.request_interval_s == 1.0
    assert source.max_width_px == 4096


def test_wms_source_preserves_getmap_request_and_exact_grid(
    tmp_path: Path,
) -> None:
    """WMS reads must retain legacy parameters and validate the response grid."""
    response_path = tmp_path / "response.tif"
    transform = from_origin(0, 32, 1, 1)
    _write_raster(
        response_path,
        value=55,
        transform=transform,
        width=32,
        height=32,
    )

    class Response:
        content = response_path.read_bytes()
        text = ""
        url = "https://example.invalid/wms?REQUEST=GetMap"

        @staticmethod
        def raise_for_status() -> None:
            return None

    class Session:
        params: dict[str, str] = {}

        def get(
            self,
            url: str,
            *,
            params: dict[str, str],
            timeout: tuple[float, float],
        ) -> Response:
            assert url == "https://example.invalid/wms"
            assert timeout == (10, 9)
            self.params = params
            return Response()

    session = Session()
    source = WmsImagerySource(
        "wms",
        "https://example.invalid/wms",
        "orthophoto",
        "EPSG:25831",
        timeout_s=9,
        session=session,  # type: ignore[arg-type]
    )
    grid = RasterGrid("EPSG:25831", transform, width=32, height=32)

    result = source.read(grid)

    assert np.all(result.data == 55)
    assert result.valid_mask.all()
    assert session.params == {
        "SERVICE": "WMS",
        "VERSION": "1.3.0",
        "REQUEST": "GetMap",
        "LAYERS": "orthophoto",
        "STYLES": "",
        "CRS": "EPSG:25831",
        "BBOX": "0.000,0.000,32.000,32.000",
        "WIDTH": "32",
        "HEIGHT": "32",
        "FORMAT": "image/tiff",
        "TRANSPARENT": "TRUE",
    }


def test_wms_source_uses_alpha_as_the_coverage_mask(tmp_path: Path) -> None:
    """Transparent pixels outside WMS coverage must remain invalid."""
    response_path = tmp_path / "transparent-response.tif"
    transform = from_origin(0, 32, 1, 1)
    with rasterio.open(
        response_path,
        "w",
        driver="GTiff",
        width=32,
        height=32,
        count=4,
        dtype="uint8",
        crs="EPSG:25831",
        transform=transform,
    ) as destination:
        destination.write(
            np.full((3, 32, 32), 255, dtype=np.uint8),
            indexes=(1, 2, 3),
        )
        destination.write(np.zeros((32, 32), dtype=np.uint8), indexes=4)

    class Response:
        content = response_path.read_bytes()
        text = ""
        url = "https://example.invalid/wms?REQUEST=GetMap"

        @staticmethod
        def raise_for_status() -> None:
            return None

    class Session:
        @staticmethod
        def get(*args: object, **kwargs: object) -> Response:
            return Response()

    source = WmsImagerySource(
        "wms",
        "https://alpha.example.invalid/wms",
        "orthophoto",
        "EPSG:25831",
        request_interval_s=0,
        session=Session(),  # type: ignore[arg-type]
    )

    result = source.read(RasterGrid("EPSG:25831", transform, 32, 32))

    assert not result.valid_mask.any()


def test_wms_source_paces_only_actual_network_reads(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A shared WMS source enforces a serial interval between request starts."""
    response_path = tmp_path / "response.tif"
    transform = from_origin(0, 32, 1, 1)
    _write_raster(
        response_path,
        value=55,
        transform=transform,
        width=32,
        height=32,
    )

    class Response:
        content = response_path.read_bytes()
        text = ""
        url = "https://example.invalid/wms?REQUEST=GetMap"

        @staticmethod
        def raise_for_status() -> None:
            return None

    class Session:
        calls = 0

        def get(self, *args: object, **kwargs: object) -> Response:
            self.calls += 1
            return Response()

    clock = iter((0.0, 0.0, 0.2, 1.0))
    sleeps: list[float] = []
    monkeypatch.setattr(wms_module.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(wms_module.time, "sleep", sleeps.append)
    session = Session()
    source = WmsImagerySource(
        "wms",
        "https://pace.example.invalid/wms",
        "orthophoto",
        "EPSG:25831",
        request_interval_s=1.0,
        session=session,  # type: ignore[arg-type]
    )
    grid = RasterGrid("EPSG:25831", transform, width=32, height=32)

    source.read(grid)
    source.read(grid)

    assert session.calls == 2
    assert sleeps == [pytest.approx(0.8)]


def test_wms_source_paces_each_retry_attempt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """HTTP retries must re-enter the source's global request limiter."""
    response_path = tmp_path / "response.tif"
    transform = from_origin(0, 32, 1, 1)
    _write_raster(
        response_path,
        value=55,
        transform=transform,
        width=32,
        height=32,
    )

    class Response:
        text = ""
        url = "https://example.invalid/wms?REQUEST=GetMap"

        def __init__(self, status_code: int) -> None:
            self.status_code = status_code
            self.content = response_path.read_bytes()
            self.headers: dict[str, str] = {}

        def raise_for_status(self) -> None:
            if self.status_code >= 400:
                raise RuntimeError(str(self.status_code))

    class Session:
        calls = 0

        def get(self, *args: object, **kwargs: object) -> Response:
            self.calls += 1
            return Response(503 if self.calls == 1 else 200)

    session = Session()
    source = WmsImagerySource(
        "wms",
        "https://example.invalid/wms",
        "orthophoto",
        "EPSG:25831",
        request_interval_s=0,
        retry_total=1,
        retry_backoff_factor_s=0,
        retry_jitter_s=0,
        session=session,  # type: ignore[arg-type]
    )
    slots: list[int] = []
    monkeypatch.setattr(source, "_wait_for_request_slot", lambda: slots.append(1))

    result = source.read(RasterGrid("EPSG:25831", transform, 32, 32))

    assert result.valid_mask.all()
    assert session.calls == 2
    assert slots == [1, 1]


def test_wms_source_blocks_offline_misses_and_oversized_requests() -> None:
    """Offline and dimension guards fail before issuing an HTTP request."""

    class Session:
        def get(self, *args: object, **kwargs: object) -> None:
            raise AssertionError("HTTP must not be called")

    grid = RasterGrid(
        "EPSG:25831",
        from_origin(0, 2, 1, 1),
        width=4,
        height=2,
    )
    offline = WmsImagerySource(
        "offline",
        "https://example.invalid/wms",
        "orthophoto",
        "EPSG:25831",
        offline=True,
        session=Session(),  # type: ignore[arg-type]
    )
    limited = WmsImagerySource(
        "limited",
        "https://example.invalid/wms",
        "orthophoto",
        "EPSG:25831",
        max_width_px=2,
        session=Session(),  # type: ignore[arg-type]
    )

    with pytest.raises(RuntimeError, match="offline.*not cached"):
        offline.read(grid)
    with pytest.raises(ValueError, match="exceeds configured maximum"):
        limited.read(grid)


def test_fetch_context_ortho_accepts_local_sources_config(tmp_path: Path) -> None:
    """Preparation integration must materialize the conventional context files."""
    imagery_dir = tmp_path / "imagery"
    _write_raster(
        imagery_dir / "context-source.tif",
        value=42,
        transform=from_origin(0, 4, 1, 1),
        width=8,
        height=4,
    )
    config = {
        "provider": "local-test",
        "product": "tiny ortho",
        "year": 2024,
        "crs": "EPSG:25831",
        "resolution_m": 1,
        "context_size_m": 4,
        "source": "test-folder",
        "sources": [
            {
                "type": "geotiff_collection",
                "name": "test-folder",
                "folders": [str(imagery_dir)],
                "catalog_path": str(tmp_path / "catalog.sqlite"),
                "resampling": "nearest",
            }
        ],
    }
    seed = Seed(sample_id="seed-1", source_fid=1, point=Point(2, 2))
    sample_dir = tmp_path / "sample"

    context_path, metadata = fetch_context_ortho(seed, config, sample_dir)

    assert context_path == sample_dir / "context.tif"
    assert (sample_dir / "context.yaml").exists()
    assert metadata["coverage"]["fraction"] == 1.0
    assert metadata["contributors"][0]["source"] == "test-folder"
    with rasterio.open(context_path) as dataset:
        assert np.all(dataset.read() == 42)

    expanded_path, expanded_metadata = fetch_context_ortho(
        seed,
        config,
        tmp_path / "expanded-sample",
        bounds=(0, 0, 8, 4),
    )
    assert expanded_metadata["bounds"] == [0.0, 0.0, 8.0, 4.0]
    with rasterio.open(expanded_path) as dataset:
        assert (dataset.width, dataset.height) == (8, 4)


def test_coord1k_identifiers_and_exact_boundaries() -> None:
    """Official IDs and half-open tile boundaries must be deterministic."""
    assert coord1k_id(200_000, 4_400_000) == "31TBE0000"
    assert coord1k_id(300_000, 4_500_000) == "31TCF0000"
    assert coord1k_id(599_000, 4_799_000) == "31TEH9999"
    grid = RasterGrid.from_bounds(
        (299_000, 4_499_000, 300_000, 4_500_000),
        crs="EPSG:25831",
        resolution=10,
    )

    tiles = coord1k_tiles_for_grid(grid, resolution_m=10)

    assert [tile.coord_1k for tile in tiles] == ["31TBE9999"]
    with pytest.raises(ValueError, match="official aligned grid"):
        coord1k_id(199_000, 4_400_000)


def test_coord1k_source_caches_full_tiles_and_mosaics_exact_grid(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Overlapping reads must reuse full official cells across target crops."""

    class Response:
        text = ""

        def __init__(self, content: bytes, url: str) -> None:
            self.content = content
            self.url = url

        @staticmethod
        def raise_for_status() -> None:
            return None

    class Session:
        def __init__(self) -> None:
            self.calls: list[dict[str, str]] = []

        def get(
            self,
            url: str,
            *,
            params: dict[str, str],
            timeout: tuple[float, float],
        ) -> Response:
            self.calls.append(dict(params))
            minx, miny, maxx, maxy = (
                float(value) for value in params["BBOX"].split(",")
            )
            width = int(params["WIDTH"])
            height = int(params["HEIGHT"])
            transform = from_origin(
                minx,
                maxy,
                (maxx - minx) / width,
                (maxy - miny) / height,
            )
            value = int((minx // 1000 + miny // 1000) % 200) + 1
            with rasterio.io.MemoryFile() as memory_file:
                with memory_file.open(
                    driver="GTiff",
                    width=width,
                    height=height,
                    count=3,
                    dtype="uint8",
                    crs="EPSG:25831",
                    transform=transform,
                ) as destination:
                    destination.write(
                        np.full((3, height, width), value, dtype=np.uint8)
                    )
                content = memory_file.read()
            return Response(content, f"{url}?REQUEST=GetMap")

    session = Session()
    source = Coord1kWmsImagerySource(
        "official-grid",
        "https://example.invalid/wms",
        "orthophoto",
        tmp_path / "shared-cache",
        tile_resolution_m=10,
        request_interval_s=0,
        session=session,
    )
    first_grid = RasterGrid.from_bounds(
        (300_100, 4_500_100, 300_300, 4_500_300),
        crs="EPSG:25831",
        resolution=10,
    )
    second_grid = RasterGrid.from_bounds(
        (300_600, 4_500_600, 300_900, 4_500_900),
        crs="EPSG:25831",
        resolution=10,
    )

    first = source.read(first_grid)
    second = source.read(second_grid)

    def unexpected_hash(_path: Path) -> str:
        raise AssertionError("unchanged tiles should trust their recorded stat")

    monkeypatch.setattr(cached_wms_module, "_sha256_file", unexpected_hash)
    reused_source = Coord1kWmsImagerySource(
        "official-grid",
        "https://example.invalid/wms",
        "orthophoto",
        tmp_path / "shared-cache",
        tile_resolution_m=10,
        request_interval_s=0,
        session=session,
    )
    third = reused_source.read(second_grid)

    assert first.data.shape == (3, 20, 20)
    assert second.data.shape == (3, 30, 30)
    assert first.valid_mask.all()
    assert second.valid_mask.all()
    assert np.array_equal(second.data, third.data)
    assert first.metadata["coord_1k_tiles"] == ["31TCF0000"]
    assert second.metadata["coord_1k_tiles"] == ["31TCF0000"]
    assert [item["coord_1k"] for item in first.contributors] == ["31TCF0000"]
    assert [item["coord_1k"] for item in second.contributors] == ["31TCF0000"]
    assert len(session.calls) == 1
    assert session.calls[0]["BBOX"] == (
        "300000.000,4500000.000,301000.000,4501000.000"
    )
    assert session.calls[0]["WIDTH"] == "100"
    assert session.calls[0]["HEIGHT"] == "100"
    assert len(list((tmp_path / "shared-cache").rglob("*.tif"))) == 1


def test_coord1k_source_does_not_cache_uniform_opaque_no_data(
    tmp_path: Path,
) -> None:
    """An opaque white service response cannot become reusable coverage."""

    class Response:
        text = ""
        url = "https://example.invalid/wms?REQUEST=GetMap"

        def __init__(self, content: bytes) -> None:
            self.content = content

        @staticmethod
        def raise_for_status() -> None:
            return None

    class Session:
        def get(
            self,
            _url: str,
            *,
            params: dict[str, str],
            timeout: tuple[float, float],
        ) -> Response:
            del timeout
            width = int(params["WIDTH"])
            height = int(params["HEIGHT"])
            minx, miny, maxx, maxy = (
                float(value) for value in params["BBOX"].split(",")
            )
            transform = from_origin(
                minx,
                maxy,
                (maxx - minx) / width,
                (maxy - miny) / height,
            )
            with rasterio.io.MemoryFile() as memory_file:
                with memory_file.open(
                    driver="GTiff",
                    width=width,
                    height=height,
                    count=3,
                    dtype="uint8",
                    crs="EPSG:25831",
                    transform=transform,
                ) as destination:
                    destination.write(
                        np.full((3, height, width), 255, dtype=np.uint8)
                    )
                return Response(memory_file.read())

    source = Coord1kWmsImagerySource(
        "official-grid",
        "https://example.invalid/wms",
        "orthophoto",
        tmp_path / "shared-cache",
        tile_resolution_m=10,
        transparent=False,
        request_interval_s=0,
        session=Session(),
    )
    grid = RasterGrid.from_bounds(
        (300_000, 4_500_000, 301_000, 4_501_000),
        crs="EPSG:25831",
        resolution=10,
    )

    with pytest.raises(RuntimeError, match="uniform no-data imagery"):
        source.read(grid)

    assert not list((tmp_path / "shared-cache").rglob("*.tif"))


def test_coord1k_source_reports_all_offline_cache_misses(tmp_path: Path) -> None:
    """Offline mode must identify every official tile required by a target."""
    source = Coord1kWmsImagerySource(
        "offline-grid",
        "https://example.invalid/wms",
        "orthophoto",
        tmp_path / "shared-cache",
        tile_resolution_m=10,
        offline=True,
    )
    grid = RasterGrid.from_bounds(
        (300_900, 4_500_100, 301_100, 4_500_900),
        crs="EPSG:25831",
        resolution=10,
    )

    with pytest.raises(RuntimeError, match="31TCF0000.*31TCF0100"):
        source.read(grid)


def test_coord1k_cache_identity_covers_request_semantics(tmp_path: Path) -> None:
    """Content settings rotate tiles but share one endpoint rate limiter."""
    transparent = Coord1kWmsImagerySource(
        "transparent",
        "https://EXAMPLE.invalid/wms?b=2&a=1",
        "orthophoto",
        tmp_path / "shared-cache",
        tile_resolution_m=10,
        transparent=True,
    )
    opaque = Coord1kWmsImagerySource(
        "opaque",
        "https://example.invalid/wms?a=1&b=2",
        "orthophoto",
        tmp_path / "shared-cache",
        tile_resolution_m=10,
        transparent=False,
    )

    assert transparent.source_fingerprint != opaque.source_fingerprint
    assert transparent.source_descriptor["cache_schema"] == 3
    assert transparent.wms.rate_limit_path == opaque.wms.rate_limit_path


def test_wms_metadata_redacts_credentials_without_colliding_caches(
    tmp_path: Path,
) -> None:
    """Secrets affect cache identity but never persisted source metadata."""
    first = Coord1kWmsImagerySource(
        "first",
        "https://User:Secret@example.invalid/wms?token=first&mode=rgb",
        "orthophoto",
        tmp_path / "shared-cache",
        tile_resolution_m=10,
    )
    second = Coord1kWmsImagerySource(
        "second",
        "https://user:secret@example.invalid/wms?token=first&mode=rgb",
        "orthophoto",
        tmp_path / "shared-cache",
        tile_resolution_m=10,
    )

    assert first.source_fingerprint != second.source_fingerprint
    assert first.source_descriptor["service_url"] == (
        "https://example.invalid/wms?mode=rgb&token=REDACTED"
    )
    assert "Secret" not in str(first.describe())
    assert "token=first" not in str(first.describe())
    assert first.wms.state(
        RasterGrid.from_bounds(
            (300_000, 4_500_000, 301_000, 4_501_000),
            crs="EPSG:25831",
            resolution=10,
        )
    )["service_url"].endswith("mode=rgb&token=REDACTED")
    assert wms_module.redact_url(
        "https://example.invalid/wms?client_secret=a&subscription-key=b"
    ) == (
        "https://example.invalid/wms?client_secret=REDACTED&"
        "subscription-key=REDACTED"
    )
    assert "signed-value" not in wms_module.redact_url(
        "https://example.invalid/wms?X-Amz-Signature=signed-value"
    )


def test_factory_builds_explicit_coord1k_shared_cache(tmp_path: Path) -> None:
    """The official cache remains an explicit source rather than WMS fallback."""
    config = normalize_imagery_config(
        {
            "source": "official-grid",
            "year": 2024,
            "crs": "EPSG:25831",
            "resolution_m": 0.25,
            "context_size_m": 128,
            "sources": [
                {
                    "type": "coord_1k_wms",
                    "name": "official-grid",
                    "service_url": "https://example.invalid/wms",
                    "layer": "orthophoto",
                    "cache_root": "shared-cache",
                }
            ],
        }
    )

    source = build_imagery_source(config, base_dir=tmp_path)

    assert isinstance(source, Coord1kWmsImagerySource)
    assert source.cache_root == (tmp_path / "shared-cache").resolve()
    assert source.tile_pixels == 4000
    assert config["sources"][0]["cache_revision"] == "2024"
