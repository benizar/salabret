"""International one-kilometre MGRS cells in an explicit WGS84 UTM/UPS CRS."""

from __future__ import annotations

import math
from typing import Any

import mgrs
from pyproj import Transformer
from rasterio.crs import CRS
from rasterio.warp import transform_bounds

from .grid import RasterGrid
from .tile_grid import GridTile


class Mgrs1kGrid:
    """Enumerate full kilometre cells without inferring a zone or a datum."""

    tile_size_m = 1000

    def __init__(self, crs: str | CRS) -> None:
        """Require WGS84 UTM north/south or UPS north/south explicitly."""
        self.crs = CRS.from_user_input(crs)
        epsg = self.crs.to_epsg()
        if epsg is None or not (
            32601 <= epsg <= 32660 or 32701 <= epsg <= 32760
            or epsg in (32661, 32761)
        ):
            raise ValueError(
                "MGRS requires an explicit WGS84 UTM/UPS source CRS "
                "(EPSG:32601–32660, 32701–32760, 32661 or 32761)"
            )
        self.zone = None if epsg in (32661, 32761) else epsg % 100
        self.hemisphere = "N" if epsg < 32700 else "S"
        self._geographic = Transformer.from_crs(
            self.crs, "EPSG:4326", always_xy=True
        )
        self._mgrs = mgrs.MGRS()

    def describe(self) -> dict[str, Any]:
        """Return a provider-independent, unambiguous cache grid identity."""
        return {
            "system": "mgrs", "tile_size_m": self.tile_size_m,
            "datum": "WGS84", "crs": self.crs.to_string(),
            "zone": self.zone, "hemisphere": self.hemisphere,
            "cell_geometry": "full_projected_square",
            "identifier_reference": "cell_centre",
        }

    def tile_id(self, west: int, south: int) -> str:
        """Encode the centre of a complete aligned cell at 1 km precision."""
        if any(
            isinstance(value, bool) or not isinstance(value, int)
            or value % self.tile_size_m
            for value in (west, south)
        ):
            raise ValueError("MGRS cell origins must be aligned integer kilometres")
        east, north = west + 500, south + 500
        lon, lat = self._geographic.transform(east, north)
        if not math.isfinite(lon) or not math.isfinite(lat):
            raise ValueError("MGRS cell is outside the selected UTM/UPS domain")
        if self.zone is not None:
            if not (100000 <= west < 900000 and 0 <= south < 10000000
                    and -80 <= lat <= 84):
                raise ValueError("MGRS cell is outside the selected UTM domain")
            # Force the configured zone; a geographic conversion must not silently
            # move an edge cell to a neighbouring UTM zone.
            return self._mgrs.UTMToMGRS(
                self.zone, self.hemisphere, east, north, MGRSPrecision=2
            )
        polar = lat >= 84 if self.hemisphere == "N" else lat <= -80
        if not (polar and 0 <= west < 4000000 and 0 <= south < 4000000):
            raise ValueError("MGRS cell is outside the selected UPS domain")
        return self._mgrs.toMGRS(lat, lon, MGRSPrecision=2)

    def tiles_for_grid(
        self, grid: RasterGrid, *, resolution_m: float
    ) -> tuple[GridTile, ...]:
        """Cover a raster window with complete cells in this configured CRS."""
        if (isinstance(resolution_m, bool) or not math.isfinite(resolution_m)
                or resolution_m <= 0 or not math.isclose(
                    1000 / resolution_m, round(1000 / resolution_m), abs_tol=1e-8
                )):
            raise ValueError("MGRS tile resolution must divide 1000 metres exactly")
        bounds = grid.bounds if grid.crs == self.crs else transform_bounds(
            grid.crs, self.crs, *grid.bounds, densify_pts=21
        )
        if not all(math.isfinite(value) for value in bounds):
            raise ValueError("Cannot transform the window into the MGRS source CRS")
        minx, miny, maxx, maxy = bounds
        tiles: list[GridTile] = []
        for south in range(math.floor(miny / 1000) * 1000,
                           math.ceil(maxy / 1000) * 1000, 1000):
            for west in range(math.floor(minx / 1000) * 1000,
                              math.ceil(maxx / 1000) * 1000, 1000):
                tiles.append(GridTile(
                    tile_id=self.tile_id(west, south), west=west, south=south,
                    grid=RasterGrid.from_bounds(
                        (west, south, west + 1000, south + 1000),
                        crs=self.crs, resolution=resolution_m,
                    ),
                ))
        return tuple(tiles)
