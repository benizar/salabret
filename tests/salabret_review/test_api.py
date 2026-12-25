"""API tests for the optional FastAPI review application."""

from __future__ import annotations

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from math import dist
from pathlib import Path
from threading import Event

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient
from httpx import Response
from shapely.geometry import Polygon, box, mapping, shape

from salabret_review import create_app
from salabret_review.review_workflow import (
    ALL_REVIEW_POLICY, DISTRIBUTED_REVIEW_POLICY, GENEROUS_REVIEW_POLICY, MANAGED_REVIEW_POLICY,
)


@pytest.fixture
def client(tmp_path: Path):
    """Return a test client or skip incompatible optional dependency versions."""
    app = create_app(tmp_path / "api.gpkg")
    try:
        with TestClient(app) as test_client:
            yield test_client
    except TypeError as error:
        pytest.skip(f"Incompatible optional FastAPI/httpx versions: {error}")


@pytest.mark.parametrize("policy", [
    DISTRIBUTED_REVIEW_POLICY, ALL_REVIEW_POLICY, MANAGED_REVIEW_POLICY,
])
def test_authoring_a_new_capture_does_not_change_the_review_roster(
    client: TestClient, policy: str,
) -> None:
    """Only participants can add accepted captures, independently of existing votes."""
    from salabret_review import ImportItem, ReviewService

    service = ReviewService(client.app.state.repository)
    service.create_collection("Captures", collection_id="masks", working_crs="EPSG:4326")
    service.import_items("masks", [
        ImportItem(f"mask-{index}", box(index, 41, index + 0.001, 41.001))
        for index in range(3)
    ], source_crs="EPSG:4326")
    reviewers = [service.create_reviewer(name, enroll=False).reviewer_id
                 for name in ("Ada", "Bernat", "Carla", "David")]
    service.configure_review_workflow("masks", reviewers[:3], policy=policy)
    assignments = service.repository.list_assignments("masks")
    endpoint = "/api/collections/masks/items/manual"
    payload = {"geometry": mapping(box(2.1, 41, 2.101, 41.001)), "crs": "EPSG:4326", "accept": True}
    assert client.post(endpoint, headers={"X-Reviewer-ID": reviewers[3]}, json=payload).status_code == 409
    response = client.post(endpoint, headers={"X-Reviewer-ID": reviewers[0]}, json=payload)
    assert response.status_code == 201
    item_id = response.json()["properties"]["_proposal_materialized_item_id"]
    assert service.repository.get_item("masks", item_id).review_state == "reviewed"
    assert service.repository.list_assignments("masks") == assignments
    assert [item.item_id for item in service.active_items("masks")] == [item_id]
    revision = client.put("/api/collections/masks/items/batch/geometry", headers={
        "X-Reviewer-ID": reviewers[0],
    }, json={"crs": "EPSG:4326", "accept": True, "items": [{
        "item_id": item_id, "version": 1, "assignment_version": 1,
        "geometry": mapping(box(2.1, 41, 2.102, 41.001)),
    }]})
    assert revision.status_code == 200
    assert service.repository.get_item("masks", item_id).version == 2
    assert service.repository.list_assignments("masks") == assignments


@pytest.mark.parametrize("policy", [
    "single", DISTRIBUTED_REVIEW_POLICY, ALL_REVIEW_POLICY, MANAGED_REVIEW_POLICY, GENEROUS_REVIEW_POLICY,
])
def test_duplicate_pending_captures_and_decide_group(client: TestClient, policy: str) -> None:
    """Copies retain lineage, stay with their author and take one atomic decision."""
    from salabret_review import ImportItem, ReviewService

    service = ReviewService(client.app.state.repository)
    service.create_collection("Captures", collection_id="masks", working_crs="EPSG:4326")
    service.import_items("masks", [
        ImportItem(f"mask-{i}", box(i, 41, i + 0.001, 41.001),
                   properties={"source_fid": i, "source_chip_refs": ["sample:chip"]})
        for i in range(3)
    ], source_crs="EPSG:4326")
    reviewers = [service.create_reviewer(name, enroll=False).reviewer_id for name in ("Ada", "Biel", "Carla")]
    managed = policy != "single"
    if managed:
        service.configure_review_workflow(
            "masks", reviewers, policy=policy, batch_size=3 if policy == GENEROUS_REVIEW_POLICY else None,
        )
    if policy == GENEROUS_REVIEW_POLICY:
        service.claim_review_batch("masks", reviewers[0])
    headers = {"X-Reviewer-ID": reviewers[0]}
    base = "/api/collections/masks"
    endpoint = base + "/items/duplicate"
    payload = {"item_id": "mask-0", "version": 1, "geometry": mapping(box(-1, 41, -0.999, 41.001))}
    assert client.post(endpoint, headers=headers, json={**payload, "version": 2}).status_code == 409
    copies = []
    for x in (-1, -2):
        response = client.post(endpoint, headers=headers, json={
            **payload, "geometry": mapping(box(x, 41, x + 0.001, 41.001)),
        })
        assert response.status_code == 201
        props = response.json()["properties"]
        assert props["_review_state"] == "pending" and props["_review_manually_created"]
        assert props["source_fid"] == 0 and props["source_chip_refs"] == ["sample:chip"]
        assert props["created_from_review_item_id"] == "mask-0"
        assert props["created_from_review_item_version"] == 1
        copies.append(response.json()["id"])
    queue = base + ("/review-queue" if managed else "/items")
    assert [f["id"] for f in client.get(queue, headers=headers).json()["features"]][-2:] == copies
    if policy == GENEROUS_REVIEW_POLICY:
        assert service.repository.review_pool("masks")[2] == 0
    items = [{"item_id": name, "version": 1, "assignment_version": 1} for name in ["mask-0", *copies]]
    if managed:
        peer = {"X-Reviewer-ID": reviewers[1]}
        assert client.post(base + "/reviews/batch", headers=peer, json={
            "items": items[1:], "decision": "include",
        }).status_code in {404, 409}
    action = base + ("/reviews/batch" if managed else "/items/batch/accept")
    stale = [*items[:-1], {**items[-1], "version": 2}]
    assert client.post(action, headers=headers, json={"items": stale, "decision": "include"}).status_code == 409
    assert all(item.version == 1 for item in service.repository.list_items("masks"))
    if policy in (ALL_REVIEW_POLICY, MANAGED_REVIEW_POLICY):
        edited = {**items[1], "geometry": mapping(box(-1, 41, -0.998, 41.001))}
        body = {"items": [items[0], edited, items[2]], "accept": True, "crs": "EPSG:4326"}
        geometry_url = base + "/items/batch/geometry"
        assert client.put(geometry_url, headers=headers, json={
            **body, "items": [edited, {**items[0], "geometry": edited["geometry"]}],
        }).status_code == 422
        assert client.put(geometry_url, headers=headers, json=body).status_code == 200
        assert service.repository.get_item("masks", "mask-0").review_state == "pending"
    else:
        assert client.post(action, headers=headers, json={"items": items, "decision": "include"}).status_code == 200
    for name in copies:
        item = service.repository.get_item("masks", name)
        assert item.review_state == "reviewed" and item.version == 2
    if not managed:
        assert len(service.repository.latest_undo_target("masks")) == 3


def test_legacy_roi_evidence_uses_recorded_context_bounds(tmp_path: Path) -> None:
    """Prepared areas survive closing the run, including areas without chips."""
    from salabret_pipeline.gis_outputs.metadata import write_run_metadata

    workspace = tmp_path / "review.gpkg"
    with TestClient(create_app(workspace)) as client:
        write_run_metadata(workspace, tmp_path / "run.yaml", {
            "outputs": {"crs": "EPSG:4326"},
            "samples": [
                {"sample_id": "west", "context_bounds": [1.0, 41.0, 1.1, 41.1]},
                {"sample_id": "east", "context_bounds": [1.2, 41.0, 1.3, 41.1]},
            ],
        })
        coverage = client.get("/api/evidence/coverage").json()
        assert coverage["counts"]["roi_bounds"] == 2
        assert coverage["bounds"] == [1.0, 41.0, 1.3, 41.1]
        url = "/api/evidence/roi_bounds"
        viewport = {"minx": 1.04, "miny": 41.04, "maxx": 1.06, "maxy": 41.06, "limit": 1}
        visible = client.get(url, params=viewport).json()
        assert [feature["id"] for feature in visible["features"]] == ["west"]
        assert not visible["truncated"]
        assert client.get(url, params={"limit": 1}).json()["truncated"]
        selected = client.get(url, params={"sample_id": "east"}).json()
        assert [feature["id"] for feature in selected["features"]] == ["east"]


def test_geometry_preview_leaves_holes_and_does_not_save(client: TestClient) -> None:
    """Preview simplification without filling holes or editing the collection."""
    collection = "/api/collections/preview"
    assert client.post("/api/collections", json={
        "name": "Preview", "collection_id": "preview", "working_crs": "EPSG:4326",
    }).status_code == 201
    polygon = Polygon(
        [(1, 41), (1.001, 41), (1.002, 41.002), (1, 41.002), (0.999, 41.001)],
        [[(1, 41.001), (1.001, 41.001), (1.001, 41.0015), (1, 41.0015)]],
    )
    payload = {"geometry": mapping(polygon), "operation": "simplify"}
    endpoint = collection + "/geometry-preview"
    limits = client.post(endpoint, json={**payload, "operation": "limits"}).json()
    assert 6 <= limits["minimum_vertices"] <= limits["vertices"] == 9
    assert client.post(endpoint, json={**payload, "maximum_vertices": 3}).status_code == 422
    preview = client.post(endpoint, json={**payload, "maximum_vertices": 8})
    assert preview.status_code == 200
    assert preview.json()["vertices"] <= 8
    assert len(shape(preview.json()["geometry"]).interiors) == 1
    assert client.get(collection + "/items").json()["features"] == []


def test_autoforms_batch_matches_individual_previews(client: TestClient) -> None:
    """Apply one signed native-pixel margin independently to each capture."""
    from salabret_pipeline.gis_outputs.metadata import write_run_metadata

    workspace = client.app.state.repository.path
    write_run_metadata(workspace, workspace.with_name("run.yaml"), {"imagery": {"resolution_m": 0.25}})
    collection = "/api/collections/batch-preview"
    assert client.post("/api/collections", json={
        "name": "Bulk preview", "collection_id": "batch-preview", "working_crs": "EPSG:25831",
    }).status_code == 201
    endpoint = collection + "/geometry-preview"
    payload = {"operation": "auto_edit", "shape_operation": "rectangle", "pixels": 2}
    contours = [
        {"item_id": "a", "geometry": mapping(Polygon([(1, 41), (1.001, 41), (1, 41.001)]))},
        {"item_id": "b", "geometry": mapping(Polygon([(1, 42), (1.002, 42), (1, 42.001)]))},
    ]
    response = client.post(endpoint + "/batch", json={**payload, "items": contours})
    assert response.status_code == 200
    assert response.json() == [
        client.post(endpoint, json={**payload, **contour}).json() for contour in contours
    ]
    failure = client.post(endpoint + "/batch", json={**payload, "items": [contours[0], {"item_id": "b"}]})
    assert failure.status_code == 422 and failure.json()["detail"].startswith("b:")
    assert client.get(collection + "/items").json()["features"] == []


def test_save_status_reports_wal_blocked_by_a_reader(client: TestClient) -> None:
    """Committed review writes remain available while an older read snapshot pins the WAL."""
    workspace = client.app.state.repository.path
    collection = "/api/collections/durable"
    assert client.post("/api/collections", json={
        "name": "Durable", "collection_id": "durable", "working_crs": "EPSG:4326",
    }).status_code == 201
    status_url = "/api/save-status"
    assert client.post(status_url).json() == {"layers_pending": False, "wal_pending": False}
    with closing(sqlite3.connect(workspace)) as reader:
        assert reader.execute("PRAGMA journal_mode = WAL").fetchone()[0] == "wal"
        reader.execute("BEGIN")
        assert reader.execute("SELECT COUNT(*) FROM gr_items").fetchone()[0] == 0
        response = client.post(collection + "/items/manual", json={
            "crs": "EPSG:4326",
            "geometry": mapping(Polygon([(1, 41), (1.001, 41), (1, 41.001)])),
        })
        assert response.status_code == 201
        assert client.get(status_url).json() == {"layers_pending": True, "wal_pending": True}
        assert client.post(status_url).json()["wal_pending"] is True
        assert len(client.get(collection + "/items").json()["features"]) == 1
        reader.rollback()
    assert client.post(status_url).json() == {"layers_pending": False, "wal_pending": False}


def test_review_changes_flush_without_using_save_button(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The service updates both GeoPackage layers after writes without a client flush."""
    from salabret_review import GeoPackageReviewRepository, ReviewService, app

    monkeypatch.setattr(app, "_AUTOSAVE_INTERVAL_SECONDS", 0.02)
    workspace = tmp_path / "autosave.gpkg"
    ReviewService(GeoPackageReviewRepository(workspace)).create_collection(
        "Captures", collection_id="masks", working_crs="EPSG:4326",
    )
    application = create_app(workspace)
    repository = application.state.repository
    synchronize = repository.synchronize_review
    saved = Event()

    def report_autosave() -> dict[str, bool]:
        state = synchronize()
        if not any(state.values()) and repository.list_items("masks"):
            saved.set()
        return state

    monkeypatch.setattr(repository, "synchronize_review", report_autosave)
    with TestClient(application) as client:
        assert client.post("/api/collections/masks/items/manual", json={
            "crs": "EPSG:4326", "geometry": mapping(box(1, 41, 1.001, 41.001)), "accept": True,
        }).status_code == 201
        assert saved.wait(5)
        with closing(sqlite3.connect(repository.path)) as conn:
            assert conn.execute("SELECT COUNT(*) FROM review_items").fetchone()[0] == 1
            assert conn.execute("SELECT COUNT(*) FROM review_history").fetchone()[0] >= 1


def test_synchronize_waits_for_evidence_read(
    client: TestClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Keep polygon evidence reads out of the GeoPackage layer-rewrite transaction."""
    from salabret_review import app

    workspace, = client.get("/api/workspaces").json()
    prefix = f"/api/workspaces/{workspace['workspace_id']}"
    assert client.post(prefix + "/collections", json={
        "name": "Contours", "collection_id": "masks", "working_crs": "EPSG:4326",
    }).status_code == 201
    repository = client.app.state.repository
    reading = Event()
    release = Event()
    synchronizing = Event()
    rewriting = Event()
    read_layers = app.list_evidence_layers
    synchronize = repository.synchronize_review
    rewrite_layers = repository._sync_review_layers

    def delayed_read(path: Path) -> list[str]:
        reading.set()
        assert release.wait(5)
        return read_layers(path)

    def start_sync() -> dict[str, bool]:
        synchronizing.set()
        return synchronize()

    def record_rewrite() -> None:
        rewriting.set()
        rewrite_layers()

    monkeypatch.setattr(app, "list_evidence_layers", delayed_read)
    monkeypatch.setattr(repository, "synchronize_review", start_sync)
    monkeypatch.setattr(repository, "_sync_review_layers", record_rewrite)
    with ThreadPoolExecutor(max_workers=2) as workers:
        layers = workers.submit(client.get, prefix + "/evidence/layers")
        try:
            assert reading.wait(5)
            sync = workers.submit(client.post, prefix + "/save-status")
            assert synchronizing.wait(5)
            assert not rewriting.wait(0.1)
        finally:
            release.set()
        assert layers.result().status_code == 200
        assert sync.result().json() == {"layers_pending": False, "wal_pending": False}
    assert rewriting.is_set()


def test_save_and_accept_geometry_as_one_audited_edit(client: TestClient) -> None:
    """A stale item prevents partial writes, and undo restores geometry and decision."""
    collection = "/api/collections/edits"
    assert client.post("/api/collections", json={
        "name": "Edits", "collection_id": "edits", "working_crs": "EPSG:4326",
    }).status_code == 201
    before = Polygon([(1, 41), (1.01, 41), (1.01, 41.01), (1, 41.01)])
    after = Polygon([(1, 41), (1.01, 41), (1.01, 41.01)])
    features = [{"type": "Feature", "id": item, "geometry": mapping(before)} for item in ("a", "b")]
    assert client.post(collection + "/items/import", json={
        "source_crs": "EPSG:4326",
        "geojson": {"type": "FeatureCollection", "features": features},
    }).status_code == 201
    endpoint = collection + "/items/batch/geometry"
    first = {
        "item_id": "a", "version": 1, "geometry": mapping(after),
        "geometry_tools": ["auto_edit:rectangle", "buffer", "move_vertex"],
    }
    second = {"item_id": "b", "version": 1}
    payload = {"crs": "EPSG:4326", "accept": True}
    assert client.put(endpoint, json={**payload, "items": [first, {**second, "version": 2}]}).status_code == 409
    stored = client.get(collection + "/items/a").json()
    assert stored["properties"]["_review_state"] == "pending" and shape(stored["geometry"]).equals(before)
    edited = client.put(endpoint, json={**payload, "items": [first, second]}).json()["features"]
    assert all(feature["properties"]["_review_state"] == "reviewed" for feature in edited)
    assert edited[0]["properties"]["_review_geometry_edited"] is True
    assert edited[1]["properties"]["_review_geometry_edited"] is False
    assert shape(edited[0]["geometry"]).equals(after)
    events = client.get(collection + "/events", params={"item_id": "a"}).json()
    assert events[-1]["payload"]["geometry_tools"] == first["geometry_tools"]
    usage = client.get(collection + "/geometry-usage").json()
    assert usage["recorded_edits"] == 1
    assert usage["sequences"] == [{"tools": first["geometry_tools"], "count": 1}]
    initial = client.app.state.repository.list_versions("edits", item_id="a")[0]
    assert initial.geometry.equals(before)
    reply = client.post(collection + "/items/batch/undo", json={"items": [{"item_id": "a", "version": 2}]})
    restored = reply.json()["features"][0]
    assert restored["properties"]["_review_state"] == "pending" and shape(restored["geometry"]).equals(before)


def test_undo_latest_review_decision_without_saving_provisional_geometry(client: TestClient) -> None:
    """Reject draft geometry for doubts and discards, and undo only saved decisions."""
    collection = "/api/collections/decisions"
    assert client.post("/api/collections", json={
        "name": "Decisions", "collection_id": "decisions", "working_crs": "EPSG:4326",
    }).status_code == 201
    before = Polygon([(1, 41), (1.01, 41), (1.01, 41.01), (1, 41.01)])
    after = Polygon([(1, 41), (1.01, 41), (1.01, 41.01)])
    assert client.post(collection + "/items/import", json={
        "source_crs": "EPSG:4326",
        "geojson": {"type": "FeatureCollection", "features": [
            {"type": "Feature", "id": item, "geometry": mapping(before)} for item in ("a", "b", "c")
        ]},
    }).status_code == 201
    endpoint = collection + "/items/batch/geometry"
    draft = {
        "crs": "EPSG:4326", "review_action": "follow-up", "category": "fieldwork", "note": "Comprova la coberta",
        "items": [{"item_id": "a", "version": 1, "geometry": mapping(after)}],
    }
    assert client.put(endpoint, json=draft).status_code == 422
    follow_up = client.post(collection + "/items/batch/follow-up", json={
        "category": "fieldwork", "note": "Comprova la coberta",
        "items": [{"item_id": "a", "version": 1}],
    }).json()["features"][0]
    assert follow_up["properties"]["_review_geometry_edited"] is False
    assert follow_up["properties"]["review_follow_up"] == "fieldwork"
    assert follow_up["properties"]["_review_state"] == "pending"
    assert shape(follow_up["geometry"]).equals(before)
    undo_endpoint = collection + "/items/batch/undo"
    stale_target = client.get(collection + "/undo-target").json()
    assert client.put(endpoint, json={
        "crs": "EPSG:4326", "review_action": "remove", "reason": "incorrect_segmentation",
        "items": [{"item_id": "b", "version": 1, "geometry": mapping(after)}, {"item_id": "c", "version": 1}],
    }).status_code == 422
    removed = client.post(collection + "/items/batch/remove", json={
        "reason": "incorrect_segmentation",
        "items": [{"item_id": "b", "version": 1}, {"item_id": "c", "version": 1}],
    }).json()["features"]
    assert all(feature["properties"]["_review_decision"] == "remove" for feature in removed)
    assert all(shape(feature["geometry"]).equals(before) for feature in removed)

    assert client.post(undo_endpoint, json={**stale_target, "latest_only": True}).status_code == 409
    target = client.get(collection + "/undo-target").json()
    assert target["items"] == [{"item_id": "b", "version": 2}, {"item_id": "c", "version": 2}]
    restored = client.post(undo_endpoint, json={**target, "latest_only": True}).json()["features"]
    assert all(feature["properties"]["_review_state"] == "pending" for feature in restored)
    assert all(shape(feature["geometry"]).equals(before) for feature in restored)
    target = client.get(collection + "/undo-target").json()
    assert target["items"] == [{"item_id": "a", "version": 2}]
    restored = client.post(undo_endpoint, json=target).json()["features"][0]
    assert "review_follow_up" not in restored["properties"]
    assert shape(restored["geometry"]).equals(before)
    assert client.get(collection + "/undo-target").json()["items"] == []

    split = client.put(collection + "/items/a/split", json={
        "version": restored["properties"]["_review_version"],
        "crs": "EPSG:4326",
        "geometry": mapping(before),
        "line": {"type": "LineString", "coordinates": [[1.004, 40.999], [1.004, 41.012]]},
        "review_action": "remove",
        "reason": "incorrect_segmentation",
    })
    assert split.status_code == 422
    assert len(client.get(collection + "/items").json()["features"]) == 3


def test_geometry_batch_accepts_edits_and_undo_restores_decisions(client: TestClient) -> None:
    """Commit contours and acceptance together, retaining prior decisions in history."""
    collection = "/api/collections/geometry-only"
    assert client.post("/api/collections", json={
        "name": "Contours", "collection_id": "geometry-only", "working_crs": "EPSG:4326",
    }).status_code == 201
    before = Polygon([(1, 41), (1.01, 41), (1.01, 41.01), (1, 41.01)])
    after = Polygon([(1, 41), (1.01, 41), (1.01, 41.01)])
    assert client.post(collection + "/items/import", json={
        "source_crs": "EPSG:4326",
        "geojson": {"type": "FeatureCollection", "features": [
            {"type": "Feature", "id": item, "geometry": mapping(before)} for item in ("a", "b", "c")
        ]},
    }).status_code == 201
    assert client.post(collection + "/items/a/accept", json={"version": 1}).status_code == 200
    assert client.post(collection + "/items/b/remove", json={
        "version": 1, "reason": "incorrect_segmentation",
    }).status_code == 200
    assert client.post(collection + "/items/c/follow-up", json={
        "version": 1, "category": "fieldwork", "note": "Comprova la coberta",
    }).status_code == 200
    payload = {
        "crs": "EPSG:4326",
        "items": [{"item_id": item, "version": 2, "geometry": mapping(after)} for item in ("a", "b", "c")],
    }
    endpoint = collection + "/items/batch/geometry"
    assert client.put(endpoint, json={**payload, "preserve_review": True}).status_code == 422
    updated = client.put(endpoint, json=payload)
    assert updated.status_code == 200
    for edited in updated.json()["features"]:
        assert shape(edited["geometry"]).equals(after)
        assert edited["properties"]["_review_geometry_edited"] is True
        assert edited["properties"]["_review_state"] == "reviewed"
        assert edited["properties"]["_review_decision"] == "include"
        assert "review_follow_up" not in edited["properties"]
    target = client.get(collection + "/undo-target").json()
    restored = client.post(collection + "/items/batch/undo", json=target)
    assert restored.status_code == 200
    accepted, discarded, doubt = restored.json()["features"]
    for original in (accepted, discarded, doubt):
        assert shape(original["geometry"]).equals(before)
        assert original["properties"]["_review_geometry_edited"] is False
    assert accepted["properties"]["_review_state"] == "reviewed"
    assert accepted["properties"]["_review_decision"] == "include"
    assert discarded["properties"]["_review_decision"] == "remove"
    assert discarded["properties"]["_review_removal_reason"] == "incorrect_segmentation"
    assert doubt["properties"]["_review_state"] == "pending"
    assert doubt["properties"]["review_follow_up"] == "fieldwork"
    assert doubt["properties"]["review_follow_up_note"] == "Comprova la coberta"
    originals = client.get(collection + "/original-geometries").json()["features"]
    assert [feature["id"] for feature in originals] == ["a", "b", "c"]
    assert all(shape(feature["geometry"]).equals(before) for feature in originals)


def test_shape_rotation_symmetry_and_pixel_buffer_are_previews(client: TestClient) -> None:
    """Keep the geometry area for templates and measure a signed buffer in native pixels."""
    from pyproj import Transformer
    from shapely.ops import transform
    from salabret_pipeline.gis_outputs.metadata import write_run_metadata

    workspace = client.app.state.repository.path
    write_run_metadata(workspace, workspace.with_name("run.yaml"), {"imagery": {"resolution_m": 0.25}})
    assert client.get("/api/evidence/coverage").json()["pixel_size_m"] == 0.25
    collection = "/api/collections/tools"
    assert client.post("/api/collections", json={
        "name": "Tools", "collection_id": "tools", "working_crs": "EPSG:25831",
    }).status_code == 201
    polygon = Polygon([(350000, 4550000), (350008, 4550000), (350008, 4550004), (350000, 4550004)])
    to_wgs = Transformer.from_crs(25831, 4326, always_xy=True).transform
    to_native = Transformer.from_crs(4326, 25831, always_xy=True).transform
    endpoint = collection + "/geometry-preview"

    def preview(geometry: Polygon, operation: str, **parameters: int | float | str) -> Polygon:
        response = client.post(endpoint, json={
            "geometry": mapping(transform(to_wgs, geometry)), "operation": operation, **parameters,
        })
        assert response.status_code == 200, response.text
        return transform(to_native, shape(response.json()["geometry"]))

    corner = preview(polygon, "l_shape")
    assert len(corner.exterior.coords) == 7
    assert corner.area == pytest.approx(polygon.area)
    assert corner.centroid.distance(polygon.centroid) < 1e-6
    outer = list(corner.exterior.coords)
    assert dist(outer[0], outer[1]) / dist(outer[0], outer[-2]) == pytest.approx(2)
    equal_arms = list(preview(polygon, "l_angle").exterior.coords)
    assert dist(equal_arms[0], equal_arms[1]) == pytest.approx(dist(equal_arms[0], equal_arms[-2]))
    assert preview(corner, "mirror").equals_exact(preview(corner, "mirror_horizontal"), 1e-8)
    assert preview(corner, "mirror_vertical").symmetric_difference(corner).area > 1
    for template in ("equilateral", "isosceles", "right", "scalene"):
        triangle = preview(polygon, f"triangle_{template}")
        assert len(triangle.exterior.coords) == 4
        assert triangle.area == pytest.approx(polygon.area)
        assert triangle.centroid.distance(polygon.centroid) < 1e-6
    hexagon = preview(polygon, "hexagon")
    assert len(hexagon.exterior.coords) == 7
    assert hexagon.area == pytest.approx(polygon.area)
    assert hexagon.centroid.distance(polygon.centroid) < 1e-6
    trapezoid = preview(polygon, "trapezoid")
    assert len(trapezoid.exterior.coords) == 5
    assert trapezoid.area == pytest.approx(polygon.area)
    assert trapezoid.centroid.distance(polygon.centroid) < 1e-6
    recessed = Polygon([
        (350000, 4550000), (350010, 4550000), (350010, 4550010), (350007, 4550010),
        (350007, 4550002), (350003, 4550002), (350003, 4550010), (350000, 4550010),
    ]).segmentize(1)
    convex = preview(recessed, "convex_hull")
    concave = preview(recessed, "concave_hull")
    assert convex.symmetric_difference(recessed.convex_hull).area < 1e-6
    assert recessed.difference(concave).area < 1e-6
    assert concave.area < convex.area
    assert preview(polygon, "rotate", angle=90).bounds == pytest.approx(
        (350002, 4549998, 350006, 4550006), abs=1e-6,
    )
    assert preview(polygon, "buffer", pixels=2).area == pytest.approx(45)
    assert preview(polygon, "auto_edit", pixels=0).area == pytest.approx(polygon.area)
    assert preview(polygon, "auto_edit", pixels=2).area == pytest.approx(45)
    assert preview(polygon, "auto_edit", pixels=-2).area == pytest.approx(21)
    angle = preview(polygon, "l_angle")
    pilot_angle = preview(polygon, "auto_edit", shape_operation="l_angle", pixels=2)
    assert pilot_angle.symmetric_difference(angle.buffer(0.5, join_style="mitre")).area < 1e-6
    eroded_angle = preview(polygon, "auto_edit", shape_operation="l_angle", pixels=-2)
    assert eroded_angle.symmetric_difference(angle.buffer(-0.5, join_style="mitre")).area < 1e-6
    pilot_hull = preview(recessed, "auto_edit", shape_operation="convex_hull", pixels=0)
    assert pilot_hull.symmetric_difference(convex).area < 1e-6
    assert client.post(endpoint, json={
        "geometry": mapping(transform(to_wgs, polygon)), "operation": "auto_edit", "pixels": -40,
    }).status_code == 422
    assert client.post(endpoint, json={
        "geometry": mapping(transform(to_wgs, polygon)), "operation": "auto_edit", "shape_operation": "split",
    }).status_code == 422
    assert preview(polygon, "buffer", pixels=-2).area == pytest.approx(21)
    assert client.post(endpoint, json={
        "geometry": mapping(transform(to_wgs, polygon)), "operation": "buffer", "pixels": -40,
    }).status_code == 422
    assert client.get(collection + "/items").json()["features"] == []


def test_split_capture_preview_save_and_undo(client: TestClient) -> None:
    """Split one mask into independent, audited items without leaving overlaps."""
    collection = "/api/collections/cuts"
    assert client.post("/api/collections", json={
        "name": "Cuts", "collection_id": "cuts", "working_crs": "EPSG:4326",
    }).status_code == 201
    source = Polygon([(1, 41), (1.004, 41), (1.004, 41.002), (1, 41.002)])
    geometry = mapping(source)
    feature = {"type": "Feature", "id": "original", "geometry": geometry,
               "properties": {"source_chip_refs": ["sample:chip"]}}
    assert client.post(collection + "/items/import", json={
        "source_crs": "EPSG:4326", "geojson": {"type": "FeatureCollection", "features": [feature]},
    }).status_code == 201
    line = {"type": "LineString", "coordinates": [[1.001, 40.999], [1.001, 41.003]]}
    payload = {"geometry": geometry, "line": line, "crs": "EPSG:4326", "accept": True}
    miss = {"type": "LineString", "coordinates": [[1.1, 40.999], [1.1, 41.003]]}
    assert client.post(collection + "/geometry-preview", json={
        **payload, "operation": "split", "line": miss,
    }).status_code == 422
    preview = client.post(collection + "/geometry-preview", json={**payload, "operation": "split"})
    assert preview.status_code == 200 and len(preview.json()["parts"]) == 2
    assert len(client.get(collection + "/items").json()["features"]) == 1
    endpoint = collection + "/items/original/split"
    assert client.put(endpoint, json={**payload, "version": 2}).status_code == 409
    assert len(client.get(collection + "/items").json()["features"]) == 1
    saved = client.put(endpoint, json={**payload, "version": 1})
    assert saved.status_code == 200, saved.text
    parts = {feature["id"]: feature for feature in saved.json()["features"]}
    primary = parts.pop("original")
    part, = parts.values()
    assert part["properties"]["split_from_item_id"] == "original"
    assert part["properties"]["source_chip_refs"] == ["sample:chip"]
    assert all(feature["properties"]["_review_state"] == "reviewed" for feature in (primary, part))
    assert shape(primary["geometry"]).area > shape(part["geometry"]).area
    assert shape(primary["geometry"]).union(shape(part["geometry"])).equals(source)
    assert shape(primary["geometry"]).intersection(shape(part["geometry"])).area == 0
    reference, = client.get(collection + "/original-geometries").json()["features"]
    assert reference["id"] == "original" and shape(reference["geometry"]).equals(source)
    assert reference["properties"] == {"review_item_ids": ["original", part["id"]]}
    restored = client.post(collection + "/items/batch/undo", json={
        "items": [{"item_id": "original", "version": 2}],
    })
    assert restored.status_code == 200, restored.text
    assert shape(client.get(collection + "/items/original").json()["geometry"]).equals(source)
    child = client.get(collection + f"/items/{part['id']}").json()
    assert child["properties"]["_review_decision"] == "remove"
    assert not child["properties"]["_review_can_undo"]

    cuts = [
        {"part": 0, "line": line},
        {"part": 0, "line": {
            "type": "LineString", "coordinates": [[0.999, 41.001], [1.002, 41.0015], [1.005, 41.001]],
        }},
    ]
    multiple = {key: value for key, value in payload.items() if key != "line"}
    multiple["cuts"] = cuts
    preview_multiple = client.post(collection + "/geometry-preview", json={**multiple, "operation": "split"})
    assert preview_multiple.status_code == 200 and len(preview_multiple.json()["parts"]) == 3
    untouched = shape(preview.json()["parts"][1])
    assert any(shape(piece).equals(untouched) for piece in preview_multiple.json()["parts"])
    saved_multiple = client.put(endpoint, json={**multiple, "version": 3})
    assert saved_multiple.status_code == 200 and len(saved_multiple.json()["features"]) == 3
    restored_multiple = client.post(collection + "/items/batch/undo", json={
        "items": [{"item_id": "original", "version": 4}],
    })
    assert restored_multiple.status_code == 200
    assert shape(client.get(collection + "/items/original").json()["geometry"]).equals(source)
    assert len(client.get(collection + "/export.geojson").json()["features"]) == 1
    assert client.post(collection + "/items/manual", json={
        "geometry": geometry, "crs": "EPSG:4326",
    }).status_code == 201
    assert [feature["id"] for feature in client.get(
        collection + "/original-geometries",
    ).json()["features"]] == ["original"]


def test_magic_shape_uses_the_editable_catalog(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Resolve the closest shape server-side and expose an editable catalogue."""
    from salabret_review import shape_catalog

    collection = "/api/collections/shapes"
    assert client.post("/api/collections", json={
        "name": "Shapes", "collection_id": "shapes", "working_crs": "EPSG:25831",
    }).status_code == 201
    geometry = Polygon([
        (1.001, 41), (1.003, 41), (1.003, 41.0001), (1.001, 41.0001),
    ])
    payload = {"geometry": mapping(geometry), "operation": "auto_shape"}
    endpoint = collection + "/geometry-preview"
    selected = client.post(endpoint, json=payload).json()
    assert selected["shape_id"] == "rectangle" and selected["vertices"] == 4
    path = tmp_path / "custom-shapes.yaml"
    monkeypatch.setattr(shape_catalog, "CATALOG", path)
    path.write_text(
        "shapes:\n  - id: diamond\n    label: Diamant\n"
        "    vertices: [[0, 0.5], [0.5, 0], [1, 0.5], [0.5, 1]]\n",
        encoding="utf-8",
    )
    assert client.get("/api/geometry-shapes").json() == [{
        "id": "diamond", "label": "Diamant",
        "vertices": [[0, 0.5], [0.5, 0], [1, 0.5], [0.5, 1]],
    }]
    assert client.post(endpoint, json=payload).json()["shape_id"] == "diamond"
    assert client.post(endpoint, json={**payload, "operation": "diamond"}).json()["vertices"] == 4
    path.write_text(path.read_text(encoding="utf-8").replace("Diamant", "Rombe"), encoding="utf-8")
    assert client.get("/api/geometry-shapes").json()[0]["label"] == "Rombe"


def test_rectangle_preview_covers_both_ends_of_a_rotated_row(client: TestClient) -> None:
    """Manual and automatic rectangles enclose the original before any pilot margin."""
    from shapely.affinity import rotate, translate

    from salabret_review.geometry_tools import project_geometry

    crs = "EPSG:25831"
    collection = "/api/collections/row"
    assert client.post("/api/collections", json={
        "name": "Row", "collection_id": "row", "working_crs": crs,
    }).status_code == 201
    row = Polygon([
        (0, 1.5), (3, 0.6), (60, 0.6), (68, 0), (78, 0.7), (118, 0.7),
        (120, 1.4), (120, 6), (117, 7), (73, 7), (60, 8), (52, 7), (4, 7), (0, 6),
    ])
    geometry = translate(rotate(row, 23), 350_000, 4_550_000)
    expected = geometry.minimum_rotated_rectangle
    preview_input = mapping(project_geometry(geometry, crs, "EPSG:4326"))
    for operation in ("rectangle", "auto_shape", "auto_edit"):
        response = client.post(collection + "/geometry-preview", json={
            "geometry": preview_input,
            "operation": operation,
            "pixels": 0,
        })
        assert response.status_code == 200
        preview = response.json()
        assert preview["vertices"] == 4
        if operation != "rectangle":
            assert preview["shape_id"] == "rectangle"
        fitted = project_geometry(shape(preview["geometry"]), "EPSG:4326", crs)
        assert fitted.buffer(1e-7).covers(geometry)
        assert fitted.area == pytest.approx(expected.area)
    assert client.get(collection + "/items").json()["features"] == []


def test_magic_shape_uses_active_presets(client: TestClient) -> None:
    """Manual choices and automatic fitting share the active catalogue."""
    from shapely.affinity import scale, translate

    from salabret_review.geometry_tools import project_geometry
    from salabret_review.shape_catalog import load_shape_catalog

    templates = load_shape_catalog()
    shapes = client.get("/api/geometry-shapes", params={"automatic_only": True}).json()
    assert {entry["id"] for entry in shapes} == {
        "rectangle", "l_shape", "l_angle", "hexagon", "clipped_triangle", "trapezoid_on_rectangle",
        "clipped_right_trapezoid",
    }
    assert {"trapezoid", "clipped_trapezoid"} <= {
        entry["id"] for entry in client.get("/api/geometry-shapes").json()
    }
    crs = "EPSG:25831"
    collection = "/api/collections/clipped"
    assert client.post("/api/collections", json={
        "name": "Clipped corners", "collection_id": "clipped", "working_crs": crs,
    }).status_code == 201
    expected_vertices = {"clipped_triangle": 6, "trapezoid_on_rectangle": 6, "clipped_right_trapezoid": 8}
    for template_id, vertices in expected_vertices.items():
        template = templates[template_id]
        geometry = translate(scale(template.polygon, 20, 20), 350_000, 4_550_000)
        for operation in ("auto_shape", "auto_edit"):
            preview = client.post(collection + "/geometry-preview", json={
                "geometry": mapping(project_geometry(geometry, crs, "EPSG:4326")),
                "operation": operation,
                "pixels": 0,
            }).json()
            assert preview["shape_id"] == template_id and preview["vertices"] == vertices

    base = templates["trapezoid_on_rectangle"].polygon
    preview_input = mapping(project_geometry(
        translate(scale(base, 20, 20), 350_000, 4_550_000), crs, "EPSG:4326",
    ))
    preview = client.post(collection + "/geometry-preview", json={
        "geometry": preview_input, "operation": "trapezoid_on_rectangle",
    }).json()
    fitted = project_geometry(shape(preview["geometry"]), "EPSG:4326", crs)
    points = list(fitted.exterior.coords)[:-1]
    assert len(points) == 6
    for corner in (0, 1):
        a, b, c = points[corner - 1], points[corner], points[(corner + 1) % len(points)]
        assert dist(a, c)**2 == pytest.approx(dist(a, b)**2 + dist(b, c)**2)
        assert b[1] == pytest.approx(fitted.bounds[1], rel=0, abs=1e-6)
    legacy = client.post(collection + "/geometry-preview", json={
        "geometry": preview_input, "operation": "clipped_trapezoid",
    }).json()
    assert legacy["vertices"] == 8


@pytest.mark.parametrize(
    ("operation", "angle", "xfact", "yfact"),
    [
        ("auto_shape", 23.7, 1, 1),
        ("auto_shape", 131.4, -1, 1),
        ("auto_edit", -34.2, 1, -1),
    ],
    ids=["rotated", "horizontal-reflection", "vertical-reflection"],
)
def test_magic_shape_fits_rotated_and_reflected_contours(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    operation: str, angle: float, xfact: int, yfact: int,
) -> None:
    """Keep the orientation and handedness of a slightly noisy asymmetric mask."""
    from shapely.affinity import rotate, scale, translate

    from salabret_review import shape_catalog
    from salabret_review.geometry_tools import project_geometry

    catalog = tmp_path / "asymmetric-shapes.yaml"
    catalog.write_text(
        "shapes:\n  - id: triangle_scalene\n    label: Triangle escalè\n"
        "    vertices: [[0, 0], [1, 0], [0.28, 0.65]]\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(shape_catalog, "CATALOG", catalog)
    crs = "EPSG:25831"
    collection = "/api/collections/oriented-shapes"
    assert client.post("/api/collections", json={
        "name": "Oriented shapes", "collection_id": "oriented-shapes", "working_crs": crs,
    }).status_code == 201
    contour = Polygon([(0, 0), (0.47, 0), (0.52, -0.014), (1, 0), (0.28, 0.65)])
    scaled = scale(contour, 30 * xfact, 30 * yfact, origin=(0, 0))
    geometry = translate(rotate(scaled, angle), 350_000, 4_550_000)
    response = client.post(collection + "/geometry-preview", json={
        "geometry": mapping(project_geometry(geometry, crs, "EPSG:4326")),
        "operation": operation,
        "pixels": 0,
    })
    assert response.status_code == 200
    preview = response.json()
    assert preview["shape_id"] == "triangle_scalene" and preview["vertices"] == 3
    fitted = project_geometry(shape(preview["geometry"]), "EPSG:4326", crs)
    assert fitted.area == pytest.approx(geometry.area)
    assert fitted.intersection(geometry).area / fitted.union(geometry).area > 0.98


def test_collection_import_and_review_endpoints(client: TestClient) -> None:
    """The API exposes defaults, decisions, conflicts, and collection WMS."""
    response = client.post(
        "/api/collections",
        json={
            "collection_id": "review",
            "name": "Review",
            "working_crs": "EPSG:25831",
            "purpose": "proposal_triage",
            "wms": {
                "url": "https://example.test/wms",
                "layers": "ortho",
            },
        },
    )
    assert response.status_code == 201
    assert response.json()["wms"]["layers"] == "ortho"
    assert response.json()["purpose"] == "proposal_triage"

    response = client.post(
        "/api/collections/review/items/import",
        json={
            "source_crs": "EPSG:25831",
            "geojson": {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "id": "candidate-1",
                        "geometry": {
                            "type": "Polygon",
                            "coordinates": [
                                [
                                    [300000, 4500000],
                                    [300010, 4500000],
                                    [300010, 4500010],
                                    [300000, 4500000],
                                ]
                            ],
                        },
                        "properties": {"model": "sam2"},
                    }
                ],
            },
        },
    )
    assert response.status_code == 201
    feature = response.json()["features"][0]
    assert feature["properties"]["_review_decision"] == "include"
    assert feature["properties"]["_review_state"] == "pending"
    assert feature["properties"]["_review_geometry_edited"] is False
    assert feature["properties"]["_review_last_action"] == "imported"

    accepted = client.post(
        "/api/collections/review/items/candidate-1/accept",
        json={"version": 1},
    )
    assert accepted.status_code == 200
    assert accepted.json()["properties"]["_review_version"] == 2
    assert accepted.json()["properties"]["_review_last_action"] == "accepted"
    conflict = client.post(
        "/api/collections/review/items/candidate-1/remove",
        json={"version": 1, "reason": "shadow"},
    )
    assert conflict.status_code == 409
    assert conflict.json()["current_version"] == 2
    flagged = client.post(
        "/api/collections/review/items/candidate-1/follow-up",
        json={
            "version": 2,
            "category": "documentation",
            "note": "Check construction records",
        },
    )
    assert flagged.status_code == 200
    assert flagged.json()["properties"]["review_follow_up"] == "documentation"
    assert flagged.json()["properties"]["_review_state"] == "pending"
    assert flagged.json()["properties"]["_review_last_action"] == (
        "flagged_for_follow_up"
    )


def test_reviewed_export_excludes_pending_removed_and_doubt(
    client: TestClient,
) -> None:
    """The web export includes only accepted items with a final review."""
    created = client.post(
        "/api/collections",
        json={
            "collection_id": "review",
            "name": "Review",
            "working_crs": "EPSG:4326",
        },
    )
    assert created.status_code == 201
    features = []
    for index, item_id in enumerate(("accepted", "pending", "removed", "doubt")):
        longitude = 1 + index * 0.02
        features.append({
            "type": "Feature",
            "id": item_id,
            "geometry": {
                "type": "Polygon",
                "coordinates": [[
                    [longitude, 41],
                    [longitude + 0.01, 41],
                    [longitude + 0.01, 41.01],
                    [longitude, 41],
                ]],
            },
            "properties": {},
        })
    imported = client.post(
        "/api/collections/review/items/import",
        json={
            "source_crs": "EPSG:4326",
            "geojson": {"type": "FeatureCollection", "features": features},
        },
    )
    assert imported.status_code == 201
    assert client.post(
        "/api/collections/review/items/accepted/accept",
        json={"version": 1},
    ).status_code == 200
    assert client.post(
        "/api/collections/review/items/removed/remove",
        json={"version": 1, "reason": "false_positive"},
    ).status_code == 200
    assert client.post(
        "/api/collections/review/items/doubt/follow-up",
        json={"version": 1, "category": "documentation"},
    ).status_code == 200

    exported = client.get(
        "/api/collections/review/export.geojson",
        params={"reviewed_only": True},
    )
    assert exported.status_code == 200
    assert [item["id"] for item in exported.json()["features"]] == ["accepted"]
    assert "crs" not in exported.json()


def test_large_item_list_is_gzip_compressed(client: TestClient) -> None:
    """Large review collections must remain practical through Docker ports."""
    client.post(
        "/api/collections",
        json={
            "collection_id": "review",
            "name": "Review",
            "working_crs": "EPSG:4326",
        },
    )
    client.post(
        "/api/collections/review/items/import",
        json={
            "source_crs": "EPSG:4326",
            "geojson": {
                "type": "FeatureCollection",
                "features": [{
                    "type": "Feature",
                    "id": "large-item",
                    "geometry": {
                        "type": "Polygon",
                        "coordinates": [[
                            [1.0, 41.0],
                            [1.01, 41.0],
                            [1.01, 41.01],
                            [1.0, 41.0],
                        ]],
                    },
                    "properties": {"evidence": "x" * 5000},
                }],
            },
        },
    )

    response = client.get(
        "/api/collections/review/items",
        headers={"Accept-Encoding": "gzip"},
    )

    assert response.status_code == 200
    assert response.headers["content-encoding"] == "gzip"
    assert len(response.json()["features"]) == 1


def test_batch_review_endpoint_updates_multiple_items(client: TestClient) -> None:
    """The browser can persist one audited decision for a map selection."""
    client.post(
        "/api/collections",
        json={
            "collection_id": "review",
            "name": "Review",
            "working_crs": "EPSG:4326",
        },
    )
    imported = client.post(
        "/api/collections/review/items/import",
        json={
            "source_crs": "EPSG:4326",
            "geojson": {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "id": item_id,
                        "geometry": {
                            "type": "Polygon",
                            "coordinates": [[
                                [offset, 41],
                                [offset + 0.01, 41],
                                [offset + 0.01, 41.01],
                                [offset, 41],
                            ]],
                        },
                        "properties": {},
                    }
                    for item_id, offset in (("first", 1.0), ("second", 1.02))
                ],
            },
        },
    )
    assert imported.status_code == 201

    reviewed = client.post(
        "/api/collections/review/items/batch/accept",
        json={
            "items": [
                {"item_id": "first", "version": 1},
                {"item_id": "second", "version": 1},
            ]
        },
    )

    assert reviewed.status_code == 200
    assert [
        feature["properties"]["_review_item_id"]
        for feature in reviewed.json()["features"]
    ] == ["first", "second"]
    assert all(
        feature["properties"]["_review_state"] == "reviewed"
        for feature in reviewed.json()["features"]
    )

    edited = client.put(
        "/api/collections/review/items/batch/geometry",
        json={
            "crs": "EPSG:4326",
            "items": [
                {
                    "item_id": item_id,
                    "version": 2,
                    "geometry": {
                        "type": "Polygon",
                        "coordinates": [[
                            [offset, 41],
                            [offset + 0.012, 41],
                            [offset + 0.012, 41.012],
                            [offset, 41],
                        ]],
                    },
                }
                for item_id, offset in (("first", 1.0), ("second", 1.02))
            ],
        },
    )

    assert edited.status_code == 200
    assert all(
        feature["properties"]["_review_geometry_edited"] is True
        for feature in edited.json()["features"]
    )
    assert all(
        feature["properties"]["_review_version"] == 3
        for feature in edited.json()["features"]
    )

    undone = client.post(
        "/api/collections/review/items/batch/undo",
        json={
            "items": [
                {"item_id": "first", "version": 3},
                {"item_id": "second", "version": 3},
            ]
        },
    )

    assert undone.status_code == 200
    assert all(
        feature["properties"]["_review_version"] == 4
        for feature in undone.json()["features"]
    )
    assert all(
        feature["properties"]["_review_last_action"] == "undone"
        for feature in undone.json()["features"]
    )
    assert all(
        feature["properties"]["_review_can_undo"] is True
        for feature in undone.json()["features"]
    )


def test_remove_manual_create_export_and_static_ui(client: TestClient) -> None:
    """Required mutation routes and keyboard-enabled static client are served."""
    client.post(
        "/api/collections",
        json={
            "collection_id": "review",
            "name": "Review",
            "working_crs": "EPSG:4326",
        },
    )
    manual = client.post(
        "/api/collections/review/items/manual",
        json={
            "crs": "EPSG:4326",
            "geometry": {
                "type": "Polygon",
                "coordinates": [[[1, 41], [1.01, 41], [1.01, 41.01], [1, 41]]],
            },
        },
    )
    assert manual.status_code == 201
    assert manual.json()["properties"]["_review_state"] == "pending"
    assert manual.json()["properties"]["_review_manually_created"] is True
    item_id = manual.json()["properties"]["_review_item_id"]
    accepted = client.post(
        f"/api/collections/review/items/{item_id}/accept",
        json={"version": 1},
    )
    assert accepted.status_code == 200
    assert accepted.json()["properties"]["_review_state"] == "reviewed"
    blank = client.post(
        f"/api/collections/review/items/{item_id}/remove",
        json={"version": 2, "reason": " "},
    )
    assert blank.status_code == 422
    removed = client.post(
        f"/api/collections/review/items/{item_id}/remove",
        json={"version": 2, "reason": "duplicate"},
    )
    assert removed.status_code == 200
    exported = client.get("/api/collections/review/export.geojson")
    assert exported.status_code == 200
    assert exported.json()["features"] == []
    assert "crs" not in exported.json()

    index = client.get("/")
    script = client.get("/static/app.js")
    layers = client.get('/static/map-layers.js').text
    evidence = client.get('/static/model-evidence.mjs').text
    status = client.get('/static/review-status.mjs').text
    details = client.get('/static/mask-details.js').text
    styles = client.get("/static/styles.css")
    assert index.status_code == 200
    assert styles.status_code == 200
    assert index.headers["cache-control"] == "no-store"
    assert script.headers["cache-control"] == "no-store"
    assert styles.headers["cache-control"] == "no-store"
    assert "Leaflet-Geoman" not in index.text
    assert "Enter" in index.text and "Delete" in index.text
    assert "Ctrl" in index.text and "Shift" in index.text
    assert 'id="work-tab"' in index.text
    assert 'id="project"' in index.text
    assert 'id="collection-field"' in index.text
    assert 'id="reviewer-menu"' in index.text
    assert 'id="reviewer-form"' in index.text
    assert 'id="reviewer-name"' in index.text
    assert 'id="reviewer-open"' in index.text
    assert 'id="reviewer-remove"' in index.text
    assert 'id="reviewer-dialog"' in index.text
    assert 'id="proposal-count"' not in index.text
    assert 'id="workflow-section"' not in index.text
    assert 'id="workflow-configure"' not in index.text
    assert 'id="metadata-tab"' in index.text
    assert 'class="selection-bar"' in index.text
    assert 'class="sidebar-counter"' in index.text
    assert 'class="navigation-counter"' not in index.text
    assert 'class="edit-bar"' in index.text
    assert 'class="map-view-controls leaflet-bar"' in index.text
    assert 'id="status-filter"' in index.text
    assert 'value="manual"' in index.text
    assert 'id="model-filter"' in index.text
    assert 'id="grade-filter"' in index.text
    assert 'id="current-id"' in index.text
    assert 'id="automatic-state"' in index.text
    assert 'id="previous-view"' in index.text
    assert 'id="fit-current"' in index.text
    assert 'id="fit-roi"' in index.text
    assert 'id="box-zoom"' in index.text
    assert 'id="split-view"' in index.text
    assert 'id="overview-map"' in index.text
    assert 'id="overview-scale"' in index.text
    assert 'id="comparison-mode"' not in index.text
    assert '<option value="1">1×</option>' in index.text
    assert 'id="comparison-basemap"' in index.text
    assert '<option value="2">2×</option>' in index.text
    assert '<option value="4" selected>4×</option>' in index.text
    assert '<option value="6">6×</option>' in index.text
    assert '<option value="8">8×</option>' in index.text
    assert 'id="undo"' in index.text
    assert "Control+Z" in index.text
    assert 'id="restore-geometry"' in index.text and "Torna a la forma original" in index.text
    assert 'id="undo-geometry"' in index.text and "Desfés el canvi (Ctrl+Z)" in index.text
    assert 'id="magic-shape"' in index.text
    assert 'id="busy"' in index.text
    assert 'id="doubt"' in index.text
    assert 'id="doubt-dialog"' in index.text
    assert 'id="actions-tab"' in index.text and 'id="remove-action"' in index.text
    assert 'id="remove-dialog"' not in index.text
    assert 'value="duplicate"' not in index.text and 'value="outside_area_of_interest"' not in index.text
    assert 'value="false_positive"' in index.text
    assert 'type="radio" name="removal-reason" value="contaminated_capture" checked' in index.text
    assert 'value="incomplete_capture"' in index.text and 'value="digitization_infeasible"' in index.text
    assert 'value="occluded_or_unclear"' not in index.text
    assert 'value="other"' in index.text
    assert 'id="multi-select"' in index.text
    assert 'id="box-select"' in index.text
    assert 'id="selection-count"' in index.text
    assert 'id="save-geometry"' in index.text and 'id="accept-geometry"' in index.text
    assert 'id="draw-manual-icon"' in index.text
    assert 'id="edit-pencil-icon" class="review-badge review-origin-edited"' in index.text
    assert 'id="goto-form"' in index.text
    assert 'id="goto-input"' in index.text
    assert index.text.index('id="goto-form"') < index.text.index('id="status-filter"')
    assert index.text.index('id="status-filter"') < index.text.index('id="grade-filter"')
    goto_markup = index.text.split('id="goto-form"', 1)[1].split("</form>", 1)[0]
    assert 'id="current-id"' in goto_markup
    assert 'current-selection-legend' not in index.text
    assert index.text.count('class="validation-icon"') == 3
    assert index.text.count('class="filter-icon"') == 3
    assert 'data-badge="pending" aria-hidden="true"></i><b>Pendent</b>' in index.text
    assert index.text.count("Creada o editada manualment") == 1
    assert 'class="decision-legend"' in index.text
    assert "Navegació i filtres" not in index.text
    assert '>Treball</button>' not in index.text
    assert 'id="project-field"' in index.text
    assert 'id="workbench-navigation"' in index.text
    assert 'id="execution-link"' in index.text
    assert 'id="review-link"' in index.text
    assert 'id="analysis-link"' in index.text
    assert 'suite-brand' not in index.text and '/static/appearance.js' in index.text
    assert 'class="suite-header"' in index.text
    assert 'aria-current="page"' in index.text
    assert 'id="workspace-field"' not in index.text
    assert 'id="workspace"' not in index.text
    assert 'aria-label="Revisió"' in index.text
    assert 'aria-label="Confiança automàtica"' in index.text
    assert 'aria-label="Filtra per revisió"' in index.text
    assert 'aria-label="Filtra per confiança automàtica"' in index.text
    assert "Confiança alta" in index.text
    assert "Confiança mitjana" in index.text
    assert "Confiança baixa" in index.text
    assert "Grau verd automàtic" not in index.text
    assert "Grau taronja automàtic" not in index.text
    assert "Grau roig automàtic" not in index.text
    assert "Validació contrastiva positiva" not in index.text
    assert "Baixa confiança als dos models" not in index.text
    assert "review-origin-edited" in index.text
    assert "review-origin-manual" in index.text
    assert "Detecció i revisió són independents" not in index.text
    assert "Les dreceres queden desactivades" not in index.text
    assert 'value="fieldwork"' in index.text
    assert 'event.key === "Enter"' in script.text
    assert "activeWorkspace" in script.text
    assert '/static/workflow.js' in index.text
    assert 'window.SalabretFlow.open()' in index.text and 'await window.reviewFlowReady' in script.text
    assert 'event.key === "Delete"' in script.text
    assert 'event.key === "ArrowUp"' in script.text
    assert 'event.key === "ArrowDown"' in script.text
    assert 'event.key.toLowerCase() === "z"' in script.text
    assert "target.matches" in script.text
    assert 'request("/api/workspaces")' in script.text
    assert 'workspaceApi("/evidence/coverage")' in script.text
    assert 'entry.purpose === "mask_output"' in script.text
    assert "Totes les màscares de proposta" in layers
    assert "tile.openstreetmap.org" not in script.text
    assert 'id="review-basemap"' in layers and 'id="overview-basemap"' not in layers
    imagery = client.get("/static/review-imagery.js").text
    assert "source.transparent === true" in imagery
    assert "L.imageOverlay" in imagery and "L.tileLayer.wms" in imagery
    assert "layerControl.removeLayer" in script.text
    assert "inferredYear" not in script.text
    assert ".setView([41.6, 1.6]" not in script.text
    assert "collectionLayer" in script.text
    assert "sample_id" in script.text
    assert "maxZoom: 24" in script.text
    assert "Crea nova" in index.text
    assert "_review_geometry_edited" in script.text
    assert "deriveMissingGrades" in script.text
    assert "normalizeLegacyAutomaticGrade" in script.text
    assert 'properties.automatic_acceptance_rule !== "owlv2_rejected"' in status
    assert "viewHistory" in script.text
    assert "Desant l’acceptació al GeoPackage" in script.text
    assert 'decide("follow-up"' in script.text
    assert "/items/batch/" in script.text
    assert "selectedItemIds" in script.text
    assert '${position + 1} / ${items.length} · ${pending} pendents' in script.text
    assert "filtre actiu" not in script.text
    assert '${pending} pendents · ${selectionLabel()}' not in script.text
    assert 'const selectionColor = "#00C5FF"' in status
    assert 'accepted: "#23724a"' in status
    assert 'removed: "#A7352A"' in status
    assert "const color = selected ? selectionColor : decision" in script.text
    assert "fillColor: decision ?? maskFill" in script.text
    assert 'id="duplicate-capture"' in index.text
    assert 'createPane("reviewStatus")' in layers
    assert "reviewStatusLayer" in script.text
    assert "reviewDisplayGroup" in script.text
    assert "Màscares en revisió" in layers
    assert "Edificis candidats (referència)" in layers
    assert "Llavors de l’eixida" in layers and "Totes les llavors de la font" in layers
    assert '"cadastral_parcels"' in layers
    assert "Geometries d’agrupació/extensió" in layers
    assert "Parcel·les cadastrals" not in layers
    assert "Entorn espacial" in layers
    assert "function renderMaskSummary" in details
    assert "function renderMaskEvidence" in details
    assert "representative_prompt_model" in details
    assert "representative_segmenter" in details
    assert 'id="mask-info"' not in index.text
    assert 'id="parcel-facts"' in index.text
    assert "bindPopup" not in script.text and "bindTooltip" not in script.text
    assert 'viewPreset === "current"' in script.text
    assert 'viewPreset === "roi"' in script.text
    assert "boxZoomMode" in script.text
    assert "zoomSnap: 0" in layers
    assert "scrollWheelZoom: false" in layers
    assert 'boxOperation === "zoom"' in script.text
    assert "function goToItem" in script.text
    assert "completeBoxSelection" in script.text
    assert "/items/batch/geometry" in script.text
    assert '"X-Reviewer-ID"' in script.text
    assert 'personalQueue() ? "review-queue" : "items"' in script.text
    assert 'observingRound()' in script.text
    assert '_review_rights?.publish_contour' in script.text
    assert "/reviews/batch" in script.text
    assert "loadWorkflowSummary" in script.text
    assert "Acceptades per mi" in script.text
    assert "Descartades per mi" in script.text
    assert "Tota la meua revisió" in script.text
    assert "Esperant la resta de l’equip" not in script.text
    assert "OWLv2 rebutja" not in script.text
    assert "automaticReviewGrade" in script.text
    assert "geometria fora del prompt" in evidence
    assert "discrepa" in evidence
    assert "updateAutomaticState(metadata(item))" in script.text
    assert "itemId(item)) updateAutomaticState(properties)" not in script.text
    assert "originalGeometryById" in script.text
    assert 'new FormData(ui["remove-form"]).get("removal-reason")' in script.text
    assert "snappable: false" in script.text
    assert "window.prompt" not in script.text
    assert "Calades (ROI)" in layers
    assert "Tots els xips del model" in layers
    assert 'id="fit-coverage"' in index.text
    assert 'createPane("originalSeeds")' in layers
    assert 'overviewMap.createPane("originalSeeds")' in layers
    assert "overviewCoverage" in script.text
    assert "sampleScopedEvidence" in script.text
    assert '"source_seeds", "origins", "roi_bounds", "chip_bounds"' in layers
    assert "layerControl.removeLayer(group)" in script.text
    assert "origin-feed-marker" in layers
    assert 'target.on(\'moveend resize\', schedule)' in client.get('/static/map-coverage.js').text
    assert ".evidence-parcel" in styles.text
    assert ".evidence-context" in styles.text
    assert ".review-origin-edited path" in styles.text
    assert ".mask-evidence-model + .mask-evidence-model" in styles.text
    assert ".mask-evidence-warning" in styles.text
    assert ".filter-icon" in styles.text
    assert "background: transparent" in styles.text
    assert ".layer-key.key-chips" in styles.text
    assert ".review-mask-selected" in styles.text
    assert "box-selection-active" in styles.text
    assert ".seed-feed-disc" in styles.text
    assert ".state.is-pending" in styles.text
    assert "background: var(--doubt)" in styles.text
    markers = client.get("/static/capture-markers.js")
    assert markers.status_code == 200 and "captureBadge(status, heading)" in markers.text
    symbols = client.get("/static/review-symbols.js")
    assert symbols.status_code == 200 and 'class="capture-status-glyph"' in symbols.text
    assert "--selection: #00C5FF" in styles.text
    assert 'data-status="accepted"] { --capture-fill: var(--accepted);' in styles.text
    assert '.map-view-button[aria-pressed="true"]' in styles.text
    assert ".map-view-button" in styles.text
    assert ".goto-control" in styles.text
    assert ".key-parcel" in styles.text
    assert ".key-imagery" in styles.text
    assert ".map-shell.split-view" in styles.text
    assert ".comparison-controls" in styles.text
    assert ".inspector-section" in styles.text
    assert ".selection-bar, .edit-bar" in styles.text
    assert ".reviewer-dialog" in styles.text
    assert "grid-column: 1 / -1" in styles.text
    assert ".inspector { grid-column: 2; grid-row: 2;" in styles.text
    assert ".tool-navigation a.active" in styles.text


def test_static_model_filter_uses_private_loaded_queue(
    client: TestClient,
) -> None:
    """Model filtering is derived client-side from the active reviewer's items."""
    index = client.get("/").text
    script = client.get("/static/app.js").text

    assert 'aria-label="Filtra per model de màscara"' in index
    assert '<option value="none">Sense model</option>' in index
    assert '<span id="project-label">Campanya</span>' in index
    assert '<a id="execution-link" href="/segment">' in index
    assert '>Eixides</a>' in index and '>Campanyes</a>' in index
    assert '<a id="review-link" class="active" href="/review" aria-current="page">' in index
    assert '<span>Revisió</span></a>' in index
    assert '<a id="analysis-link" href="/analysis">' in index
    assert '<span>Anàlisi</span></a>' in index
    evidence = client.get('/static/model-evidence.mjs').text
    assert "const reviewModelLineage = (properties)" in evidence
    assert "reviewModelContributions(properties)" in evidence
    assert '.replace(/_crop$/, "")' in evidence
    logic = client.get("/static/review_logic.js").text
    assert 'properties._review_manually_created === true' in logic
    assert "representative_prompt_model" in logic
    assert "function populateModelFilter" in script
    assert 'modelLineage.includes(model)' in script
    assert "return gradeMatches && modelMatches && matchesReviewFilter(properties, status)" in script
    assert '[ui["status-filter"], ui["model-filter"], ui["grade-filter"]]' in script
    population = script.split("function populateModelFilter", 1)[1].split(
        "const selectedItems =", 1
    )[0]
    assert "allItems.forEach((item) =>" in population
    assert "request(" not in population
    assert "reviewers" not in population


def test_export_endpoint_reports_active_topology_overlap(
    client: TestClient,
) -> None:
    """API exports reject overlap unless its area is explicitly tolerated."""
    client.post(
        "/api/collections",
        json={
            "collection_id": "review",
            "name": "Review",
            "working_crs": "EPSG:25831",
        },
    )
    imported = client.post(
        "/api/collections/review/items/import",
        json={
            "source_crs": "EPSG:25831",
            "geojson": {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "id": "first",
                        "geometry": {
                            "type": "Polygon",
                            "coordinates": [
                                [[0, 0], [10, 0], [10, 10], [0, 0]]
                            ],
                        },
                        "properties": {},
                    },
                    {
                        "type": "Feature",
                        "id": "second",
                        "geometry": {
                            "type": "Polygon",
                            "coordinates": [
                                [[5, 0], [15, 0], [15, 10], [5, 0]]
                            ],
                        },
                        "properties": {},
                    },
                ],
            },
        },
    )
    assert imported.status_code == 201

    rejected = client.get("/api/collections/review/export.geojson")
    assert rejected.status_code == 422
    assert "first/second" in rejected.json()["detail"]

    allowed = client.get(
        "/api/collections/review/export.geojson",
        params={"overlap_area_tolerance": 25},
    )
    assert allowed.status_code == 200
    assert "crs" not in allowed.json()


@pytest.mark.parametrize(("policy", "expected"), [
    ("distributed_independent", [2, 1, 1]),
    ("double_independent_adjudication", [4, 4, 4]),
    ("all_reviewers_independent", [4, 4, 4]),
])
def test_review_strategies_assign_and_finalize_through_same_api(
    client: TestClient, policy: str, expected: list[int],
) -> None:
    """Only registered, assigned reviewers can decide within the chosen strategy."""
    collection = "/api/collections/strategies"
    assert client.post("/api/collections", json={
        "collection_id": "strategies", "name": "Estratègies", "working_crs": "EPSG:4326",
    }).status_code == 201
    assert client.post(f"{collection}/items/import", json={
        "source_crs": "EPSG:4326",
        "geojson": {"type": "FeatureCollection", "features": [
            {"type": "Feature", "id": f"mask-{index}", "properties": {},
             "geometry": mapping(box(1 + index * .02, 41, 1.01 + index * .02, 41.01))}
            for index in range(4)
        ]},
    }).status_code == 201
    reviewers = [
        client.post("/api/reviewers", json={"display_name": name, "enroll": False}).json()
        for name in ("Ada", "Bernat", "Carla")
    ]
    assert client.get(f"{collection}/workflow").json()["policy"] == "single"
    configuration = {"reviewer_ids": [person["reviewer_id"] for person in reviewers], "policy": policy}
    started = client.post(f"{collection}/workflow", json=configuration)
    assert started.status_code == 200, started.text
    assert started.json()["policy"] == policy
    assert client.post(f"{collection}/workflow", json=configuration).json() == started.json()
    headers = [{"X-Reviewer-ID": person["reviewer_id"]} for person in reviewers]
    queues = [
        client.get(f"{collection}/review-queue", headers=header).json()["features"]
        for header in headers
    ]
    assert [len(queue) for queue in queues] == expected

    def submit(
        header: dict[str, str], item_id: str, version: int, decision: str,
        *, item_version: int | None = None,
    ) -> Response:
        return client.post(f"{collection}/reviews/batch", headers=header, json={
            "items": [{"item_id": item_id, "assignment_version": version,
                       **({"version": item_version} if item_version is not None else {})}],
            "decision": decision,
            **({"reason": "incorrect_segmentation"} if decision == "remove" else {}),
        })

    if policy == "double_independent_adjudication":
        assert [queue[0]["properties"]["_review_assignment_role"] for queue in queues] == [
            "primary", "primary", "adjudicator",
        ]
        assert submit(headers[0], "mask-0", 1, "include").status_code == 200
        assert client.get(f"{collection}/export.geojson").json()["features"] == []
        assert submit(headers[1], "mask-0", 1, "uncertain").status_code == 200
        adjudicator = client.get(f"{collection}/review-queue", headers=headers[2]).json()["features"][0]
        assert adjudicator["properties"]["_review_assignment_state"] == "assigned"
        assert submit(headers[2], "mask-0", 2, "include").status_code == 200
        assert submit(headers[0], "mask-0", 2, "remove", item_version=2).status_code == 200
        assert client.get(f"{collection}/items/mask-0").json()["properties"]["_review_state"] == "pending"
        adjudicator = client.get(f"{collection}/review-queue", headers=headers[2]).json()["features"][0]
        assert adjudicator["properties"]["_review_assignment_state"] == "assigned"
        assert submit(headers[1], "mask-0", 2, "remove", item_version=3).status_code == 200
        assert client.get(f"{collection}/items/mask-0").json()["properties"]["_review_decision"] == "remove"
        return
    if policy == "all_reviewers_independent":
        assert client.post("/api/collections", json={
            "collection_id": "other", "name": "Una altra", "working_crs": "EPSG:4326",
        }).status_code == 201
        newcomer = client.post("/api/reviewers", json={
            "display_name": "Dídac", "collection_id": "strategies",
        }).json()["reviewer_id"]
        assert client.get("/api/collections/other/workflow").json()["policy"] == "single"
        for header in headers:
            assert submit(header, "mask-0", 1, "include").status_code == 200
        assert submit({"X-Reviewer-ID": newcomer}, "mask-0", 1, "include").status_code == 200
        assert client.get(f"{collection}/workflow").json()["finalized"] == 1
        assert submit(headers[0], "mask-0", 2, "uncertain", item_version=2).status_code == 200
        assert client.get(f"{collection}/workflow").json()["finalized"] == 1
        assert submit(headers[1], "mask-0", 2, "uncertain", item_version=3).status_code == 200
        assert client.get(f"{collection}/workflow").json()["finalized"] == 0
        peer = client.get(f"{collection}/review-queue", headers=headers[2]).json()["features"][0]["properties"]
        assert peer["_review_own_decision"] == "include"
        assert submit(headers[0], "mask-0", 3, "include", item_version=4).status_code == 200
        assert client.get(f"{collection}/workflow").json()["finalized"] == 1
        return

    assert [[item["id"] for item in queue] for queue in queues] == [
        ["mask-0", "mask-1"], ["mask-2"], ["mask-3"],
    ]
    assert submit(headers[1], "mask-0", 1, "include").status_code == 404
    unassigned_batch = client.post(f"{collection}/reviews/batch", headers=headers[0], json={
        "items": [{"item_id": item_id, "assignment_version": 1} for item_id in ("mask-1", "mask-3")],
        "decision": "include",
    })
    assert unassigned_batch.status_code == 404
    assert client.get(f"{collection}/workflow").json()["open"] == 4
    edited = {"crs": "EPSG:4326", "items": [{
        "item_id": "mask-0", "version": 1, "geometry": mapping(box(1, 41, 1.015, 41.01)),
    }]}
    assert client.put(f"{collection}/items/batch/geometry", headers=headers[1], json=edited).status_code == 409
    proposal = client.put(f"{collection}/items/batch/geometry", headers=headers[0], json=edited)
    assert proposal.status_code == 200, proposal.text
    deferred = submit(headers[0], "mask-0", 1, "uncertain")
    assert deferred.json()["features"][0]["properties"]["_review_workflow_state"] == "doubt"
    assert client.get(f"{collection}/export.geojson").json()["features"] == []
    assert submit(headers[0], "mask-0", 1, "include").status_code == 409
    accepted = submit(headers[0], "mask-0", 2, "include")
    assert accepted.status_code == 200, accepted.text
    accepted_props = accepted.json()["features"][0]["properties"]
    assert accepted_props["_review_geometry_edited"] and accepted_props["_review_version"] == 2
    assert accepted_props["_review_assignment_state"] == "submitted"
    summary = client.get(f"{collection}/workflow").json()
    assert (summary["open"], summary["finalized_by_reviewer"]) == (3, 1)
    exported, = client.get(f"{collection}/export.geojson").json()["features"]
    assert exported["properties"]["_review_reviewed_by"] == ["Ada"]
    assert shape(exported["geometry"]).equals(box(1, 41, 1.015, 41.01))
    revised = {"crs": "EPSG:4326", "accept": True, "items": [{
        "item_id": "mask-0", "version": 2, "assignment_version": 3,
        "geometry": mapping(box(1, 41, 1.016, 41.01)),
    }]}
    response = client.put(f"{collection}/items/batch/geometry", headers=headers[0], json=revised)
    assert response.status_code == 200
    assert submit(headers[0], "mask-0", 4, "remove", item_version=3).status_code == 200
    assert client.get(f"{collection}/items/mask-0").json()["properties"]["_review_decision"] == "remove"


def test_api_assigns_every_item_and_records_geometry_proposals(
    client: TestClient,
) -> None:
    """The API enrolls a dynamic roster without an activation step."""
    client.post(
        "/api/collections",
        json={
            "collection_id": "review",
            "name": "Review",
            "working_crs": "EPSG:4326",
        },
    )
    client.post(
        "/api/collections/review/items/import",
        json={
            "source_crs": "EPSG:4326",
            "geojson": {
                "type": "FeatureCollection",
                "features": [{
                    "type": "Feature",
                    "id": "candidate",
                    "geometry": {
                        "type": "Polygon",
                        "coordinates": [[
                            [1, 41], [1.01, 41], [1.01, 41.01], [1, 41]
                        ]],
                    },
                    "properties": {},
                }],
            },
        },
    )
    typo = client.post(
        "/api/reviewers",
        json={"display_name": "Nom incorrecte"},
    ).json()
    deleted = client.delete(f"/api/reviewers/{typo['reviewer_id']}")
    assert deleted.status_code == 200
    reviewers = [
        client.post("/api/reviewers", json={"display_name": name}).json()
        for name in ("Ada", "Bernat", "Carla")
    ]
    summary = client.get("/api/collections/review/workflow").json()
    assert summary["policy"] == "all_reviewers_independent"
    assert summary["assignment_count"] == 3
    assert client.get("/api/collections/review/review-queue").status_code == 422

    queues = {
        reviewer["reviewer_id"]: client.get(
            "/api/collections/review/review-queue",
            headers={"X-Reviewer-ID": reviewer["reviewer_id"]},
        ).json()["features"][0]
        for reviewer in reviewers
    }
    assert all(
        feature["properties"]["_review_assignment_role"] == "reviewer"
        for feature in queues.values()
    )

    proposal = client.put(
        "/api/collections/review/items/batch/geometry",
        headers={"X-Reviewer-ID": reviewers[0]["reviewer_id"]},
        json={
            "crs": "EPSG:4326",
            "items": [{
                "item_id": "candidate",
                "version": 1,
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [[
                        [1, 41], [1.02, 41], [1.02, 41.02], [1, 41]
                    ]],
                },
            }],
        },
    )
    assert proposal.status_code == 200, proposal.text
    proposal_properties = proposal.json()["features"][0]["properties"]
    assert proposal_properties["_proposal_kind"] == "edit"
    assert proposal_properties["_proposal_reviewer_name"] == "Ada"
    proposal_id = proposal_properties["_proposal_id"]
    second_proposal = client.post(
        "/api/collections/review/items/manual",
        headers={"X-Reviewer-ID": reviewers[1]["reviewer_id"]},
        json={
            "crs": "EPSG:4326",
            "geometry": {
                "type": "Polygon",
                "coordinates": [[
                    [1.03, 41], [1.04, 41], [1.04, 41.01], [1.03, 41]
                ]],
            },
        },
    )
    assert second_proposal.status_code == 201
    listed = client.get(
        "/api/collections/review/geometry-proposals",
        headers={"X-Reviewer-ID": reviewers[0]["reviewer_id"]},
    )
    assert listed.status_code == 200
    assert len(listed.json()["features"]) == 1
    all_proposals = client.get(
        "/api/collections/review/geometry-proposals",
        params={"mine": False},
        headers={"X-Reviewer-ID": reviewers[0]["reviewer_id"]},
    )
    assert len(all_proposals.json()["features"]) == 2

    for reviewer_id, feature in queues.items():
        submitted = client.post(
            "/api/collections/review/reviews/batch",
            headers={"X-Reviewer-ID": reviewer_id},
            json={
                "items": [{
                    "item_id": "candidate",
                    "assignment_version": feature["properties"][
                        "_review_assignment_version"
                    ],
                }],
                "decision": "include",
            },
        )
        assert submitted.status_code == 200
        if reviewer_id == reviewers[0]['reviewer_id']:
            peer = client.get('/api/collections/review/review-queue', headers={'X-Reviewer-ID':reviewers[1]['reviewer_id']}).json()['features'][0]['properties']
            assert peer['_review_reviewer_name'] == 'Bernat' and peer['_review_own_decision'] is None
            assert '_review_reviewed_by' not in peer and '_review_primary_reviews' not in peer

    item = client.get("/api/collections/review/items/candidate").json()
    assert item["properties"]["_review_state"] == "reviewed"
    summary = client.get("/api/collections/review/workflow").json()
    assert summary["finalized_by_agreement"] == 1
    product = '/api/collections/review/export.geojson'
    assert client.post(product, json={'exported_by':' '}).status_code == 422
    exported = client.post(product, json={'exported_by':' Núria '}).json()
    receipt = exported['salabret_export']
    assert receipt['exported_by'] == 'Núria' and receipt['feature_count'] == 1
    assert set(exported['features'][0]['properties']['_review_reviewed_by']) == {'Ada','Bernat','Carla'}
    event = client.get('/api/collections/review/events').json()[-1]
    assert event['action'] == 'geojson_exported' and event['payload'] == receipt and event['actor_reviewer_id'] is None
    accepted_proposal = client.post(
        f"/api/collections/review/geometry-proposals/{proposal_id}/accept",
        headers={"X-Reviewer-ID": reviewers[1]["reviewer_id"]},
    )
    assert accepted_proposal.status_code == 200, accepted_proposal.text
    assert accepted_proposal.json()["properties"]["_proposal_state"] == "accepted"
    materialized = client.get("/api/collections/review/items/candidate").json()
    assert materialized["properties"]["_review_state"] == "pending"
    assert materialized["properties"]["review_contribution_reviewer_name"] == "Ada"
    revalidation = client.get(
        "/api/collections/review/review-queue",
        headers={"X-Reviewer-ID": reviewers[0]["reviewer_id"]},
    ).json()["features"][0]
    assert revalidation["properties"]["_review_round_no"] == 2
    protected = client.delete(f"/api/reviewers/{reviewers[0]['reviewer_id']}")
    assert protected.status_code == 409
    bypass = client.post(
        "/api/collections/review/items/candidate/remove",
        json={"version": 2, "reason": "last writer"},
    )
    assert bypass.status_code == 422
