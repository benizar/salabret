"""Resolve cadastral parcels from closed local snapshots or cached WFS responses."""

from __future__ import annotations

import hashlib
import json
import math
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping
from xml.etree import ElementTree
import fiona
from pyproj import CRS, Transformer
from shapely import STRtree, make_valid
from shapely.geometry import Polygon, shape
from shapely.geometry.base import BaseGeometry
from shapely.ops import transform as transform_geometry, unary_union
from ..types import Parcel, Seed

from .context import _SPATIAL_PREDICATES, _matches_spatial_predicate
from . import sources
from .sources import _publish_cache_pair, _remove_cache_pair


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _gml_ring(element: ElementTree.Element) -> list[tuple[float, float]]:
    pos_list = next(
        (
            candidate
            for candidate in element.iter()
            if _local_name(candidate.tag) == "posList" and candidate.text
        ),
        None,
    )
    coordinates: list[tuple[float, float]] = []
    if pos_list is not None:
        values = [float(value) for value in pos_list.text.split()]
        dimension = int(pos_list.attrib.get("srsDimension", 2))
        if dimension < 2 or len(values) % dimension:
            raise ValueError("Invalid GML posList in cadastral parcel response")
        coordinates = [
            (values[index], values[index + 1])
            for index in range(0, len(values), dimension)
        ]
    else:
        positions = [
            candidate.text
            for candidate in element.iter()
            if _local_name(candidate.tag) == "pos" and candidate.text
        ]
        for position in positions:
            values = [float(value) for value in position.split()]
            if len(values) < 2:
                raise ValueError("Invalid GML position in cadastral parcel response")
            coordinates.append((values[0], values[1]))
    if coordinates and coordinates[0] != coordinates[-1]:
        coordinates.append(coordinates[0])
    return coordinates


def _polygonal_geometry(geometry: BaseGeometry) -> BaseGeometry:
    valid = make_valid(geometry)
    if valid.geom_type in {"Polygon", "MultiPolygon"}:
        return valid
    polygons = [
        part
        for part in getattr(valid, "geoms", ())
        if part.geom_type in {"Polygon", "MultiPolygon"}
    ]
    return unary_union(polygons) if polygons else Polygon()


def _parse_cadastral_parcels(
    content: bytes,
    seed: Seed,
    config: Mapping[str, Any],
) -> list[Parcel]:
    try:
        root = ElementTree.fromstring(content)
    except ElementTree.ParseError as error:
        raise ValueError("Cadastre WFS returned invalid XML") from error
    exception = next(
        (
            element.text.strip()
            for element in root.iter()
            if _local_name(element.tag)
            in {"Exception", "ExceptionText", "ServiceException"}
            and element.text
            and element.text.strip()
        ),
        None,
    )
    if exception:
        raise RuntimeError(f"Cadastre WFS error: {exception}")
    if _local_name(root.tag) != "FeatureCollection":
        raise ValueError("Cadastre WFS response is not a FeatureCollection")

    spatial_predicate = str(config.get("spatial_predicate", "covered_by")).lower()
    if spatial_predicate not in _SPATIAL_PREDICATES:
        raise ValueError(f"Unsupported cadastral predicate: {spatial_predicate}")
    parcels: list[Parcel] = []
    for index, feature in enumerate(root.iter()):
        if _local_name(feature.tag) != "CadastralParcel":
            continue
        polygons: list[BaseGeometry] = []
        for polygon_element in feature.iter():
            if _local_name(polygon_element.tag) not in {"Polygon", "PolygonPatch"}:
                continue
            exterior_element = next(
                (
                    element
                    for element in polygon_element
                    if _local_name(element.tag) == "exterior"
                ),
                None,
            )
            if exterior_element is None:
                continue
            exterior = _gml_ring(exterior_element)
            interiors = [
                _gml_ring(element)
                for element in polygon_element
                if _local_name(element.tag) == "interior"
            ]
            if len(exterior) >= 4:
                polygons.append(
                    Polygon(exterior, [ring for ring in interiors if len(ring) >= 4])
                )
        if not polygons:
            continue
        geometry = _polygonal_geometry(unary_union(polygons))
        if geometry.is_empty:
            continue
        properties = {
            _local_name(element.tag): element.text.strip()
            for element in feature.iter()
            if element.text and not list(element) and element.text.strip()
        }
        identifier = str(
            properties.get("nationalCadastralReference")
            or properties.get("localId")
            or feature.attrib.get("{http://www.opengis.net/gml/3.2}id")
            or index
        )
        parcels.append(
            Parcel(
                parcel_id=identifier,
                geometry=geometry,
                contains_seed=_matches_spatial_predicate(
                    seed.point, geometry, spatial_predicate
                ),
                properties={
                    "national_cadastral_reference": properties.get(
                        "nationalCadastralReference"
                    ),
                    "label": properties.get("label"),
                    "attribution": config.get(
                        "attribution", "Dirección General del Catastro"
                    ),
                    "license": config.get("license", "CC-BY-4.0"),
                },
            )
        )
    return parcels


def _select_cadastral_parcel(
    candidates: Iterable[Parcel],
    seed: Seed,
    query_buffer: float,
    *,
    require_match: bool = False,
) -> Parcel | None:
    ordered = sorted(
        candidates,
        key=lambda parcel: (
            not parcel.contains_seed,
            seed.point.distance(parcel.geometry),
            parcel.geometry.area,
            parcel.parcel_id,
        ),
    )
    if not ordered:
        return None
    selected = ordered[0]
    if require_match and not selected.contains_seed:
        return None
    if (
        not selected.contains_seed
        and seed.point.distance(selected.geometry) > query_buffer
    ):
        return None
    return selected


@dataclass(frozen=True)
class _CadastralWfsResponse:
    content: bytes
    response_request: dict[str, Any]
    source_sample_id: str
    response_sha256: str
    retrieved_at: str | None


class _CadastralParcelReuseIndex:
    """Map validated WFS parcel responses to every selected seed they cover."""

    def __init__(
        self,
        seeds: Iterable[Seed],
        parcel_config: Mapping[str, Any],
    ) -> None:
        self.seeds = tuple(seeds)
        self.parcel_config = parcel_config
        self.tree = STRtree([seed.point for seed in self.seeds])
        self.responses_by_seed: dict[str, list[_CadastralWfsResponse]] = {}
        self.registered_responses: set[tuple[str, str]] = set()
        self.registered_seed_responses: set[tuple[str, str, str]] = set()
        self.network_requests = 0
        self.exact_cache_hits = 0
        self.spatial_reuse_hits = 0

    def register(self, response: _CadastralWfsResponse) -> None:
        """Index one validated response for all selected seeds inside its parcels."""
        request_key = json.dumps(
            response.response_request,
            sort_keys=True,
            separators=(",", ":"),
        )
        response_key = (response.response_sha256, request_key)
        if response_key in self.registered_responses:
            return
        self.registered_responses.add(response_key)
        source_seed = next(
            (
                seed
                for seed in self.seeds
                if seed.sample_id == response.source_sample_id
            ),
            self.seeds[0],
        )
        parcels = _parse_cadastral_parcels(
            response.content,
            source_seed,
            self.parcel_config,
        )
        predicate = str(
            self.parcel_config.get("spatial_predicate", "covered_by")
        ).lower()
        for parcel in parcels:
            for raw_index in self.tree.query(parcel.geometry):
                seed = self.seeds[int(raw_index)]
                if not _matches_spatial_predicate(
                    seed.point,
                    parcel.geometry,
                    predicate,
                ):
                    continue
                seed_response_key = (
                    seed.sample_id,
                    response.response_sha256,
                    request_key,
                )
                if seed_response_key in self.registered_seed_responses:
                    continue
                self.registered_seed_responses.add(seed_response_key)
                self.responses_by_seed.setdefault(seed.sample_id, []).append(
                    response
                )

    def containing_response(
        self,
        seed: Seed,
    ) -> tuple[_CadastralWfsResponse, Parcel] | None:
        """Return the best known response containing one selected seed."""
        matches: list[tuple[Parcel, _CadastralWfsResponse]] = []
        for response in self.responses_by_seed.get(seed.sample_id, []):
            for parcel in _parse_cadastral_parcels(
                response.content,
                seed,
                self.parcel_config,
            ):
                if parcel.contains_seed:
                    matches.append((parcel, response))
        if not matches:
            return None
        parcel, response = min(
            matches,
            key=lambda item: (
                seed.point.distance(item[0].geometry),
                item[0].geometry.area,
                item[0].parcel_id,
                item[1].response_sha256,
            ),
        )
        return response, parcel

    def manifest(self) -> dict[str, int]:
        """Return WFS lookup counters suitable for the run manifest."""
        return {
            "network_requests": self.network_requests,
            "exact_cache_hits": self.exact_cache_hits,
            "spatial_reuse_hits": self.spatial_reuse_hits,
            "validated_responses": len(self.registered_responses),
        }


def _cadastral_cache_metadata(
    value: object,
) -> tuple[dict[str, Any], _CadastralWfsResponse] | None:
    if not isinstance(value, Mapping):
        return None
    if value.get("schema_version") != 2:
        request = dict(value)
        return request, _CadastralWfsResponse(
            content=b"",
            response_request=request,
            source_sample_id="",
            response_sha256="",
            retrieved_at=None,
        )
    lookup_request = value.get("lookup_request")
    response_request = value.get("response_request")
    source_sample_id = value.get("response_source_sample_id")
    response_sha256 = value.get("response_sha256")
    retrieved_at = value.get("retrieved_at")
    if (
        not isinstance(lookup_request, Mapping)
        or not isinstance(response_request, Mapping)
        or not isinstance(source_sample_id, str)
        or not source_sample_id
        or not isinstance(response_sha256, str)
        or len(response_sha256) != 64
        or (retrieved_at is not None and not isinstance(retrieved_at, str))
    ):
        return None
    return dict(lookup_request), _CadastralWfsResponse(
        content=b"",
        response_request=dict(response_request),
        source_sample_id=source_sample_id,
        response_sha256=response_sha256,
        retrieved_at=retrieved_at,
    )


def _publish_cadastral_cache(
    cache_path: Path,
    request_path: Path,
    content: bytes,
    *,
    lookup_request: Mapping[str, Any],
    response: _CadastralWfsResponse,
    cache_origin: str,
) -> None:
    metadata = {
        "schema_version": 2,
        "lookup_request": dict(lookup_request),
        "response_request": response.response_request,
        "response_source_sample_id": response.source_sample_id,
        "cache_origin": cache_origin,
        "response_sha256": response.response_sha256,
        "retrieved_at": response.retrieved_at,
    }
    _publish_cache_pair(
        cache_path,
        content,
        request_path,
        json.dumps(metadata, ensure_ascii=False, indent=2).encode("utf-8"),
    )


def _load_local_cadastral_parcel(
    seed: Seed,
    parcel_config: Mapping[str, Any],
    target_crs: str,
    query_buffer: float,
) -> Parcel | None:
    path = Path(str(parcel_config["path"]))
    layer = parcel_config.get("layer")
    id_attribute = str(parcel_config.get("id_attribute", "parcel_id"))
    spatial_predicate = str(
        parcel_config.get("spatial_predicate", "covered_by")
    ).lower()
    if spatial_predicate not in _SPATIAL_PREDICATES:
        raise ValueError(f"Unsupported cadastral predicate: {spatial_predicate}")
    candidates: list[Parcel] = []
    with fiona.open(path, layer=str(layer) if layer is not None else None) as source:
        if id_attribute not in source.schema["properties"]:
            raise ValueError(
                f"Local cadastral ID attribute not found: {id_attribute}"
            )
        source_crs_value = source.crs_wkt or source.crs
        if not source_crs_value:
            raise ValueError(f"Local cadastral source has no CRS: {path}")
        source_crs = CRS.from_user_input(source_crs_value)
        target = CRS.from_user_input(target_crs)
        to_source = (
            Transformer.from_crs(target, source_crs, always_xy=True)
            if target != source_crs
            else None
        )
        to_target = (
            Transformer.from_crs(source_crs, target, always_xy=True)
            if target != source_crs
            else None
        )
        query_geometry = seed.point.buffer(query_buffer)
        if to_source is not None:
            query_geometry = transform_geometry(
                to_source.transform,
                query_geometry,
            )
        for feature in source.filter(bbox=query_geometry.bounds):
            if feature["geometry"] is None:
                continue
            geometry = shape(feature["geometry"])
            if to_target is not None:
                geometry = transform_geometry(to_target.transform, geometry)
            geometry = _polygonal_geometry(geometry)
            if geometry.is_empty:
                continue
            properties = dict(feature["properties"])
            identifier = properties.get(id_attribute)
            if identifier is None or not str(identifier).strip():
                raise ValueError(
                    f"Local cadastral ID cannot be blank: {id_attribute}"
                )
            candidates.append(
                Parcel(
                    parcel_id=str(identifier),
                    geometry=geometry,
                    contains_seed=_matches_spatial_predicate(
                        seed.point, geometry, spatial_predicate
                    ),
                    properties={
                        id_attribute: identifier,
                        "attribution": parcel_config.get(
                            "attribution", "Local cadastral snapshot"
                        ),
                        "license": parcel_config.get("license"),
                    },
                )
            )
    return _select_cadastral_parcel(
        candidates,
        seed,
        query_buffer,
        require_match="spatial_predicate" in parcel_config,
    )


def fetch_cadastral_parcel(
    seed: Seed,
    parcel_config: Mapping[str, Any],
    sample_dir: Path,
    target_crs: str,
    *,
    overwrite: bool = False,
    reuse_index: _CadastralParcelReuseIndex | None = None,
) -> Parcel | None:
    """Fetch and select the cadastral parcel containing one search seed."""
    enabled = parcel_config.get("enabled", False)
    if not isinstance(enabled, bool):
        raise ValueError("Cadastral parcel acquisition enabled must be a boolean")
    if not enabled:
        return None
    target = CRS.from_user_input(target_crs)
    epsg = target.to_epsg()
    if not target.is_projected or epsg is None:
        raise ValueError("Cadastral parcels require a projected EPSG target CRS")
    query_buffer = float(parcel_config.get("query_buffer_m", 5))
    if not math.isfinite(query_buffer) or query_buffer <= 0:
        raise ValueError("Cadastral parcel query_buffer_m must be positive")
    if parcel_config.get("path") is not None:
        return _load_local_cadastral_parcel(
            seed,
            parcel_config,
            target_crs,
            query_buffer,
        )
    service_url = parcel_config.get("service_url")
    if not isinstance(service_url, str) or not service_url.strip():
        raise ValueError("Cadastral parcel service_url must be a non-empty string")
    type_name = str(parcel_config.get("type_name", "cp:CadastralParcel"))
    srs_name = f"EPSG::{epsg}"
    params = {
        "service": "WFS",
        "version": "2.0.0",
        "request": "GetFeature",
        "typeNames": type_name,
        "srsName": srs_name,
        "bbox": ",".join(
            str(value)
            for value in (
                seed.point.x - query_buffer,
                seed.point.y - query_buffer,
                seed.point.x + query_buffer,
                seed.point.y + query_buffer,
            )
        ),
    }
    request_descriptor = {"service_url": service_url, "params": params}
    sample_dir.mkdir(parents=True, exist_ok=True)
    cache_path = sample_dir / "parcel-wfs.gml"
    request_path = sample_dir / "parcel-wfs-request.json"
    try:
        cached_metadata = (
            json.loads(request_path.read_text(encoding="utf-8"))
            if request_path.exists()
            else None
        )
    except (OSError, UnicodeError, json.JSONDecodeError):
        cached_metadata = None
        _remove_cache_pair(cache_path, request_path)
    parsed_metadata = _cadastral_cache_metadata(cached_metadata)
    candidates: list[Parcel] | None = None
    if (
        cache_path.exists()
        and parsed_metadata is not None
        and parsed_metadata[0] == request_descriptor
        and not overwrite
    ):
        try:
            content = cache_path.read_bytes()
            cached_response = parsed_metadata[1]
            content_sha256 = hashlib.sha256(content).hexdigest()
            if (
                cached_response.response_sha256
                and cached_response.response_sha256 != content_sha256
            ):
                raise ValueError("Cadastral parcel cache checksum is invalid")
            cached_response = _CadastralWfsResponse(
                content=content,
                response_request=cached_response.response_request,
                source_sample_id=(
                    cached_response.source_sample_id or seed.sample_id
                ),
                response_sha256=content_sha256,
                retrieved_at=cached_response.retrieved_at,
            )
            candidates = _parse_cadastral_parcels(content, seed, parcel_config)
            if reuse_index is not None:
                reuse_index.exact_cache_hits += 1
                reuse_index.register(cached_response)
        except (OSError, RuntimeError, ValueError):
            _remove_cache_pair(cache_path, request_path)
            candidates = None
    if candidates is None and reuse_index is not None:
        reused = reuse_index.containing_response(seed)
        if reused is not None:
            response, parcel = reused
            _publish_cadastral_cache(
                cache_path,
                request_path,
                response.content,
                lookup_request=request_descriptor,
                response=response,
                cache_origin="spatial_reuse",
            )
            reuse_index.spatial_reuse_hits += 1
            return parcel
    if candidates is None:
        request_interval = float(parcel_config.get("request_interval_s", 0))
        if not math.isfinite(request_interval) or request_interval < 0:
            raise ValueError(
                "Cadastral parcel request_interval_s cannot be negative"
            )
        if request_interval:
            time.sleep(request_interval)
        retry_total = parcel_config.get("retry_total", 3)
        if isinstance(retry_total, bool) or not isinstance(retry_total, int):
            raise ValueError("Cadastral parcel retry_total must be an integer")
        retry_backoff = float(parcel_config.get("retry_backoff_factor_s", 1.0))
        response = sources._http_session(
            retry_total=retry_total,
            backoff_factor=retry_backoff,
        ).get(
            service_url,
            params=params,
            timeout=float(parcel_config.get("timeout_s", 60)),
        )
        response.raise_for_status()
        content = response.content
        candidates = _parse_cadastral_parcels(content, seed, parcel_config)
        cached_response = _CadastralWfsResponse(
            content=content,
            response_request=request_descriptor,
            source_sample_id=seed.sample_id,
            response_sha256=hashlib.sha256(content).hexdigest(),
            retrieved_at=datetime.now(timezone.utc).isoformat(),
        )
        _publish_cadastral_cache(
            cache_path,
            request_path,
            content,
            lookup_request=request_descriptor,
            response=cached_response,
            cache_origin="network",
        )
        if reuse_index is not None:
            reuse_index.network_requests += 1
            reuse_index.register(cached_response)

    return _select_cadastral_parcel(
        candidates,
        seed,
        query_buffer,
        require_match="spatial_predicate" in parcel_config,
    )
