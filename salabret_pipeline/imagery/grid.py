"""Exact target raster grid definitions."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from affine import Affine
from rasterio.crs import CRS


@dataclass(frozen=True)
class RasterGrid:
    """A raster's exact CRS, affine transform, width, and height."""

    crs: CRS | str
    transform: Affine
    width: int
    height: int

    def __post_init__(self) -> None:
        """Normalize and validate the grid definition."""
        object.__setattr__(self, "crs", CRS.from_user_input(self.crs))
        if self.width <= 0 or self.height <= 0:
            raise ValueError("Raster grid dimensions must be positive")
        coefficients = (
            self.transform.a,
            self.transform.b,
            self.transform.c,
            self.transform.d,
            self.transform.e,
            self.transform.f,
        )
        if not all(math.isfinite(value) for value in coefficients):
            raise ValueError("Raster grid transform must contain finite values")
        determinant = (
            self.transform.a * self.transform.e
            - self.transform.b * self.transform.d
        )
        if math.isclose(determinant, 0.0, abs_tol=1e-15):
            raise ValueError("Raster grid transform must be invertible")

    @classmethod
    def from_bounds(
        cls,
        bounds: tuple[float, float, float, float],
        *,
        crs: CRS | str,
        resolution: float,
    ) -> "RasterGrid":
        """Create a north-up square-pixel grid from exactly aligned bounds."""
        minx, miny, maxx, maxy = bounds
        if not math.isfinite(resolution) or resolution <= 0:
            raise ValueError("Raster grid resolution must be positive")
        if not all(math.isfinite(value) for value in bounds):
            raise ValueError("Raster grid bounds must contain finite values")
        if minx >= maxx or miny >= maxy:
            raise ValueError("Raster grid bounds must have positive area")
        width_value = (maxx - minx) / resolution
        height_value = (maxy - miny) / resolution
        width = round(width_value)
        height = round(height_value)
        if not math.isclose(width_value, width, rel_tol=0.0, abs_tol=1e-8):
            raise ValueError("Raster grid width is not an exact pixel multiple")
        if not math.isclose(height_value, height, rel_tol=0.0, abs_tol=1e-8):
            raise ValueError("Raster grid height is not an exact pixel multiple")
        return cls(
            crs=crs,
            transform=Affine(resolution, 0.0, minx, 0.0, -resolution, maxy),
            width=width,
            height=height,
        )

    @property
    def bounds(self) -> tuple[float, float, float, float]:
        """Return bounds derived from the exact transform and dimensions."""
        corners = (
            self.transform * (0, 0),
            self.transform * (self.width, 0),
            self.transform * (0, self.height),
            self.transform * (self.width, self.height),
        )
        x_values = [point[0] for point in corners]
        y_values = [point[1] for point in corners]
        return min(x_values), min(y_values), max(x_values), max(y_values)

    @property
    def pixel_count(self) -> int:
        """Return the number of pixels in the grid."""
        return self.width * self.height

    def to_dict(self) -> dict[str, Any]:
        """Return a stable metadata representation of the grid."""
        return {
            "crs": self.crs.to_string(),
            "transform": [
                self.transform.a,
                self.transform.b,
                self.transform.c,
                self.transform.d,
                self.transform.e,
                self.transform.f,
            ],
            "width": self.width,
            "height": self.height,
            "bounds": list(self.bounds),
        }
