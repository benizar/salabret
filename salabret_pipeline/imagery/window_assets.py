"""Index native-grid VRT source rectangles once for per-window provenance."""

from __future__ import annotations

import math
import os
from pathlib import Path

from shapely import STRtree
from shapely.geometry import box

from .catalog import RasterRecord
from .dependencies import vrt_sources
from .grid import RasterGrid


class WindowAssets:
    """Direct source names intersecting a window (including interpolation neighbours)."""

    def __init__(self, path: Path) -> None:
        tree, refs = vrt_sources(path)
        sources = dict(refs)
        rectangles: dict[tuple[str, tuple[float, ...]], None] = {}
        seen = set()
        self.index = None
        for band in tree.getroot().findall('VRTRasterBand'):
            for entry in band:
                ref = entry.find('SourceFilename')
                if ref not in sources: continue
                rect = entry.find('DstRect')
                if rect is None: return
                try:
                    x,y,w,h = (float(rect.attrib[k]) for k in ('xOff','yOff','xSize','ySize'))
                except (ValueError, KeyError):
                    return
                if w <= 0 or h <= 0 or not all(math.isfinite(n) for n in (x,y,w,h)): return
                seen.add(ref)
                rectangles[(os.path.relpath(sources[ref],path.parent),(x,y,x+w,y+h))] = None
        if seen == set(sources) and rectangles:
            self.names = [name for name,_ in rectangles]
            self.index = STRtree([box(*bounds) for _,bounds in rectangles])

    def intersecting(self, record: RasterRecord, grid: RasterGrid) -> list[str] | None:
        """Return candidates only when the VRT and output share a north-up native grid."""
        a,b,c,d,e,f = record.transform
        if (self.index is None or grid.crs != record.crs or b or d or a<=0 or e>=0 or
                grid.transform.a != a or grid.transform.e != e or grid.transform.b or grid.transform.d):
            return None
        west,south,east,north = grid.bounds
        rect = box((west-c)/a-4, (north-f)/e-4, (east-c)/a+4, (south-f)/e+4)
        return sorted({self.names[int(i)] for i in self.index.query(rect)})
