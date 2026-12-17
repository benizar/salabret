"""Tests for spatial context."""

import json
from pathlib import Path
import fiona
import pytest
from shapely.geometry import Point, box, mapping
from salabret_pipeline.prep.context import _context_property
from salabret_pipeline.preparation import fetch_spatial_context
from salabret_pipeline.types import Seed


def test_local_spatial_context_is_neutral_and_bounded(tmp_path: Path) -> None:
    """Generic context keeps source fields without assuming a domain type."""
    source_path = tmp_path / "context.gpkg"
    with fiona.open(
        source_path,
        "w",
        driver="GPKG",
        layer="municipalities",
        schema={
            "geometry": "Polygon",
            "properties": {"code": "str", "label": "str"},
        },
        crs="EPSG:25831",
    ) as sink:
        sink.write(
            {
                "geometry": mapping(box(0, 0, 10, 10)),
                "properties": {"code": "43171", "label": "Vila-seca"},
            }
        )
        sink.write(
            {
                "geometry": mapping(box(100, 100, 110, 110)),
                "properties": {"code": "outside", "label": "Elsewhere"},
            }
        )

    features, metadata = fetch_spatial_context(
        (Seed("seed-1", 1, Point(5, 5)),),
        (2, 2, 8, 8),
        {
            "enabled": True,
            "name": "Municipis",
            "buffer_m": 1,
            "spatial_predicate": "intersects",
            "source": {
                "type": "local",
                "path": str(source_path),
                "layer": "municipalities",
                "id_attribute": "code",
            },
        },
        tmp_path / "cache",
        "EPSG:25831",
        overwrite=False,
    )

    assert len(features) == 1
    assert features[0].context_id == "43171"
    assert features[0].source_name == "Municipis"
    assert features[0].spatial_predicate == "intersects"
    assert features[0].matching_seed_ids == ("seed-1",)
    assert features[0].properties["label"] == "Vila-seca"
    assert metadata["source_type"] == "local"
    assert metadata["spatial_predicate"] == "intersects"
    assert metadata["feature_count"] == 1


@pytest.mark.parametrize(
    ("predicate", "seed", "expected_count"),
    [
        ("intersects", Point(0, 5), 1),
        ("within", Point(0, 5), 0),
        ("covered_by", Point(0, 5), 1),
        ("touches", Point(0, 5), 1),
    ],
)
def test_spatial_context_applies_seed_geometry_predicates(
    tmp_path: Path,
    predicate: str,
    seed: Point,
    expected_count: int,
) -> None:
    """Configured predicates filter candidates after geometry loading."""
    source_path = tmp_path / f"context-{predicate}.gpkg"
    with fiona.open(
        source_path,
        "w",
        driver="GPKG",
        layer="context",
        schema={"geometry": "Polygon", "properties": {"id": "str"}},
        crs="EPSG:25831",
    ) as sink:
        sink.write(
            {"geometry": mapping(box(0, 0, 10, 10)), "properties": {"id": "a"}}
        )

    features, _ = fetch_spatial_context(
        (Seed("seed-1", 1, seed),),
        (-1, -1, 11, 11),
        {
            "enabled": True,
            "name": "Context",
            "spatial_predicate": predicate,
            "source": {
                "type": "local",
                "path": str(source_path),
                "layer": "context",
            },
        },
        tmp_path / "cache",
        "EPSG:25831",
        overwrite=False,
    )

    assert len(features) == expected_count


def test_ogc_api_features_context_is_filtered_and_cached(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OGC API Features uses a WGS84 bbox and a request-bound local cache."""
    data = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "id": "municipality-1",
                "geometry": mapping(box(0, 0, 2, 2)),
                "properties": {"name": "Vila-seca"},
            }
        ],
    }
    content = json.dumps(data).encode("utf-8")
    calls: list[dict[str, object]] = []

    class Response:
        headers: dict[str, str] = {}

        @staticmethod
        def json() -> dict[str, object]:
            return data

        @staticmethod
        def raise_for_status() -> None:
            return None

        @property
        def content(self) -> bytes:
            return content

    class Session:
        def get(self, url: str, **kwargs: object) -> Response:
            calls.append({"url": url, **kwargs})
            return Response()

    monkeypatch.setattr(
        "salabret_pipeline.prep.sources._http_session",
        lambda: Session(),
    )
    config = {
        "enabled": True,
        "name": "Municipis",
        "spatial_predicate": "intersects",
        "source": {
            "type": "ogc_api_features",
            "service_url": "https://example.test/collections/municipalities/items?token=secret",
            "filter": "status='active'",
        },
    }

    first, metadata = fetch_spatial_context(
        (Seed("seed-1", 1, Point(1, 1)),),
        (0, 0, 2, 2),
        config,
        tmp_path / "cache",
        "EPSG:4326",
        overwrite=False,
    )
    cached, _ = fetch_spatial_context(
        (Seed("seed-1", 1, Point(1, 1)),),
        (0, 0, 2, 2),
        config,
        tmp_path / "cache",
        "EPSG:4326",
        overwrite=False,
    )
    cache_path = next((tmp_path / "cache").glob("spatial-context-*.json"))
    cache_path.write_text("[]", encoding="utf-8")
    healed, _ = fetch_spatial_context(
        (Seed("seed-1", 1, Point(1, 1)),),
        (0, 0, 2, 2),
        config,
        tmp_path / "cache",
        "EPSG:4326",
        overwrite=False,
    )

    assert first == cached == healed
    assert first[0].matching_seed_ids == ("seed-1",)
    assert len(calls) == 2
    assert calls[0]["url"] == (
        "https://example.test/collections/municipalities/items"
    )
    params = calls[0]["params"]
    assert isinstance(params, dict)
    assert params["bbox"] == "0.0,0.0,2.0,2.0"
    assert params["filter"] == "status='active'"
    assert metadata["request"]["params"]["token"] == "<redacted>"


def test_wrong_shape_spatial_json_is_not_cached(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An API error payload cannot become reusable spatial context."""
    data: object = {"error": "upstream unavailable"}

    class Response:
        headers: dict[str, str] = {}
        content = json.dumps(data).encode("utf-8")

        @staticmethod
        def json() -> object:
            return data

        @staticmethod
        def raise_for_status() -> None:
            return None

    class Session:
        @staticmethod
        def get(_url: str, **_kwargs: object) -> Response:
            return Response()

    monkeypatch.setattr(
        "salabret_pipeline.prep.sources._http_session",
        lambda: Session(),
    )
    cache_dir = tmp_path / "cache"

    with pytest.raises(ValueError, match="FeatureCollection"):
        fetch_spatial_context(
            (Seed("seed-1", 1, Point(1, 1)),),
            (0, 0, 2, 2),
            {
                "enabled": True,
                "name": "Municipis",
                "source": {
                    "type": "ogc_api_features",
                    "service_url": "https://example.test/context",
                },
            },
            cache_dir,
            "EPSG:4326",
            overwrite=False,
        )

    assert not list(cache_dir.glob("spatial-context-*"))


def test_spatial_context_properties_are_output_safe() -> None:
    """Unusual Fiona values are normalized for GeoJSON and GeoPackage outputs."""
    assert _context_property(float("inf")) == "inf"
    assert _context_property(b"\x00\xff") == "00ff"
    assert _context_property({"labels": ["a", "b"]}) == (
        '{"labels": ["a", "b"]}'
    )
