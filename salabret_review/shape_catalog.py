"""Editable geometry templates shared by the preview API and its clients."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import yaml
from shapely.geometry import Polygon

CATALOG = Path(__file__).resolve().parents[1] / "res/catalogs/geometry-shapes.yaml"
EDIT_OPERATIONS = frozenset({
    "limits", "simplify", "split", "auto_shape", "auto_edit", "rotate", "mirror",
    "mirror_horizontal", "mirror_vertical", "buffer", "convex_hull", "concave_hull",
})


@dataclass(frozen=True)
class ShapeTemplate:
    """A named polygon with its fitting options and display label."""

    shape_id: str
    label: str
    polygon: Polygon
    fit_bounds: bool
    center_on_bounds: bool
    fit_envelope: bool = False
    automatic: bool = True
    upright: bool = False


def load_shape_catalog(path: Path | None = None) -> dict[str, ShapeTemplate]:
    """Read the templates, reloading after the YAML file changes."""
    path = path or CATALOG
    return dict(_read_catalog(path, path.stat().st_mtime_ns))


@lru_cache(maxsize=8)
def _read_catalog(path: Path, _modified: int) -> dict[str, ShapeTemplate]:
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    entries = document.get("shapes") if isinstance(document, dict) else None
    if not isinstance(entries, list) or not entries:
        raise ValueError(f"{path}: cal una llista de formes (shapes)")
    templates: dict[str, ShapeTemplate] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError(f"{path}: cada forma ha de ser un objecte")
        shape_id, label = entry.get("id"), entry.get("label")
        if (
            not isinstance(shape_id, str)
            or not re.fullmatch(r"[a-z][a-z0-9_]*", shape_id)
            or shape_id in templates or shape_id in EDIT_OPERATIONS
            or not isinstance(label, str) or not label.strip()
        ):
            raise ValueError(f"{path}: ID o etiqueta de forma no vàlids: {shape_id!r}")
        vertices = entry.get("vertices")
        if not isinstance(vertices, list) or len(vertices) < 3 or not all(
            isinstance(point, list) and len(point) == 2
            and all(type(value) in (float, int) and math.isfinite(value) for value in point)
            for point in vertices
        ):
            raise ValueError(f"{path}: {shape_id} necessita almenys tres parells de coordenades finites")
        polygon = Polygon(vertices)
        if polygon.is_empty or not polygon.area or not polygon.is_valid:
            raise ValueError(f"{path}: el contorn de {shape_id} no és un polígon vàlid")
        fit = entry.get("fit", "similarity")
        center = entry.get("center", "centroid")
        automatic = entry.get("automatic", True)
        upright = entry.get("upright", False)
        if fit not in ("similarity", "bounds", "envelope") or center not in ("centroid", "bounds"):
            raise ValueError(f"{path}: ajust o centre no vàlids per a {shape_id}")
        if type(automatic) is not bool:
            raise ValueError(f"{path}: automatic ha de ser un booleà per a {shape_id}")
        if type(upright) is not bool:
            raise ValueError(f"{path}: upright ha de ser un booleà per a {shape_id}")
        if fit == "envelope" and (len(polygon.exterior.coords) != 5 or not polygon.equals(polygon.envelope)):
            raise ValueError(f"{path}: {shape_id}: fit: envelope requereix un rectangle alineat amb els eixos")
        templates[shape_id] = ShapeTemplate(
            shape_id, label.strip(), polygon,
            fit_bounds=fit == "bounds", center_on_bounds=center == "bounds", fit_envelope=fit == "envelope",
            automatic=automatic, upright=upright,
        )
    return templates
