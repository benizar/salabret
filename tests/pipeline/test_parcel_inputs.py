"""Tests for parcel inputs."""

import json
from pathlib import Path
import fiona
import pytest
from shapely.geometry import Point, box, mapping
from salabret_pipeline.prep.parcels import _CadastralParcelReuseIndex
from salabret_pipeline.preparation import fetch_cadastral_parcel
from salabret_pipeline.types import Seed


def test_cadastral_wfs_selects_complete_parcel_and_binds_cache_to_request(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cadastre GML must preserve the full parcel and invalidate changed queries."""
    gml = b"""<?xml version="1.0" encoding="UTF-8"?>
    <wfs:FeatureCollection
      xmlns:wfs="http://www.opengis.net/wfs/2.0"
      xmlns:gml="http://www.opengis.net/gml/3.2"
      xmlns:cp="urn:x-inspire:specification:gmlas:CadastralParcels:3.0">
      <wfs:member>
        <cp:CadastralParcel gml:id="ES.SDGC.CP.123">
          <cp:nationalCadastralReference>43001A00100001</cp:nationalCadastralReference>
          <cp:label>1</cp:label>
          <cp:geometry>
            <gml:MultiSurface srsName="EPSG::25831" srsDimension="2">
              <gml:surfaceMember>
                <gml:Surface>
                  <gml:patches>
                    <gml:PolygonPatch>
                      <gml:exterior><gml:LinearRing><gml:posList>0 0 20 0 20 10 0 10 0 0</gml:posList></gml:LinearRing></gml:exterior>
                    </gml:PolygonPatch>
                  </gml:patches>
                </gml:Surface>
              </gml:surfaceMember>
            </gml:MultiSurface>
          </cp:geometry>
        </cp:CadastralParcel>
      </wfs:member>
    </wfs:FeatureCollection>"""
    calls: list[dict[str, object]] = []

    class Response:
        content = gml

        @staticmethod
        def raise_for_status() -> None:
            return None

    class Session:
        def get(self, url: str, **kwargs: object) -> Response:
            calls.append({"url": url, **kwargs})
            return Response()

    session_options: list[dict[str, object]] = []

    def session_factory(**kwargs: object) -> Session:
        session_options.append(kwargs)
        return Session()

    monkeypatch.setattr(
        "salabret_pipeline.prep.sources._http_session",
        session_factory,
    )
    seed = Seed("seed-1", 1, Point(5, 5))
    config = {
        "enabled": True,
        "service_url": "https://example.test/wfsCP.aspx",
        "type_name": "cp:CadastralParcel",
        "query_buffer_m": 5,
        "retry_total": 6,
        "retry_backoff_factor_s": 2.0,
    }

    parcel = fetch_cadastral_parcel(
        seed,
        config,
        tmp_path / "sample",
        "EPSG:25831",
    )
    cached = fetch_cadastral_parcel(
        seed,
        config,
        tmp_path / "sample",
        "EPSG:25831",
    )
    changed = fetch_cadastral_parcel(
        seed,
        {**config, "query_buffer_m": 6},
        tmp_path / "sample",
        "EPSG:25831",
    )

    assert parcel is not None
    assert parcel.parcel_id == "43001A00100001"
    assert parcel.contains_seed is True
    assert parcel.geometry.equals(box(0, 0, 20, 10))
    assert cached == parcel
    assert changed == parcel
    assert len(calls) == 2
    assert session_options == [
        {"retry_total": 6, "backoff_factor": 2.0},
        {"retry_total": 6, "backoff_factor": 2.0},
    ]
    assert calls[0]["url"] == "https://example.test/wfsCP.aspx"
    params = calls[0]["params"]
    assert isinstance(params, dict)
    assert params["service"] == "WFS"
    assert params["version"] == "2.0.0"
    assert params["srsName"] == "EPSG::25831"
    assert params["bbox"] == "0.0,0.0,10.0,10.0"


def test_cadastral_wfs_reuses_a_known_containing_parcel(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A complete parcel response must satisfy later seeds without more HTTP."""
    gml = b"""<?xml version="1.0" encoding="UTF-8"?>
    <wfs:FeatureCollection
      xmlns:wfs="http://www.opengis.net/wfs/2.0"
      xmlns:gml="http://www.opengis.net/gml/3.2"
      xmlns:cp="urn:x-inspire:specification:gmlas:CadastralParcels:3.0">
      <wfs:member>
        <cp:CadastralParcel gml:id="ES.SDGC.CP.123">
          <cp:nationalCadastralReference>43001A00100001</cp:nationalCadastralReference>
          <cp:geometry><gml:Polygon srsName="EPSG::25831"><gml:exterior><gml:LinearRing>
            <gml:posList>0 0 20 0 20 10 0 10 0 0</gml:posList>
          </gml:LinearRing></gml:exterior></gml:Polygon></cp:geometry>
        </cp:CadastralParcel>
      </wfs:member>
    </wfs:FeatureCollection>"""
    calls = 0

    class Response:
        content = gml

        @staticmethod
        def raise_for_status() -> None:
            return None

    class Session:
        def get(self, _url: str, **_kwargs: object) -> Response:
            nonlocal calls
            calls += 1
            return Response()

    monkeypatch.setattr(
        "salabret_pipeline.prep.sources._http_session",
        lambda **_kwargs: Session(),
    )
    seeds = (
        Seed("seed-a", 1, Point(5, 5)),
        Seed("seed-b", 2, Point(15, 5)),
    )
    config = {
        "enabled": True,
        "service_url": "https://example.test/parcels",
        "type_name": "cp:CadastralParcel",
        "query_buffer_m": 1,
        "spatial_predicate": "covered_by",
    }
    reuse_index = _CadastralParcelReuseIndex(seeds, config)

    first = fetch_cadastral_parcel(
        seeds[0],
        config,
        tmp_path / "seed-a",
        "EPSG:25831",
        reuse_index=reuse_index,
    )
    second = fetch_cadastral_parcel(
        seeds[1],
        config,
        tmp_path / "seed-b",
        "EPSG:25831",
        reuse_index=reuse_index,
    )

    assert first is not None and first.contains_seed
    assert second is not None and second.contains_seed
    assert calls == 1
    assert reuse_index.manifest() == {
        "network_requests": 1,
        "exact_cache_hits": 0,
        "spatial_reuse_hits": 1,
        "validated_responses": 1,
    }
    reused_metadata = json.loads(
        (tmp_path / "seed-b" / "parcel-wfs-request.json").read_text(
            encoding="utf-8"
        )
    )
    assert reused_metadata["cache_origin"] == "spatial_reuse"
    assert reused_metadata["lookup_request"]["params"]["bbox"] == (
        "14.0,4.0,16.0,6.0"
    )
    assert reused_metadata["response_request"]["params"]["bbox"] == (
        "4.0,4.0,6.0,6.0"
    )
    fresh_index = _CadastralParcelReuseIndex(seeds, config)
    assert fetch_cadastral_parcel(
        seeds[1],
        config,
        tmp_path / "seed-b",
        "EPSG:25831",
        reuse_index=fresh_index,
    ) == second
    assert fresh_index.manifest()["exact_cache_hits"] == 1
    assert calls == 1


def test_local_cadastral_snapshot_bypasses_wfs_cache_and_http(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A local parcel source must ignore stale WFS state and avoid HTTP."""
    parcel_path = tmp_path / "parcels.gpkg"
    with fiona.open(
        parcel_path,
        "w",
        driver="GPKG",
        layer="parcels",
        schema={"geometry": "Polygon", "properties": {"parcel_id": "str"}},
        crs="EPSG:25831",
    ) as destination:
        destination.write(
            {
                "geometry": mapping(box(0, 0, 10, 10)),
                "properties": {"parcel_id": "local-1"},
            }
        )
    sample_dir = tmp_path / "sample"
    sample_dir.mkdir()
    stale_gml = sample_dir / "parcel-wfs.gml"
    stale_request = sample_dir / "parcel-wfs-request.json"
    stale_gml.write_bytes(b"stale")
    stale_request.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(
        "salabret_pipeline.prep.sources._http_session",
        lambda **_kwargs: (_ for _ in ()).throw(
            AssertionError("local parcel lookup opened HTTP")
        ),
    )

    parcel = fetch_cadastral_parcel(
        Seed("seed-local", 1, Point(5, 5)),
        {
            "enabled": True,
            "path": str(parcel_path),
            "layer": "parcels",
            "id_attribute": "parcel_id",
            "service_url": "https://example.test/ignored",
            "spatial_predicate": "covered_by",
        },
        sample_dir,
        "EPSG:25831",
    )

    assert parcel is not None
    assert parcel.parcel_id == "local-1"
    assert stale_gml.read_bytes() == b"stale"
    assert stale_request.read_text(encoding="utf-8") == "{}"


def test_invalid_parcel_xml_is_not_cached(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A parseable XML error page is rejected before parcel cache publication."""
    class Response:
        content = b"<html><body>upstream error</body></html>"

        @staticmethod
        def raise_for_status() -> None:
            return None

    class Session:
        @staticmethod
        def get(_url: str, **_kwargs: object) -> Response:
            return Response()

    monkeypatch.setattr(
        "salabret_pipeline.prep.sources._http_session",
        lambda **_kwargs: Session(),
    )
    sample_dir = tmp_path / "sample"

    with pytest.raises(ValueError, match="FeatureCollection"):
        fetch_cadastral_parcel(
            Seed("seed-1", 1, Point(1, 1)),
            {
                "enabled": True,
                "service_url": "https://example.test/parcels",
            },
            sample_dir,
            "EPSG:25831",
        )

    assert not (sample_dir / "parcel-wfs.gml").exists()
    assert not (sample_dir / "parcel-wfs-request.json").exists()


def test_malformed_parcel_cache_fetches_once_and_self_heals(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A malformed matching parcel cache is replaced by one valid response."""
    valid_gml = (
        b'<wfs:FeatureCollection xmlns:wfs="http://www.opengis.net/wfs/2.0" />'
    )
    calls = 0

    class Response:
        content = valid_gml

        @staticmethod
        def raise_for_status() -> None:
            return None

    class Session:
        def get(self, _url: str, **_kwargs: object) -> Response:
            nonlocal calls
            calls += 1
            return Response()

    monkeypatch.setattr(
        "salabret_pipeline.prep.sources._http_session",
        lambda **_kwargs: Session(),
    )
    sample_dir = tmp_path / "sample"
    config = {
        "enabled": True,
        "service_url": "https://example.test/parcels",
    }
    seed = Seed("seed-1", 1, Point(1, 1))

    assert fetch_cadastral_parcel(seed, config, sample_dir, "EPSG:25831") is None
    (sample_dir / "parcel-wfs.gml").write_bytes(b"<broken")
    assert fetch_cadastral_parcel(seed, config, sample_dir, "EPSG:25831") is None

    assert calls == 2
    assert (sample_dir / "parcel-wfs.gml").read_bytes() == valid_gml
