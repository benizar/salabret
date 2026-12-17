"""Tests for building inputs."""

import json
from pathlib import Path
import pytest
from pyproj import Transformer
from shapely.geometry import Point
from salabret_pipeline.preparation import fetch_candidate_buildings
from salabret_pipeline.types import Seed


@pytest.mark.parametrize("config", [{"enabled": False}, {}])
def test_disabled_building_acquisition_makes_no_api_call(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    config: dict[str, object],
) -> None:
    """Disabled building acquisition must return before HTTP or cache access."""
    def unexpected_session() -> None:
        raise AssertionError("building API session was created")

    monkeypatch.setattr(
        "salabret_pipeline.prep.sources._http_session",
        unexpected_session,
    )
    sample_dir = tmp_path / "sample"

    buildings = fetch_candidate_buildings(
        Seed(sample_id="seed-1", source_fid=1, point=Point(1, 1)),
        (0, 0, 2, 2),
        config,
        sample_dir,
        "EPSG:25831",
    )

    assert buildings == []
    assert not sample_dir.exists()


def test_building_api_query_is_limited_to_seed_search_radius(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Large parcel extents must not create unnecessarily large API requests."""
    calls: list[dict[str, object]] = []

    class Response:
        @staticmethod
        def raise_for_status() -> None:
            return None

        @staticmethod
        def json() -> dict[str, object]:
            return {"type": "FeatureCollection", "features": []}

    class Session:
        def get(self, url: str, **kwargs: object) -> Response:
            calls.append({"url": url, **kwargs})
            return Response()

    monkeypatch.setattr(
        "salabret_pipeline.prep.sources._http_session",
        lambda: Session(),
    )
    seed = Seed("seed-1", 1, Point(344_000, 4_553_000))

    buildings = fetch_candidate_buildings(
        seed,
        (343_000, 4_552_000, 345_000, 4_554_000),
        {
            "enabled": True,
            "collection_url": "https://example.test/buildings",
            "search_radius_m": 50,
        },
        tmp_path / "sample",
        "EPSG:25831",
    )

    transformer = Transformer.from_crs(
        "EPSG:25831", "EPSG:4326", always_xy=True
    )
    expected_west, expected_south = transformer.transform(343_950, 4_552_950)
    expected_east, expected_north = transformer.transform(344_050, 4_553_050)
    params = calls[0]["params"]
    assert isinstance(params, dict)
    assert [float(value) for value in str(params["bbox"]).split(",")] == pytest.approx(
        [expected_west, expected_south, expected_east, expected_north]
    )
    assert buildings == []


def test_wrong_shape_building_json_is_not_cached(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Building API payloads are validated before cache publication."""
    class Response:
        @staticmethod
        def raise_for_status() -> None:
            return None

        @staticmethod
        def json() -> object:
            return {"features": {"error": "not a list"}}

    class Session:
        @staticmethod
        def get(_url: str, **_kwargs: object) -> Response:
            return Response()

    monkeypatch.setattr(
        "salabret_pipeline.prep.sources._http_session",
        lambda: Session(),
    )
    sample_dir = tmp_path / "sample"

    with pytest.raises(ValueError, match="FeatureCollection"):
        fetch_candidate_buildings(
            Seed("seed-1", 1, Point(1, 1)),
            (0, 0, 2, 2),
            {
                "enabled": True,
                "collection_url": "https://example.test/buildings",
            },
            sample_dir,
            "EPSG:4326",
        )

    assert not (sample_dir / "buildings-api.json").exists()
    assert not (sample_dir / "buildings-api-request.json").exists()


def test_malformed_building_cache_fetches_once_and_self_heals(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A malformed matching building cache is invalidated and fetched once."""
    calls = 0

    class Response:
        @staticmethod
        def raise_for_status() -> None:
            return None

        @staticmethod
        def json() -> dict[str, object]:
            return {"type": "FeatureCollection", "features": []}

    class Session:
        def get(self, _url: str, **_kwargs: object) -> Response:
            nonlocal calls
            calls += 1
            return Response()

    monkeypatch.setattr(
        "salabret_pipeline.prep.sources._http_session",
        lambda: Session(),
    )
    sample_dir = tmp_path / "sample"
    config = {
        "enabled": True,
        "collection_url": "https://example.test/buildings",
    }
    seed = Seed("seed-1", 1, Point(1, 1))

    assert fetch_candidate_buildings(
        seed, (0, 0, 2, 2), config, sample_dir, "EPSG:4326"
    ) == []
    (sample_dir / "buildings-api.json").write_text("[]", encoding="utf-8")
    assert fetch_candidate_buildings(
        seed, (0, 0, 2, 2), config, sample_dir, "EPSG:4326"
    ) == []

    assert calls == 2
    assert json.loads(
        (sample_dir / "buildings-api.json").read_text(encoding="utf-8")
    )["type"] == "FeatureCollection"
