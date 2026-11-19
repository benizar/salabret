"""Repository-shared WMS cache aligned to the official ICGC 1 km grid."""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import rasterio
from rasterio.warp import transform_bounds

from .grid import RasterGrid
from .cached_wms import CachedWmsImagerySource


COORD1K_CRS = rasterio.crs.CRS.from_epsg(25831)
COORD1K_TILE_SIZE_M = 1000
COORD1K_EXTENT = (200_000, 4_400_000, 600_000, 4_800_000)


@dataclass(frozen=True)
class Coord1kTile:
    """One cell in the official ICGC ``COORD_1K`` grid."""

    coord_1k: str
    west: int
    south: int
    grid: RasterGrid

    @property
    def tile_id(self) -> str:
        """Return the legacy identifier through the common cache contract."""
        return self.coord_1k

    @property
    def bounds(self) -> tuple[float, float, float, float]:
        """Return the cell bounds in EPSG:25831."""
        return self.grid.bounds


def coord1k_id(west: int, south: int) -> str:
    """Return the official ``COORD_1K`` identifier for a cell origin."""
    if (
        isinstance(west, bool)
        or isinstance(south, bool)
        or not isinstance(west, int)
        or not isinstance(south, int)
        or west % COORD1K_TILE_SIZE_M
        or south % COORD1K_TILE_SIZE_M
        or not COORD1K_EXTENT[0] <= west < COORD1K_EXTENT[2]
        or not COORD1K_EXTENT[1] <= south < COORD1K_EXTENT[3]
    ):
        raise ValueError("COORD_1K origin is outside the official aligned grid")
    column = {2: "B", 3: "C", 4: "D", 5: "E"}[west // 100_000]
    row = {44: "E", 45: "F", 46: "G", 47: "H"}[south // 100_000]
    return (
        f"31T{column}{row}"
        f"{(west // COORD1K_TILE_SIZE_M) % 100:02d}"
        f"{(south // COORD1K_TILE_SIZE_M) % 100:02d}"
    )


def coord1k_tiles_for_grid(
    grid: RasterGrid,
    *,
    resolution_m: float,
) -> tuple[Coord1kTile, ...]:
    """Enumerate official cells intersecting a target raster grid."""
    if grid.crs == COORD1K_CRS:
        bounds = grid.bounds
    else:
        bounds = transform_bounds(grid.crs, COORD1K_CRS, *grid.bounds, densify_pts=21)
    minx, miny, maxx, maxy = bounds
    domain_minx, domain_miny, domain_maxx, domain_maxy = COORD1K_EXTENT
    first_west = max(
        domain_minx,
        math.floor(minx / COORD1K_TILE_SIZE_M) * COORD1K_TILE_SIZE_M,
    )
    first_south = max(
        domain_miny,
        math.floor(miny / COORD1K_TILE_SIZE_M) * COORD1K_TILE_SIZE_M,
    )
    stop_west = min(
        domain_maxx,
        math.ceil(maxx / COORD1K_TILE_SIZE_M) * COORD1K_TILE_SIZE_M,
    )
    stop_south = min(
        domain_maxy,
        math.ceil(maxy / COORD1K_TILE_SIZE_M) * COORD1K_TILE_SIZE_M,
    )
    if first_west >= stop_west or first_south >= stop_south:
        return ()
    tiles: list[Coord1kTile] = []
    for south in range(first_south, stop_south, COORD1K_TILE_SIZE_M):
        for west in range(first_west, stop_west, COORD1K_TILE_SIZE_M):
            tiles.append(
                Coord1kTile(
                    coord_1k=coord1k_id(west, south),
                    west=west,
                    south=south,
                    grid=RasterGrid.from_bounds(
                        (
                            west,
                            south,
                            west + COORD1K_TILE_SIZE_M,
                            south + COORD1K_TILE_SIZE_M,
                        ),
                        crs=COORD1K_CRS,
                        resolution=resolution_m,
                    ),
                )
            )
    return tuple(tiles)


class Coord1kGrid:
    """Legacy ICGC grid adapter for existing project configurations."""

    crs = COORD1K_CRS
    tile_size_m = COORD1K_TILE_SIZE_M

    def describe(self) -> dict[str, Any]:
        """Return the exact legacy grid definition."""
        return {"system": "icgc_coord_1k", "crs": self.crs.to_string(),
                "tile_size_m": self.tile_size_m, "extent": list(COORD1K_EXTENT)}

    def tiles_for_grid(
        self, grid: RasterGrid, *, resolution_m: float
    ) -> tuple[Coord1kTile, ...]:
        """Enumerate cells using the unchanged legacy grid algorithm."""
        return coord1k_tiles_for_grid(grid, resolution_m=resolution_m)


class Coord1kWmsImagerySource(CachedWmsImagerySource):
    """Read legacy COORD_1K configurations through the shared cache engine."""

    source_type = "coord_1k_wms"
    tile_id_key = "coord_1k"
    tiles_key = "coord_1k_tiles"
    cache_label = "COORD_1K"
    include_grid_descriptor = False

    def __init__(
        self, name: str, service_url: str, layer: str, cache_root: Path,
        **kwargs: Any,
    ) -> None:
        """Initialize the compatible legacy source without downloading imagery."""
        super().__init__(name, service_url, layer, cache_root,
                         grid_scheme=Coord1kGrid(), **kwargs)
