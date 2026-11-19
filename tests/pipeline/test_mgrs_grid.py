"""International grid identity, exact coverage and WMS cache integration."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import rasterio
import yaml
from pyproj import Transformer
from rasterio.transform import from_bounds

from salabret_pipeline.imagery import (
    Mgrs1kGrid, Mgrs1kWmsImagerySource, RasterGrid,
    build_imagery_source, normalize_imagery_config,
)


@pytest.mark.parametrize("lat,lon,epsg", [
    (41.1, 1.1, 32631), (40.7, -74.0, 32618),
    (35.7, 139.7, 32654), (-37.8, 144.9, 32755),
    (-22.9, -43.2, 32723), (85.0, 10.0, 32661),
    (-85.0, 10.0, 32761),
])
def test_cells_cover_points_across_hemispheres_and_poles(
    lat: float, lon: float, epsg: int,
) -> None:
    """Full 1 km cells retain their explicit CRS and contain the input point."""
    scheme = Mgrs1kGrid(f"EPSG:{epsg}")
    x, y = Transformer.from_crs(4326, epsg, always_xy=True).transform(lon, lat)
    west, south = math.floor(x / 1000) * 1000, math.floor(y / 1000) * 1000
    window = RasterGrid.from_bounds(
        (west, south, west + 1000, south + 1000),
        crs=scheme.crs, resolution=10,
    )

    cells = scheme.tiles_for_grid(window, resolution_m=10)

    assert len(cells) == 1
    cell = cells[0]
    assert cell.bounds == (west, south, west + 1000, south + 1000)
    assert cell.grid.crs.to_epsg() == epsg
    assert cell.grid.width == cell.grid.height == 100
    # mgrs 1.7 decodes low-precision references to their square centre.
    # Check that the identifier resolves to the actual projected square.
    import mgrs
    origin_lat, origin_lon = mgrs.MGRS().toLatLon(cell.tile_id)
    actual_x, actual_y = Transformer.from_crs(
        4326, epsg, always_xy=True
    ).transform(origin_lon, origin_lat)
    assert actual_x == pytest.approx(west + 500, abs=0.1)
    assert actual_y == pytest.approx(south + 500, abs=0.1)


def test_grid_has_known_tarragona_id_and_half_open_boundaries() -> None:
    """A window ending at a boundary must not acquire the next cell."""
    scheme = Mgrs1kGrid("EPSG:32631")
    assert scheme.tile_id(343000, 4552000) == "31TCF4352"
    window = RasterGrid.from_bounds(
        (343000, 4552000, 344000, 4553000),
        crs=scheme.crs, resolution=10,
    )
    assert [cell.tile_id for cell in scheme.tiles_for_grid(
        window, resolution_m=10
    )] == ["31TCF4352"]
    with pytest.raises(ValueError, match="aligned"):
        scheme.tile_id(343001, 4552000)
    with pytest.raises(ValueError, match="divide"):
        scheme.tiles_for_grid(window, resolution_m=0.3)


@pytest.mark.parametrize("crs", ["EPSG:25831", "EPSG:3035", "EPSG:3857", "EPSG:4326"])
def test_grid_rejects_implicit_datum_or_zone_conversion(crs: str) -> None:
    """A foreign datum/projection cannot be silently labelled WGS84 MGRS."""
    with pytest.raises(ValueError, match="explicit WGS84 UTM/UPS"):
        Mgrs1kGrid(crs)


class _Response:
    text = ""

    def __init__(self, content: bytes, url: str) -> None:
        self.content = content
        self.url = url

    def raise_for_status(self) -> None:
        return None


class _Session:
    def __init__(self, boundary: int) -> None:
        self.boundary = boundary
        self.calls: list[dict[str, str]] = []

    def get(
        self, url: str, *, params: dict[str, str], timeout: Any,
    ) -> _Response:
        del timeout
        self.calls.append(dict(params))
        bounds = tuple(float(value) for value in params["BBOX"].split(","))
        width, height = int(params["WIDTH"]), int(params["HEIGHT"])
        value = 11 if bounds[0] < self.boundary else 22
        with rasterio.io.MemoryFile() as memory:
            with memory.open(
                driver="GTiff", width=width, height=height, count=3,
                dtype="uint8", crs=params["CRS"],
                transform=from_bounds(*bounds, width, height),
            ) as dataset:
                dataset.write(np.full((3, height, width), value, dtype=np.uint8))
            return _Response(memory.read(), f"{url}?REQUEST=GetMap")


def test_southern_wms_cache_reads_across_cells_and_reuses_offline(
    tmp_path: Path,
) -> None:
    """The shared cache engine must work beyond the former Catalan extent."""
    crs = "EPSG:32755"
    west, south = 314000, 5814000
    session = _Session(west + 1000)
    source = Mgrs1kWmsImagerySource(
        "melbourne", "https://example.invalid/wms", "ortho", tmp_path,
        crs=crs, tile_resolution_m=10, request_interval_s=0, session=session,
    )
    window = RasterGrid.from_bounds(
        (west + 900, south + 100, west + 1100, south + 900),
        crs=crs, resolution=10,
    )
    read = source.read(window)
    assert read.valid_mask.all()
    assert np.all(read.data[:, :, :10] == 11)
    assert np.all(read.data[:, :, 10:] == 22)
    assert len(read.contributors) == len(session.calls) == 2
    assert all(call["CRS"] == crs for call in session.calls)
    assert all(call["WIDTH"] == "100" for call in session.calls)
    offline = Mgrs1kWmsImagerySource(
        "renamed", "https://example.invalid/wms", "ortho", tmp_path,
        crs=crs, tile_resolution_m=10, offline=True,
    )
    np.testing.assert_array_equal(offline.read(window).data, read.data)
    assert source.source_fingerprint == offline.source_fingerprint
    metadata = yaml.safe_load(next(source.namespace.rglob("*.yaml")).read_text())
    assert metadata["source"]["grid"]["hemisphere"] == "S"
    assert metadata["source"]["grid"]["system"] == "mgrs"
    assert metadata["mgrs"].startswith("55H")


def test_factory_preserves_explicit_grid_identity_and_offline_misses(
    tmp_path: Path,
) -> None:
    """Grid CRS participates in the cache identity and missing cells are clear."""
    config = normalize_imagery_config({
        "source": "global", "year": 2024, "crs": "EPSG:32618",
        "resolution_m": 10, "context_size_m": 128,
        "sources": [{
            "type": "mgrs_1k_wms", "name": "global",
            "service_url": "https://example.invalid/wms", "layer": "ortho",
            "cache_root": "cache", "offline": True,
        }],
    })
    source = build_imagery_source(config, base_dir=tmp_path)
    assert isinstance(source, Mgrs1kWmsImagerySource)
    window = RasterGrid.from_bounds(
        (580900, 4500100, 581100, 4500900), crs="EPSG:32618", resolution=10,
    )
    ids = source.state(window)["tiles"]
    assert len(ids) == 2
    with pytest.raises(RuntimeError) as error:
        source.read(window)
    assert all(tile_id in str(error.value) for tile_id in ids)
    other = Mgrs1kWmsImagerySource(
        "global", "https://example.invalid/wms", "ortho", tmp_path / "cache",
        crs="EPSG:32718", tile_resolution_m=10, cache_revision="2024",
    )
    assert source.source_fingerprint != other.source_fingerprint
