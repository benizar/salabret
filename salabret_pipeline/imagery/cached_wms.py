"""Grid-independent WMS cell caching with atomic publication and lineage."""

from __future__ import annotations

import fcntl
import hashlib
import json
import math
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from uuid import uuid4

import numpy as np
import rasterio
import yaml
from rasterio.enums import Resampling
from rasterio.vrt import WarpedVRT

from .base import ImageryRead, ImagerySource
from .grid import RasterGrid
from .wms import WmsImagerySource, redact_url, wms_endpoint_identity


from .tile_grid import GridTile, TileGrid


def _normalized_url(value: str) -> str:
    parsed = urlsplit(value.strip())
    query = urlencode(sorted(parse_qsl(parsed.query, keep_blank_values=True)))
    if "@" in parsed.netloc:
        userinfo, public_netloc = parsed.netloc.rsplit("@", 1)
        netloc = f"{userinfo}@{public_netloc.lower()}"
    else:
        netloc = parsed.netloc.lower()
    return urlunsplit(
        (parsed.scheme.lower(), netloc, parsed.path, query, "")
    )


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


@contextmanager
def _exclusive_lock(path: Path) -> Iterator[None]:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as stream:
        fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


class CachedWmsImagerySource(ImagerySource):
    """Lazily cache grid cells and mosaic exact target raster windows."""

    source_type = "tiled_wms"
    tile_id_key = "tile_id"
    tiles_key = "tiles"
    cache_label = "Tiled WMS"
    include_grid_descriptor = True

    def __init__(
        self,
        name: str,
        service_url: str,
        layer: str,
        cache_root: Path,
        *,
        grid_scheme: TileGrid,
        tile_resolution_m: float = 0.25,
        version: str = "1.3.0",
        styles: str = "",
        image_format: str = "image/tiff",
        transparent: bool = True,
        timeout_s: float = 120,
        connect_timeout_s: float = 10,
        read_timeout_s: float | None = None,
        request_interval_s: float = 1.0,
        retry_total: int = 3,
        retry_backoff_factor_s: float = 1.0,
        retry_jitter_s: float = 0.5,
        max_width_px: int = 4096,
        max_height_px: int = 4096,
        offline: bool = False,
        user_agent: str = "salabret/0.1",
        cache_revision: str = "",
        session: Any = None,
    ) -> None:
        """Initialize the shared cache without downloading imagery."""
        super().__init__(name)
        self.grid_scheme = grid_scheme
        if not math.isfinite(tile_resolution_m) or tile_resolution_m <= 0:
            raise ValueError(f"{self.cache_label} tile resolution must be positive")
        tile_pixels = grid_scheme.tile_size_m / tile_resolution_m
        rounded_pixels = round(tile_pixels)
        if not math.isclose(tile_pixels, rounded_pixels, abs_tol=1e-8):
            raise ValueError(f"{self.cache_label} tile size must be an exact pixel multiple")
        if rounded_pixels > max_width_px or rounded_pixels > max_height_px:
            raise ValueError(
                f"{self.cache_label} tile {rounded_pixels}x{rounded_pixels} exceeds "
                f"configured maximum {max_width_px}x{max_height_px}"
            )
        self.cache_root = cache_root.resolve()
        self.tile_resolution_m = float(tile_resolution_m)
        self.tile_pixels = rounded_pixels
        self.offline = bool(offline)
        fingerprint_descriptor = {
            "service_url": _normalized_url(service_url),
            "layer": layer.strip(),
            "version": version.strip(),
            "styles": styles.strip(),
            "image_format": image_format.strip(),
            "transparent": transparent,
            "crs": grid_scheme.crs.to_string(),
            "tile_resolution_m": self.tile_resolution_m,
            "cache_revision": cache_revision.strip(),
            "cache_schema": 4 if self.include_grid_descriptor else 3,
            **({"grid": grid_scheme.describe()} if self.include_grid_descriptor else {}),
        }
        serialized = json.dumps(
            fingerprint_descriptor, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
        self.source_descriptor = {
            **fingerprint_descriptor,
            "service_url": redact_url(service_url),
        }
        self.source_fingerprint = hashlib.sha256(serialized).hexdigest()[:20]
        self.namespace = self.cache_root / self.source_fingerprint
        endpoint_fingerprint = wms_endpoint_identity(service_url)
        self._validated_tiles: dict[Path, tuple[int, int, int, int]] = {}
        self.wms = WmsImagerySource(
            name,
            service_url,
            layer,
            grid_scheme.crs.to_string(),
            version=version,
            styles=styles,
            image_format=image_format,
            transparent=transparent,
            timeout_s=timeout_s,
            connect_timeout_s=connect_timeout_s,
            read_timeout_s=read_timeout_s,
            request_interval_s=request_interval_s,
            retry_total=retry_total,
            retry_backoff_factor_s=retry_backoff_factor_s,
            retry_jitter_s=retry_jitter_s,
            max_width_px=max_width_px,
            max_height_px=max_height_px,
            offline=False,
            user_agent=user_agent,
            cache_revision=cache_revision,
            rate_limit_path=(
                self.cache_root
                / ".rate-limits"
                / f"{endpoint_fingerprint}.state"
            ),
            session=session,
        )

    def describe(self) -> dict[str, Any]:
        """Return stable source, grid and shared-cache metadata."""
        return {
            **self.source_descriptor,
            "name": self.name,
            "type": self.source_type,
            "cache_root": str(self.cache_root),
            "source_fingerprint": self.source_fingerprint,
            "offline": self.offline,
        }

    def state(self, grid: RasterGrid) -> dict[str, Any]:
        """Return source identity and intersecting grid cell IDs."""
        return {
            "source": self.source_descriptor,
            "source_fingerprint": self.source_fingerprint,
            "tiles": [
                tile.tile_id
                for tile in self.grid_scheme.tiles_for_grid(
                    grid, resolution_m=self.tile_resolution_m
                )
            ],
        }

    def _tile_paths(self, tile: GridTile) -> tuple[Path, Path, Path]:
        prefix = tile.tile_id[:6]
        tile_dir = self.namespace / "tiles" / prefix
        raster_path = tile_dir / f"{tile.tile_id}.tif"
        return (
            raster_path,
            raster_path.with_suffix(".yaml"),
            self.namespace / ".locks" / f"{tile.tile_id}.lock",
        )

    def _valid_cached_tile(self, tile: GridTile) -> bool:
        raster_path, metadata_path, _ = self._tile_paths(tile)
        if not raster_path.is_file() or not metadata_path.is_file():
            return False
        try:
            raster_stat = raster_path.stat()
            metadata_stat = metadata_path.stat()
            signature = (
                raster_stat.st_size,
                raster_stat.st_mtime_ns,
                metadata_stat.st_size,
                metadata_stat.st_mtime_ns,
            )
            if self._validated_tiles.get(raster_path) == signature:
                return True
            with metadata_path.open(encoding="utf-8") as stream:
                metadata = yaml.safe_load(stream) or {}
            if (
                metadata.get("source") != self.source_descriptor
                or metadata.get(self.tile_id_key) != tile.tile_id
                or metadata.get("grid") != tile.grid.to_dict()
                or metadata.get("size_bytes") != raster_stat.st_size
                or (
                    metadata.get("mtime_ns") != raster_stat.st_mtime_ns
                    and metadata.get("sha256") != _sha256_file(raster_path)
                )
            ):
                return False
            with rasterio.open(raster_path) as dataset:
                valid = bool(
                    dataset.count == 3
                    and dataset.width == tile.grid.width
                    and dataset.height == tile.grid.height
                    and dataset.crs == tile.grid.crs
                    and dataset.transform == tile.grid.transform
                    and bool(dataset.profile.get("tiled", False))
                )
            if valid:
                self._validated_tiles[raster_path] = signature
            return valid
        except (OSError, ValueError, TypeError, yaml.YAMLError, rasterio.RasterioIOError):
            return False

    def _download_tile(self, tile: GridTile) -> Path:
        raster_path, metadata_path, lock_path = self._tile_paths(tile)
        with _exclusive_lock(lock_path):
            if self._valid_cached_tile(tile):
                return raster_path
            result = self.wms.read(tile.grid)
            result.validate(tile.grid)
            if not np.any(result.valid_mask):
                raise RuntimeError(f"WMS returned no coverage for {tile.tile_id}")
            first_value = result.data.flat[0]
            dtype_max = (
                np.iinfo(result.data.dtype).max
                if np.issubdtype(result.data.dtype, np.integer)
                else 1.0
            )
            if (
                result.valid_mask.all()
                and first_value in (0, dtype_max)
                and np.all(result.data == first_value)
            ):
                raise RuntimeError(
                    f"WMS returned uniform no-data imagery for {tile.tile_id}"
                )
            raster_path.parent.mkdir(parents=True, exist_ok=True)
            token = f"{uuid4().hex}.part"
            temporary_raster = raster_path.with_name(f"{raster_path.name}.{token}")
            temporary_metadata = metadata_path.with_name(
                f"{metadata_path.name}.{token}"
            )
            profile: dict[str, Any] = {
                "driver": "GTiff",
                "width": tile.grid.width,
                "height": tile.grid.height,
                "count": 3,
                "dtype": result.data.dtype,
                "crs": tile.grid.crs,
                "transform": tile.grid.transform,
                "compress": "deflate",
                "tiled": True,
                "blockxsize": 512,
                "blockysize": 512,
            }
            if np.issubdtype(result.data.dtype, np.integer):
                profile["predictor"] = 2
            try:
                with rasterio.Env(GDAL_TIFF_INTERNAL_MASK=True):
                    with rasterio.open(
                        temporary_raster, "w", **profile
                    ) as output:
                        output.write(result.data)
                        output.write_mask(
                            result.valid_mask.astype(np.uint8) * 255
                        )
                raster_stat = temporary_raster.stat()
                metadata = {
                    self.tile_id_key: tile.tile_id,
                    "source": self.source_descriptor,
                    "grid": tile.grid.to_dict(),
                    "sha256": _sha256_file(temporary_raster),
                    "size_bytes": raster_stat.st_size,
                    "mtime_ns": raster_stat.st_mtime_ns,
                    "request_url": result.metadata.get("request_url"),
                }
                with temporary_metadata.open("w", encoding="utf-8") as stream:
                    yaml.safe_dump(metadata, stream, sort_keys=False)
                temporary_raster.replace(raster_path)
                temporary_metadata.replace(metadata_path)
            finally:
                temporary_raster.unlink(missing_ok=True)
                temporary_metadata.unlink(missing_ok=True)
            return raster_path

    def read(self, grid: RasterGrid) -> ImageryRead:
        """Read an exact target grid from reusable cached cells."""
        tiles = self.grid_scheme.tiles_for_grid(grid, resolution_m=self.tile_resolution_m)
        if not tiles:
            return ImageryRead.empty(grid)
        invalid_tiles = [tile for tile in tiles if not self._valid_cached_tile(tile)]
        if invalid_tiles and self.offline:
            missing = ", ".join(tile.tile_id for tile in invalid_tiles)
            raise RuntimeError(
                f"{self.cache_label} source {self.name} is offline and tiles are not "
                f"cached: {missing}"
            )
        paths = {
            tile.tile_id: (
                self._download_tile(tile)
                if tile in invalid_tiles
                else self._tile_paths(tile)[0]
            )
            for tile in tiles
        }
        dtypes: list[np.dtype[Any]] = []
        for path in paths.values():
            with rasterio.open(path) as dataset:
                dtypes.append(np.dtype(dataset.dtypes[0]))
        mosaic = np.zeros(
            (3, grid.height, grid.width), dtype=np.result_type(*dtypes)
        )
        valid = np.zeros((grid.height, grid.width), dtype=bool)
        contributor_index = np.full(
            (grid.height, grid.width), -1, dtype=np.int32
        )
        contributors: list[dict[str, Any]] = []
        for tile in tiles:
            with rasterio.open(paths[tile.tile_id]) as source:
                with WarpedVRT(
                    source,
                    crs=grid.crs,
                    transform=grid.transform,
                    width=grid.width,
                    height=grid.height,
                    resampling=Resampling.bilinear,
                    add_alpha=True,
                ) as reprojected:
                    data = reprojected.read(indexes=(1, 2, 3))
                    tile_valid = reprojected.read(reprojected.count) > 0
            take = tile_valid & ~valid
            if not np.any(take):
                continue
            index = len(contributors)
            mosaic[:, take] = data[:, take]
            valid[take] = True
            contributor_index[take] = index
            contributors.append(
                {
                    "source": self.name,
                    "type": self.source_type,
                    self.tile_id_key: tile.tile_id,
                    "asset": str(paths[tile.tile_id]),
                    "service_url": self.source_descriptor["service_url"],
                    "layer": self.source_descriptor["layer"],
                }
            )
        return ImageryRead(
            data=mosaic,
            valid_mask=valid,
            contributor_index=contributor_index,
            contributors=tuple(contributors),
            metadata={
                self.tiles_key: [tile.tile_id for tile in tiles],
                "source_fingerprint": self.source_fingerprint,
            },
        )
