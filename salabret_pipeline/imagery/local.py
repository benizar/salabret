"""Local catalog-backed raster imagery source."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable

import numpy as np
import rasterio
from rasterio.enums import ColorInterp, Resampling
from rasterio.vrt import WarpedVRT

from .base import ImageryRead, ImagerySource
from .catalog import CatalogRefresh, RasterCatalog, RasterRecord
from .grid import RasterGrid
from .dependencies import raster_dependencies


_RESAMPLING = {
    "nearest": Resampling.nearest,
    "bilinear": Resampling.bilinear,
    "cubic": Resampling.cubic,
}


class LocalImagerySource(ImagerySource):
    """Mosaic recursively discovered local rasters in deterministic order."""

    def __init__(
        self,
        name: str,
        folders: Iterable[Path],
        catalog_path: Path,
        *,
        resampling: str = "bilinear",
    ) -> None:
        """Initialize and refresh a local raster source."""
        super().__init__(name)
        self.folders = tuple(folder.resolve() for folder in folders)
        if not self.folders:
            raise ValueError("Local imagery source requires at least one folder")
        if resampling not in _RESAMPLING:
            raise ValueError(f"Unsupported local imagery resampling: {resampling}")
        self.resampling = resampling
        self.catalog = RasterCatalog(catalog_path)
        self.last_refresh = self.catalog.refresh(self.folders)

    def refresh(self) -> CatalogRefresh:
        """Incrementally refresh local raster headers."""
        self.last_refresh = self.catalog.refresh(self.folders)
        return self.last_refresh

    def describe(self) -> dict[str, Any]:
        """Return local source configuration metadata."""
        return {
            "name": self.name,
            "type": "geotiff_collection",
            "folders": [str(folder) for folder in self.folders],
            "catalog_path": str(self.catalog.path),
            "resampling": self.resampling,
        }

    def _records(self, grid: RasterGrid) -> list[RasterRecord]:
        records = [
            record
            for record in self.catalog.query(grid.bounds, grid.crs)
            if any(
                record.path.is_relative_to(folder) for folder in self.folders
            )
        ]
        folder_order = {
            folder: index for index, folder in enumerate(self.folders)
        }

        def key(record: RasterRecord) -> tuple[int, str]:
            priorities = [
                index
                for folder, index in folder_order.items()
                if record.path.is_relative_to(folder)
            ]
            priority = min(priorities) if priorities else len(folder_order)
            return priority, str(record.path)

        return sorted(records, key=key)

    def state(self, grid: RasterGrid) -> dict[str, Any]:
        """Return candidate file stats for cache invalidation."""
        return {
            "source": self.describe(),
            "rasters": [
                {
                    **record.state_dict(),
                    "dependencies": [
                        {"path": str(path), "size": path.stat().st_size,
                         "mtime_ns": path.stat().st_mtime_ns}
                        for path in raster_dependencies(record.path)
                    ],
                }
                for record in self._records(grid)
            ],
        }

    def read(self, grid: RasterGrid) -> ImageryRead:
        """Reproject candidate rasters and retain the first valid pixel."""
        records = self._records(grid)
        if not records:
            return ImageryRead.empty(grid)
        dtype = np.result_type(*[np.dtype(record.dtype) for record in records])
        mosaic = np.zeros((3, grid.height, grid.width), dtype=dtype)
        valid = np.zeros((grid.height, grid.width), dtype=bool)
        contributor_index = np.full(
            (grid.height, grid.width), -1, dtype=np.int32
        )
        contributors: list[dict[str, Any]] = []

        for record in records:
            if valid.all():
                break
            raster_dependencies(record.path)
            with rasterio.open(record.path) as source:
                with WarpedVRT(
                    source,
                    crs=grid.crs,
                    transform=grid.transform,
                    width=grid.width,
                    height=grid.height,
                    resampling=_RESAMPLING[self.resampling],
                    add_alpha=ColorInterp.alpha not in source.colorinterp,
                ) as reprojected_source:
                    reprojected_data = reprojected_source.read(
                        indexes=(1, 2, 3)
                    )
                    target_valid = (
                        reprojected_source.read(reprojected_source.count) > 0
                    )
                take = target_valid & ~valid
                if not np.any(take):
                    continue
                mosaic[:, take] = reprojected_data[:, take]
                index = len(contributors)
                contributor_index[take] = index
                valid[take] = True
                contributors.append(
                    {
                        "source": self.name,
                        "type": "geotiff_collection",
                        "asset": str(record.path),
                    }
                )

        return ImageryRead(
            data=mosaic,
            valid_mask=valid,
            contributor_index=contributor_index,
            contributors=tuple(contributors),
            metadata={},
        )
