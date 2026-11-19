"""Provider-independent contracts for reusable imagery cache cells."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from rasterio.crs import CRS

from .grid import RasterGrid


@dataclass(frozen=True)
class GridTile:
    """One complete square cell in its explicitly selected projected CRS."""

    tile_id: str
    west: int
    south: int
    grid: RasterGrid

    @property
    def bounds(self) -> tuple[float, float, float, float]:
        """Return the projected bounds of the complete cell."""
        return self.grid.bounds


class TileGrid(Protocol):
    """Describe cell identity and enumerate cells without fetching imagery."""

    crs: CRS
    tile_size_m: int

    def describe(self) -> dict[str, Any]:
        """Return the stable grid identity included in a cache namespace."""
        ...

    def tiles_for_grid(
        self, grid: RasterGrid, *, resolution_m: float
    ) -> tuple[GridTile, ...]:
        """Return complete cells intersecting a requested raster grid."""
        ...
