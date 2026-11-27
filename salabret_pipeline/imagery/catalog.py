"""Incremental SQLite metadata catalog for local raster imagery."""

from __future__ import annotations

import json
import math
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

import rasterio
from .dependencies import raster_dependencies
from pyproj import Transformer
from rasterio.crs import CRS


RASTER_EXTENSIONS = frozenset(
    {".tif", ".tiff", ".vrt", ".jp2", ".img", ".png", ".jpg", ".jpeg"}
)


class InvalidRasterError(ValueError):
    """Raised when a discovered raster lacks valid spatial metadata."""


@dataclass(frozen=True)
class CatalogRefresh:
    """Counts from one incremental catalog refresh."""

    added: int
    updated: int
    removed: int
    unchanged: int


@dataclass(frozen=True)
class RasterRecord:
    """Header metadata needed to select and read one raster."""

    path: Path
    size: int
    mtime_ns: int
    crs_wkt: str
    bounds: tuple[float, float, float, float]
    width: int
    height: int
    count: int
    dtype: str
    transform: tuple[float, float, float, float, float, float]

    @property
    def crs(self) -> CRS:
        """Return the parsed raster CRS."""
        return CRS.from_wkt(self.crs_wkt)

    def state_dict(self) -> dict[str, int | str]:
        """Return stat fields used for materialization cache invalidation."""
        return {
            "path": str(self.path),
            "size": self.size,
            "mtime_ns": self.mtime_ns,
        }


@dataclass(frozen=True)
class _InspectedRaster:
    path: Path
    size: int
    mtime_ns: int
    crs_wkt: str
    bounds: tuple[float, float, float, float]
    wgs84_bounds: tuple[float, float, float, float]
    width: int
    height: int
    count: int
    dtype: str
    transform_json: str


class RasterCatalog:
    """A stat-invalidated raster-header catalog with a WGS84 RTree."""

    def __init__(self, path: Path) -> None:
        """Open or create a catalog at ``path``."""
        self.path = path.resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def _initialize(self) -> None:
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS rasters (
                    id INTEGER PRIMARY KEY,
                    path TEXT NOT NULL UNIQUE,
                    size INTEGER NOT NULL,
                    mtime_ns INTEGER NOT NULL,
                    crs_wkt TEXT NOT NULL,
                    minx REAL NOT NULL,
                    miny REAL NOT NULL,
                    maxx REAL NOT NULL,
                    maxy REAL NOT NULL,
                    wgs_minx REAL NOT NULL,
                    wgs_miny REAL NOT NULL,
                    wgs_maxx REAL NOT NULL,
                    wgs_maxy REAL NOT NULL,
                    width INTEGER NOT NULL,
                    height INTEGER NOT NULL,
                    band_count INTEGER NOT NULL,
                    dtype TEXT NOT NULL,
                    transform_json TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_rasters_stats
                    ON rasters(path, size, mtime_ns);
                CREATE INDEX IF NOT EXISTS idx_rasters_wgs_bbox
                    ON rasters(wgs_minx, wgs_maxx, wgs_miny, wgs_maxy);
                CREATE VIRTUAL TABLE IF NOT EXISTS raster_bounds USING rtree(
                    id, minx, maxx, miny, maxy
                );
                """
            )

    @staticmethod
    def discover(folders: Iterable[Path]) -> list[Path]:
        """Discover explicit raster files or recursively scan local directories."""
        discovered: set[Path] = set()
        for folder in folders:
            resolved = folder.resolve()
            if resolved.is_file():
                if resolved.suffix.lower() not in RASTER_EXTENSIONS:
                    raise ValueError(f"Unsupported local raster format: {resolved}")
                discovered.add(resolved)
                continue
            if not resolved.is_dir():
                raise FileNotFoundError(f"Imagery input not found: {resolved}")
            for candidate in resolved.rglob("*"):
                if (
                    candidate.is_file()
                    and candidate.suffix.lower() in RASTER_EXTENSIONS
                ):
                    discovered.add(candidate.resolve())
        return sorted(discovered, key=lambda item: str(item))

    @staticmethod
    def _inspect(path: Path, size: int, mtime_ns: int) -> _InspectedRaster:
        raster_dependencies(path)
        try:
            with rasterio.open(path) as dataset:
                if dataset.crs is None:
                    raise InvalidRasterError(f"Raster has no CRS: {path}")
                if dataset.width <= 0 or dataset.height <= 0:
                    raise InvalidRasterError(
                        f"Raster has invalid dimensions: {path}"
                    )
                if dataset.count < 3:
                    raise InvalidRasterError(
                        f"Raster must contain at least three bands: {path}"
                    )
                transform = dataset.transform
                coefficients = (
                    transform.a,
                    transform.b,
                    transform.c,
                    transform.d,
                    transform.e,
                    transform.f,
                )
                determinant = transform.a * transform.e - transform.b * transform.d
                if not all(math.isfinite(value) for value in coefficients):
                    raise InvalidRasterError(
                        f"Raster has a non-finite transform: {path}"
                    )
                if math.isclose(determinant, 0.0, abs_tol=1e-15):
                    raise InvalidRasterError(
                        f"Raster has a non-invertible transform: {path}"
                    )
                bounds = tuple(float(value) for value in dataset.bounds)
                if not all(math.isfinite(value) for value in bounds):
                    raise InvalidRasterError(
                        f"Raster has non-finite bounds: {path}"
                    )
                if bounds[0] >= bounds[2] or bounds[1] >= bounds[3]:
                    raise InvalidRasterError(f"Raster has invalid bounds: {path}")
                transformer = Transformer.from_crs(
                    dataset.crs, "EPSG:4326", always_xy=True
                )
                wgs84_bounds = transformer.transform_bounds(
                    *bounds, densify_pts=21
                )
                if not all(math.isfinite(value) for value in wgs84_bounds):
                    raise InvalidRasterError(
                        f"Raster bounds cannot be transformed to WGS84: {path}"
                    )
                return _InspectedRaster(
                    path=path,
                    size=size,
                    mtime_ns=mtime_ns,
                    crs_wkt=dataset.crs.to_wkt(),
                    bounds=bounds,
                    wgs84_bounds=tuple(float(value) for value in wgs84_bounds),
                    width=dataset.width,
                    height=dataset.height,
                    count=dataset.count,
                    dtype=dataset.dtypes[0],
                    transform_json=json.dumps(coefficients),
                )
        except InvalidRasterError:
            raise
        except (OSError, rasterio.errors.RasterioError, ValueError) as error:
            raise InvalidRasterError(f"Cannot index raster {path}: {error}") from error

    def refresh(self, folders: Iterable[Path]) -> CatalogRefresh:
        """Scan folders and reopen only added or stat-changed raster headers."""
        resolved_folders = tuple(folder.resolve() for folder in folders)
        paths = self.discover(resolved_folders)
        stats = {path: path.stat() for path in paths}
        with self._connect() as connection:
            existing_rows = connection.execute(
                "SELECT id, path, size, mtime_ns FROM rasters"
            ).fetchall()
        existing = {Path(row["path"]): row for row in existing_rows}
        current_paths = set(paths)
        managed_paths = {
            path
            for path in existing
            if any(path.is_relative_to(folder) for folder in resolved_folders)
        }
        removed_paths = managed_paths.difference(current_paths)
        changed: list[_InspectedRaster] = []
        added = 0
        updated = 0
        unchanged = 0
        for path in paths:
            stat = stats[path]
            previous = existing.get(path)
            if (
                previous is not None
                and previous["size"] == stat.st_size
                and previous["mtime_ns"] == stat.st_mtime_ns
            ):
                unchanged += 1
                continue
            changed.append(self._inspect(path, stat.st_size, stat.st_mtime_ns))
            if previous is None:
                added += 1
            else:
                updated += 1

        with self._connect() as connection:
            for path in removed_paths:
                raster_id = int(existing[path]["id"])
                connection.execute(
                    "DELETE FROM raster_bounds WHERE id = ?", (raster_id,)
                )
                connection.execute("DELETE FROM rasters WHERE id = ?", (raster_id,))
            for item in changed:
                previous = existing.get(item.path)
                values = (
                    str(item.path),
                    item.size,
                    item.mtime_ns,
                    item.crs_wkt,
                    *item.bounds,
                    *item.wgs84_bounds,
                    item.width,
                    item.height,
                    item.count,
                    item.dtype,
                    item.transform_json,
                )
                if previous is None:
                    cursor = connection.execute(
                        """
                        INSERT INTO rasters (
                            path, size, mtime_ns, crs_wkt,
                            minx, miny, maxx, maxy,
                            wgs_minx, wgs_miny, wgs_maxx, wgs_maxy,
                            width, height, band_count, dtype, transform_json
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        values,
                    )
                    raster_id = int(cursor.lastrowid)
                else:
                    raster_id = int(previous["id"])
                    connection.execute(
                        """
                        UPDATE rasters SET
                            path = ?, size = ?, mtime_ns = ?, crs_wkt = ?,
                            minx = ?, miny = ?, maxx = ?, maxy = ?,
                            wgs_minx = ?, wgs_miny = ?, wgs_maxx = ?, wgs_maxy = ?,
                            width = ?, height = ?, band_count = ?, dtype = ?,
                            transform_json = ?
                        WHERE id = ?
                        """,
                        (*values, raster_id),
                    )
                    connection.execute(
                        "DELETE FROM raster_bounds WHERE id = ?", (raster_id,)
                    )
                connection.execute(
                    """
                    INSERT INTO raster_bounds(id, minx, maxx, miny, maxy)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        raster_id,
                        item.wgs84_bounds[0],
                        item.wgs84_bounds[2],
                        item.wgs84_bounds[1],
                        item.wgs84_bounds[3],
                    ),
                )
        return CatalogRefresh(
            added=added,
            updated=updated,
            removed=len(removed_paths),
            unchanged=unchanged,
        )

    def query(
        self,
        bounds: tuple[float, float, float, float],
        crs: CRS | str,
    ) -> list[RasterRecord]:
        """Return rasters whose WGS84 extents intersect a query bbox."""
        transformer = Transformer.from_crs(crs, "EPSG:4326", always_xy=True)
        wgs84_bounds = transformer.transform_bounds(*bounds, densify_pts=21)
        if not all(math.isfinite(value) for value in wgs84_bounds):
            raise ValueError("Imagery query bounds cannot be transformed to WGS84")
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT r.* FROM raster_bounds AS b
                JOIN rasters AS r ON r.id = b.id
                WHERE b.minx <= ? AND b.maxx >= ?
                  AND b.miny <= ? AND b.maxy >= ?
                ORDER BY r.path COLLATE BINARY
                """,
                (
                    wgs84_bounds[2],
                    wgs84_bounds[0],
                    wgs84_bounds[3],
                    wgs84_bounds[1],
                ),
            ).fetchall()
        return [
            RasterRecord(
                path=Path(row["path"]),
                size=int(row["size"]),
                mtime_ns=int(row["mtime_ns"]),
                crs_wkt=str(row["crs_wkt"]),
                bounds=(
                    float(row["minx"]),
                    float(row["miny"]),
                    float(row["maxx"]),
                    float(row["maxy"]),
                ),
                width=int(row["width"]),
                height=int(row["height"]),
                count=int(row["band_count"]),
                dtype=str(row["dtype"]),
                transform=tuple(json.loads(row["transform_json"])),
            )
            for row in rows
        ]
