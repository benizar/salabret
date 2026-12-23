"""Geometry algorithms for review previews, independent of HTTP and Leaflet."""

from __future__ import annotations

import math
from collections.abc import Sequence
from operator import itemgetter
from typing import Any

from pyproj import CRS, Transformer
from shapely import concave_hull, hausdorff_distance, make_valid
from shapely.affinity import rotate, scale, translate
from shapely.geometry import GeometryCollection, LineString, MultiPolygon, Polygon, mapping
from shapely.geometry.base import BaseGeometry
from shapely.ops import split, transform, unary_union

from .shape_catalog import EDIT_OPERATIONS, ShapeTemplate, load_shape_catalog

GeometryCut = tuple[int, BaseGeometry]


def parse_crs(value: str) -> CRS:
    """Parse a CRS with the error contract used by Review."""
    try:
        return CRS.from_user_input(value)
    except Exception as error:
        raise ValueError(f"Invalid or missing CRS: {value!r}") from error


def polygonal_geometry(geometry: BaseGeometry) -> BaseGeometry:
    """Normalize polygonal input, retaining polygonal parts after validation."""
    if geometry.is_empty:
        raise ValueError("Geometry cannot be empty")
    if not geometry.is_valid:
        geometry = make_valid(geometry)
    if isinstance(geometry, (Polygon, MultiPolygon)) and geometry.area > 0:
        return geometry
    if isinstance(geometry, GeometryCollection):
        polygons = [
            part for part in geometry.geoms
            if isinstance(part, (Polygon, MultiPolygon)) and part.area > 0
        ]
        if polygons:
            return unary_union(polygons)
    raise ValueError("Review geometry must contain polygonal area")


def project_geometry(geometry: BaseGeometry, source_crs: str, target_crs: str) -> BaseGeometry:
    """Reproject a polygonal geometry and validate it in the target CRS."""
    source, target = parse_crs(source_crs), parse_crs(target_crs)
    geometry = polygonal_geometry(geometry)
    if source.equals(target):
        return geometry
    transformer = Transformer.from_crs(source, target, always_xy=True)
    return polygonal_geometry(transform(transformer.transform, geometry))


def area_m2(geometry: BaseGeometry, crs: str) -> float:
    """Calculate area in square metres for projected or geographic CRS."""
    source = parse_crs(crs)
    if source.is_projected:
        factor = source.axis_info[0].unit_conversion_factor if source.axis_info else 1.0
        return float(geometry.area) * factor**2
    area, _ = source.get_geod().geometry_area_perimeter(geometry)
    return abs(float(area))


def _vertex_count(geometry: BaseGeometry) -> int:
    polygons = [geometry] if isinstance(geometry, Polygon) else geometry.geoms
    return sum(len(ring.coords) - 1 for polygon in polygons for ring in (polygon.exterior, *polygon.interiors))


def _simplification_limit(geometry: BaseGeometry) -> tuple[float, BaseGeometry]:
    minx, miny, maxx, maxy = geometry.bounds
    tolerance = math.hypot(maxx - minx, maxy - miny)
    return tolerance, geometry.simplify(tolerance, preserve_topology=True)


def _simplify_to_vertices(geometry: BaseGeometry, maximum: int) -> BaseGeometry:
    if _vertex_count(geometry) <= maximum:
        return geometry
    upper, simplified = _simplification_limit(geometry)
    lower = 0.0
    if _vertex_count(simplified) > maximum:
        raise ValueError(
            "No es pot arribar a eixe màxim conservant les parts i els forats. "
            "Prova més vèrtexs o un rectangle."
        )
    for _ in range(24):
        tolerance = (lower + upper) / 2
        candidate = geometry.simplify(tolerance, preserve_topology=True)
        if _vertex_count(candidate) <= maximum:
            upper, simplified = tolerance, candidate
        else:
            lower = tolerance
    return simplified


def _cut_part(
    geometry: BaseGeometry,
    line: BaseGeometry,
) -> list[Polygon]:
    if not isinstance(line, LineString) or not line.is_valid or not line.length:
        raise ValueError("Marca almenys dos vèrtexs distints per dibuixar la línia de tall.")
    if not line.is_simple:
        raise ValueError("La línia de tall no es pot creuar a si mateixa.")
    try:
        parts = [part for part in split(geometry, line).geoms if isinstance(part, Polygon)]
    except ValueError as error:
        raise ValueError("La línia de tall no pot resseguir la vora del contorn.") from error
    before = len(geometry.geoms) if isinstance(geometry, MultiPolygon) else 1
    if len(parts) <= before:
        raise ValueError("La línia ha de travessar el contorn de banda a banda.")
    return sorted(parts, key=lambda part: (-part.area, part.bounds))


def cut_parts(
    geometry: BaseGeometry,
    cuts: Sequence[GeometryCut],
    input_crs: str,
    working_crs: str,
) -> list[BaseGeometry]:
    """Apply successive cuts to only their selected parts, retaining preview order."""
    source, target = parse_crs(input_crs), parse_crs(working_crs)
    transformer = None if source.equals(target) else Transformer.from_crs(source, target, always_xy=True)
    parts = [geometry]
    for index, line in cuts:
        if not 0 <= index < len(parts):
            raise ValueError("La peça seleccionada no existeix en aquest tall.")
        if transformer is not None:
            line = transform(transformer.transform, line)
        parts[index:index + 1] = _cut_part(parts[index], line)
    return parts


def _rotated_rectangle(geometry: BaseGeometry) -> Polygon:
    # GEOS can lose precision fitting straight edges at large projected eastings and northings.
    x, y, _, _ = geometry.bounds
    local = translate(geometry, -x, -y)
    return translate(local.minimum_rotated_rectangle, x, y)


def _heading(rectangle: Polygon) -> float:
    p0, p1, p2, _, _ = rectangle.exterior.coords
    start, end = (p0, p1) if math.dist(p0, p1) >= math.dist(p1, p2) else (p1, p2)
    return math.atan2(end[1] - start[1], end[0] - start[0])


def _fit_template(
    template: ShapeTemplate,
    geometry: BaseGeometry,
    heading: float,
    *,
    reflected: bool = False,
) -> BaseGeometry:
    polygon = template.polygon
    if template.fit_bounds:
        x0, y0, x1, y1 = rotate(geometry, -heading, use_radians=True).bounds
        left, bottom, right, top = polygon.bounds
        polygon = scale(polygon, (x1 - x0) / (right - left), (y1 - y0) / (top - bottom))
    center = polygon.centroid
    ratio = math.sqrt(geometry.area / polygon.area)
    fitted = rotate(
        scale(polygon, -ratio if reflected else ratio, ratio, origin=center),
        heading, origin=center, use_radians=True,
    )
    target = geometry.minimum_rotated_rectangle.centroid if template.center_on_bounds else geometry.centroid
    return translate(fitted, target.x - center.x, target.y - center.y)


def _closest_template(
    geometry: BaseGeometry, templates: Sequence[ShapeTemplate],
) -> tuple[ShapeTemplate, BaseGeometry]:
    rectangle = _rotated_rectangle(geometry)
    heading = _heading(rectangle)
    corners = rectangle.exterior.coords
    diagonal = math.dist(corners[0], corners[2])
    boundary = geometry.boundary

    def score(candidate: BaseGeometry) -> float:
        shared = geometry.intersection(candidate).area
        iou = shared / (geometry.area + candidate.area - shared)
        distance = hausdorff_distance(boundary, candidate.boundary, densify=0.25)
        return 1 - iou + distance / diagonal

    angle_count = 24
    angle_step = math.tau / angle_count

    def best_orientation(template: ShapeTemplate, reflected: bool) -> tuple[float, float, BaseGeometry]:
        def fit(angle: float) -> tuple[float, float, BaseGeometry]:
            candidate = _fit_template(template, geometry, angle, reflected=reflected)
            return score(candidate), angle, candidate

        # Anchor the angular search on the alignment of the two main axes.
        template_heading = (
            0.0 if template.fit_bounds else _heading(template.polygon.minimum_rotated_rectangle)
        )
        if reflected:
            template_heading = -template_heading
        start = heading - template_heading
        best = min((fit(start + i * angle_step) for i in range(angle_count)), key=itemgetter(0))
        for refinement in range(1, 8):
            step = angle_step / (2 ** refinement)
            angle = best[1]
            best = min(best, fit(angle - step), fit(angle + step), key=itemgetter(0))
        return best

    def best_fit(template: ShapeTemplate) -> tuple[float, BaseGeometry]:
        if template.fit_envelope:
            return score(rectangle), rectangle
        # A full turn of one reflection covers the other reflection too (180° apart).
        error, _, candidate = min(
            best_orientation(template, False), best_orientation(template, True), key=itemgetter(0),
        )
        return error, candidate

    template, (_, fitted) = min(
        ((template, best_fit(template)) for template in templates),
        key=lambda candidate: candidate[1][0],
    )
    return template, fitted


def _buffer_geometry(geometry: BaseGeometry, distance_m: float, crs: str) -> BaseGeometry:
    factor = parse_crs(crs).axis_info[0].unit_conversion_factor
    result = geometry.buffer(distance_m / factor, join_style="mitre")
    if result.is_empty:
        raise ValueError("Amb aquesta reducció desapareix el contorn. Prova amb menys píxels.")
    return result


def geometry_preview(
    geometry: BaseGeometry,
    crs: str,
    *,
    operation: str,
    maximum_vertices: int | None = None,
    angle: float | None = None,
    buffer_distance_m: float | None = None,
    shape_operation: str = "auto_shape",
    cuts: Sequence[GeometryCut] = (),
) -> dict[str, Any]:
    """Compute an editing preview from WGS84 and return results in WGS84."""
    shape_with_margin = operation == "auto_edit"
    if shape_with_margin:
        if shape_operation in EDIT_OPERATIONS and shape_operation not in {
            "auto_shape", "convex_hull", "concave_hull",
        }:
            raise ValueError("Tria una autoforma coneguda.")
        operation = shape_operation
    automatic = operation == "auto_shape"
    if automatic or operation not in EDIT_OPERATIONS:
        templates = load_shape_catalog()
        if not automatic and operation not in templates:
            raise ValueError("Tria una eina d’edició coneguda.")
    else:
        templates = {}
    if operation not in {"limits", "simplify", "split"} and not parse_crs(crs).is_projected:
        center = polygonal_geometry(geometry).centroid
        crs = f"+proj=aeqd +lat_0={center.y} +lon_0={center.x} +datum=WGS84 +units=m +type=crs"
    working = project_geometry(geometry, "EPSG:4326", crs)
    if operation == "limits":
        _, minimum = _simplification_limit(working)
        return {"minimum_vertices": _vertex_count(minimum), "vertices": _vertex_count(working)}
    if operation == "split":
        return {"parts": [
            mapping(project_geometry(part, crs, "EPSG:4326"))
            for part in cut_parts(working, cuts, "EPSG:4326", crs)
        ]}
    attributes = {}
    if operation == "simplify":
        if type(maximum_vertices) is not int or maximum_vertices < 3:
            raise ValueError("Indica un màxim de 3 vèrtexs o més.")
        result = _simplify_to_vertices(working, maximum_vertices)
        if result is working and isinstance(geometry, (Polygon, MultiPolygon)) and geometry.is_valid:
            return {"geometry": mapping(geometry), "vertices": _vertex_count(geometry)}
    elif automatic:
        candidates = [template for template in templates.values() if template.automatic]
        if not candidates:
            raise ValueError("El catàleg no té cap plantilla activa per a Forma màgica.")
        template, result = _closest_template(working, candidates)
        attributes = {"shape_id": template.shape_id, "shape_label": template.label}
    elif operation in templates:
        template = templates[operation]
        rectangle = _rotated_rectangle(working)
        if template.fit_envelope:
            result = rectangle
        else:
            heading = _heading(rectangle)
            if template.upright:
                # Choose the direction along the main axis with the template's base facing down.
                heading = (heading + math.pi / 2) % math.pi - math.pi / 2
            result = _fit_template(template, working, heading)
        if shape_with_margin:
            attributes = {"shape_label": template.label}
    elif operation == "convex_hull":
        result = working.convex_hull
        attributes = {"shape_label": "Envolupant convexa"}
    elif operation == "concave_hull":
        # GEOS fits the vertices. Retain the source area if an original edge
        # runs outside the fitted hull.
        hull = concave_hull(working, ratio=0.25)
        result = hull if hull.covers(working) else hull.union(working)
        attributes = {"shape_label": "Envolupant còncava"}
    elif operation == "rotate":
        if type(angle) not in {int, float} or not 0 <= angle <= 360:
            raise ValueError("Indica un angle entre 0 i 360 graus.")
        if angle in (0, 360) and geometry.is_valid and isinstance(geometry, (Polygon, MultiPolygon)):
            return {"geometry": mapping(geometry), "vertices": _vertex_count(geometry)}
        result = rotate(working, -angle, origin=working.centroid)
    elif operation == "buffer":
        if buffer_distance_m is None or not math.isfinite(buffer_distance_m) or buffer_distance_m == 0:
            raise ValueError("Cal una distància de canvi vàlida.")
        result = _buffer_geometry(working, buffer_distance_m, crs)
    else:
        vertical = operation == "mirror_vertical"
        result = scale(working, xfact=1 if vertical else -1, yfact=-1 if vertical else 1, origin=working.centroid)
    if shape_with_margin:
        attributes.setdefault("shape_id", operation)
        if buffer_distance_m:
            result = _buffer_geometry(result, buffer_distance_m, crs)
    return {
        **attributes, "geometry": mapping(project_geometry(result, crs, "EPSG:4326")),
        "vertices": _vertex_count(result),
    }
