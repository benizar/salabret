"""WMS imagery cached on the international MGRS one-kilometre grid."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .cached_wms import CachedWmsImagerySource
from .mgrs_grid import Mgrs1kGrid


class Mgrs1kWmsImagerySource(CachedWmsImagerySource):
    """Reuse source-specific MGRS cells across projects and model windows."""

    source_type = "mgrs_1k_wms"
    tile_id_key = "mgrs"
    tiles_key = "mgrs_1k_tiles"
    cache_label = "MGRS 1 km"

    def __init__(
        self, name: str, service_url: str, layer: str, cache_root: Path,
        *, crs: str, **kwargs: Any,
    ) -> None:
        """Initialize an explicit UTM/UPS source without downloading imagery."""
        super().__init__(
            name, service_url, layer, cache_root,
            grid_scheme=Mgrs1kGrid(crs), **kwargs,
        )
