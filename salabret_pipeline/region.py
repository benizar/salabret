"""A plan's optional closed rectangle, expressed in explicit GIS x/y order."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import math
import re

from pyproj import CRS
from pyproj.exceptions import CRSError


@dataclass(frozen=True)
class SelectionRegion:
    """Finite, positive-area bounds; never infer a CRS from the project imagery."""

    crs: str
    bbox: tuple[float, float, float, float]

    def __post_init__(self) -> None:
        if not isinstance(self.crs, str) or not re.fullmatch(r'EPSG:[0-9]{1,6}', self.crs.strip(), re.I):
            raise ValueError('Indica el CRS de la regió com a EPSG:codi.')
        try:
            crs = CRS.from_epsg(int(self.crs.strip().split(':')[1]))
        except CRSError as error:
            raise ValueError('El CRS de la regió no és un codi EPSG conegut.') from error
        if not (crs.is_projected or crs.is_geographic) or len(crs.axis_info) != 2:
            raise ValueError('La regió necessita un CRS horitzontal de dues dimensions.')
        if not isinstance(self.bbox, (list, tuple)) or len(self.bbox) != 4:
            raise ValueError('La regió necessita quatre coordenades: xmin, ymin, xmax, ymax.')
        try:
            finite = all(type(v) in (float, int) and math.isfinite(v) for v in self.bbox)
        except OverflowError:
            finite = False
        if not finite:
            raise ValueError('Les coordenades de la regió han de ser nombres finits.')
        west, south, east, north = self.bbox
        if not (west < east and south < north):
            raise ValueError('Els mínims de la regió han de ser menors que els màxims.')
        if crs.is_geographic and crs.axis_info[0].unit_name == 'degree' and not (
            -180 <= west < east <= 180 and -90 <= south < north <= 90
        ):
            raise ValueError('La longitud o la latitud de la regió queda fora de rang.')
        object.__setattr__(self, 'crs', crs.to_string())
        object.__setattr__(self, 'bbox', tuple(map(float, self.bbox)))

    @classmethod
    def from_config(cls, value: object) -> SelectionRegion | None:
        """Read selection.region; absent/null is the unrestricted legacy selection."""
        if value is None:
            return None
        if not isinstance(value, Mapping) or set(value) != {'crs', 'bbox'}:
            raise ValueError('La regió ha de contindre crs i bbox.')
        return cls(value['crs'], value['bbox'])

    def as_dict(self) -> dict[str, object]:
        """Serialize to plain YAML/JSON values for plans and run provenance."""
        return {'crs': self.crs, 'bbox': list(self.bbox)}
