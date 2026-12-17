"""Explicit downloaded VRT inputs must survive reads, cache updates and transfer."""

from __future__ import annotations

from pathlib import Path
import shutil
import subprocess

import numpy as np
import pytest
import rasterio
from rasterio.shutil import copy as raster_copy
from rasterio.transform import from_origin

from salabret_pipeline.imagery import LocalImagerySource, RasterCatalog, RasterGrid
from salabret_pipeline.imagery.dependencies import raster_dependencies
from salabret_pipeline.project import initialize_project
from salabret_pipeline.transfer import export_project, import_project


def _raster(path: Path, value: int = 23) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with rasterio.open(path, "w", driver="GTiff", width=4, height=4, count=3,
                       dtype="uint8", crs="EPSG:25831", transform=from_origin(400000, 4600000, 1, 1)) as target:
        target.write(np.full((3, 4, 4), value, dtype="uint8"))


def test_explicit_vrt_reads_alpha_and_invalidates_when_a_tile_changes(tmp_path: Path) -> None:
    """A VRT file is an input itself; its unchanged XML cannot hide tile updates."""
    tile, vrt = tmp_path / "tile.tif", tmp_path / "mosaic.vrt"
    _raster(tile)
    subprocess.run(["gdalbuildvrt", "-addalpha", str(vrt), str(tile)], check=True, capture_output=True)
    assert RasterCatalog.discover([vrt]) == [vrt.resolve()]
    source = LocalImagerySource("downloaded", [vrt], tmp_path / "catalog.sqlite", resampling="nearest")
    grid = RasterGrid(crs="EPSG:25831", transform=from_origin(400000, 4600000, 1, 1), width=4, height=4)
    before = source.state(grid)
    result = source.read(grid)
    assert result.valid_mask.all()
    assert np.all(result.data == 23)
    with rasterio.open(tile, "r+") as target:
        target.write(np.full((3, 4, 4), 79, dtype="uint8"))
    assert source.state(grid) != before
    assert np.all(source.read(grid).data == 79)


def test_project_archive_carries_and_rewrites_external_vrt_dependencies(tmp_path: Path) -> None:
    """A project remains readable after both the original VRT and tiles disappear."""
    external = tmp_path / "original-disk"
    external.mkdir()
    tile, vrt = external / "tile.tif", external / "mosaic.vrt"
    _raster(tile)
    raster_copy(tile, vrt, driver="VRT")
    context = initialize_project("downloaded", projects_root=tmp_path / "source-projects")
    context = context.with_overrides({
        "paths": {"model_cache_dir": "sandbox/models"},
        "pipeline": {"imagery": {"sources": [{"type": "geotiff_collection", "name": "project-imagery",
            "folders": [str(vrt)], "catalog_path": "sandbox/cache/catalog.sqlite"}]}},
    })
    package = export_project(context, tmp_path / "downloaded.zip")
    shutil.rmtree(external)
    restored = import_project(package, tmp_path / "destination-projects")
    value = restored.pipeline_config["imagery"]["sources"][0]["folders"][0]
    raster = restored.resolve_path(value)
    assert all(path.is_relative_to(restored.root) for path in raster_dependencies(raster))
    with rasterio.open(raster) as source:
        assert np.all(source.read() == 23)


def test_native_window_receipt_names_only_intersecting_tiles(tmp_path: Path) -> None:
    """The per-window list isn't the inventory of the entire mosaic."""
    tiles = [tmp_path / f'tile-{i}.tif' for i in range(2)]
    for i, tile in enumerate(tiles):
        with rasterio.open(tile,'w',driver='GTiff',width=32,height=32,count=3,dtype='uint8',crs='EPSG:25831',
                           transform=from_origin(400000+32*i,4600000,1,1)) as ds:
            ds.write(np.full((3,32,32),50+i,dtype='uint8'))
    vrt = tmp_path / 'mosaic.vrt'
    subprocess.run(['gdalbuildvrt','-addalpha',str(vrt),*map(str,tiles)],check=True,capture_output=True)
    source = LocalImagerySource('ortho',[vrt],tmp_path/'index.sqlite'); source.begin_batch()
    grid = RasterGrid(crs='EPSG:25831',transform=from_origin(400008,4599992,1,1),width=8,height=8)
    assert source.read(grid).contributors[0]['window_sources'] == ['tile-0.tif']


def test_vrt_dependencies_respect_approved_roots_and_never_use_network(tmp_path: Path) -> None:
    """A VRT is a reference graph, not permission to read arbitrary local files."""
    approved = tmp_path / "approved"
    approved.mkdir()
    outside = tmp_path / "outside.tif"
    _raster(outside)
    vrt = approved / "mosaic.vrt"
    raster_copy(outside, vrt, driver="VRT")
    with pytest.raises(ValueError, match="outside approved"):
        raster_dependencies(vrt, allowed_roots=(approved,))
    vrt.write_text('<VRTDataset><VRTRasterBand><SimpleSource><SourceFilename>https://example.test/tile.tif</SourceFilename></SimpleSource></VRTRasterBand></VRTDataset>')
    with pytest.raises(ValueError, match="downloaded local files"):
        raster_dependencies(vrt)
