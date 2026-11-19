"""Neutral GeoJSON and GeoPackage mask ingestion."""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from typing import Any, Iterable, Mapping

import fiona
from pyproj import CRS, Transformer
from shapely import make_valid
from shapely.geometry import GeometryCollection, MultiPolygon, Polygon, shape
from shapely.geometry.base import BaseGeometry
from shapely.ops import transform as transform_geometry, unary_union

from .models import MaskRecord


def _normalized_crs(value: Any) -> str:
    try:
        return CRS.from_user_input(value).to_string()
    except Exception as error:
        raise ValueError(f"Invalid or missing CRS: {value!r}") from error


def _geojson_crs(document: Mapping[str, Any]) -> str | None:
    descriptor = document.get("crs")
    if not isinstance(descriptor, Mapping):
        return None
    properties = descriptor.get("properties")
    if not isinstance(properties, Mapping):
        return None
    name = properties.get("name")
    return str(name) if name else None


def _polygonal_geometry(geometry: BaseGeometry) -> BaseGeometry | None:
    if geometry.is_empty:
        return None
    if not geometry.is_valid:
        geometry = make_valid(geometry)
    if isinstance(geometry, (Polygon, MultiPolygon)):
        return geometry if geometry.area > 0 else None
    if isinstance(geometry, GeometryCollection):
        polygons = [
            part
            for part in geometry.geoms
            if isinstance(part, (Polygon, MultiPolygon)) and part.area > 0
        ]
        if polygons:
            return unary_union(polygons)
    return None


def _stable_record_id(source: str, feature_id: str) -> str:
    identity = json.dumps([source, feature_id], separators=(",", ":"))
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:16]
    return f"mask-{digest}"


def _record_from_feature(
    feature: Mapping[str, Any],
    *,
    index: int,
    source: str,
    source_crs: str,
    target_crs: str,
    id_property: str | None,
    seed_property: str | None,
    score_property: str | None,
) -> MaskRecord | None:
    raw_geometry = feature.get("geometry")
    if raw_geometry is None:
        return None
    geometry = _polygonal_geometry(shape(raw_geometry))
    if geometry is None:
        return None
    if not CRS.from_user_input(source_crs).equals(CRS.from_user_input(target_crs)):
        transformer = Transformer.from_crs(
            source_crs,
            target_crs,
            always_xy=True,
        )
        geometry = _polygonal_geometry(
            transform_geometry(transformer.transform, geometry)
        )
        if geometry is None:
            return None

    properties = dict(feature.get("properties") or {})
    raw_feature_id = (
        properties.get(id_property)
        if id_property is not None
        else feature.get("id", index)
    )
    if raw_feature_id is None:
        raw_feature_id = index
    feature_id = str(raw_feature_id)
    seed_id = (
        str(properties[seed_property])
        if seed_property is not None and properties.get(seed_property) is not None
        else None
    )
    score: float | None = None
    if score_property is not None and properties.get(score_property) is not None:
        score = float(properties[score_property])
        if not math.isfinite(score):
            raise ValueError(
                f"Non-finite score on feature {feature_id}: {score!r}"
            )
    return MaskRecord(
        record_id=_stable_record_id(source, feature_id),
        geometry=geometry,
        crs=target_crs,
        source=source,
        source_feature_id=feature_id,
        seed_id=seed_id,
        score=score,
        properties=properties,
    )


def _load_geojson_features(path: Path) -> tuple[list[Mapping[str, Any]], str | None]:
    document = json.loads(path.read_text(encoding="utf-8"))
    if document.get("type") != "FeatureCollection":
        raise ValueError(f"Expected a GeoJSON FeatureCollection: {path}")
    features = document.get("features")
    if not isinstance(features, list):
        raise ValueError(f"Invalid GeoJSON features array: {path}")
    return features, _geojson_crs(document)


def _load_gpkg_features(
    path: Path,
    layer: str | None,
) -> tuple[list[Mapping[str, Any]], str]:
    selected_layer = layer
    if selected_layer is None:
        layers = fiona.listlayers(path)
        if len(layers) != 1:
            raise ValueError(
                "A GeoPackage layer is required when the dataset does not "
                f"contain exactly one layer: {layers}"
            )
        selected_layer = layers[0]
    with fiona.open(path, layer=selected_layer) as source:
        declared_crs: Any = source.crs_wkt or source.crs
        if not declared_crs:
            raise ValueError(f"GeoPackage layer has no declared CRS: {selected_layer}")
        features = [
            {
                "type": "Feature",
                "id": feature.id,
                "geometry": dict(feature.geometry) if feature.geometry else None,
                "properties": dict(feature.properties),
            }
            for feature in source
        ]
    return features, _normalized_crs(declared_crs)


def load_masks(
    path: Path,
    *,
    source_crs: str | None = None,
    target_crs: str | None = None,
    layer: str | None = None,
    source_name: str | None = None,
    id_property: str | None = None,
    seed_property: str | None = None,
    score_property: str | None = None,
) -> list[MaskRecord]:
    """Load polygonal masks with an explicit source and output CRS.

    GeoJSON must either contain a legacy CRS descriptor or receive
    ``source_crs``. GeoPackage CRS metadata is accepted as explicit metadata.
    All records are transformed to ``target_crs`` when supplied.
    """
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix in {".geojson", ".json"}:
        features, declared_crs = _load_geojson_features(path)
    elif suffix == ".gpkg":
        features, declared_crs = _load_gpkg_features(path, layer)
    else:
        raise ValueError(f"Unsupported mask format: {path.suffix}")

    input_crs = _normalized_crs(source_crs or declared_crs)
    output_crs = _normalized_crs(target_crs or input_crs)
    source = source_name or path.stem
    records = [
        record
        for index, feature in enumerate(features)
        if (
            record := _record_from_feature(
                feature,
                index=index,
                source=source,
                source_crs=input_crs,
                target_crs=output_crs,
                id_property=id_property,
                seed_property=seed_property,
                score_property=score_property,
            )
        )
        is not None
    ]
    record_ids = [record.record_id for record in records]
    if len(record_ids) != len(set(record_ids)):
        raise ValueError(
            f"Source feature identifiers are not unique in {path}"
        )
    return sorted(records, key=lambda item: item.record_id)


def load_many_masks(
    inputs: Iterable[tuple[Path, dict[str, Any]]],
    *,
    target_crs: str,
) -> list[MaskRecord]:
    """Load multiple independently configured sources into one common CRS."""
    records: list[MaskRecord] = []
    for path, options in inputs:
        records.extend(load_masks(path, target_crs=target_crs, **options))
    identifiers = [record.record_id for record in records]
    if len(identifiers) != len(set(identifiers)):
        raise ValueError("Mask record identifiers collide across input sources")
    return sorted(records, key=lambda item: item.record_id)
