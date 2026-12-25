"""Verify that the private pilot only exposes scoped review operations."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
import fiona
import yaml
from shapely.geometry import Point, box, mapping

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient

from salabret_review import GeoPackageReviewRepository, ImportItem, ReviewService
from salabret_review.pilot import create_pilot_app
from salabret_review.review_workflow import GENEROUS_REVIEW_POLICY


def generous_workspace(path: Path) -> tuple[ReviewService, list[str]]:
    """Prepare a pending pool with two named reviewers and a pre-existing decision."""
    service = ReviewService(GeoPackageReviewRepository(path))
    service.create_collection("Pilot", working_crs="EPSG:25831", collection_id="masks")
    service.import_items("masks", [
        ImportItem(f"mask-{i}", box(350000 + 10*i, 4550000, 350005 + 10*i, 4550005))
        for i in range(7)
    ], source_crs="EPSG:25831")
    service.accept("masks", "mask-0", expected_version=1)
    roster = [service.create_reviewer(name, enroll=False).reviewer_id for name in ("Ada", "Bernat")]
    service.configure_review_workflow("masks", roster, policy=GENEROUS_REVIEW_POLICY, batch_size=2)
    return service, roster


def test_generous_reserves_disjoint_batches_and_leaves_existing_decisions(tmp_path: Path) -> None:
    """Concurrent requests cannot duplicate reservations or take several open batches."""
    service, (ada, bernat) = generous_workspace(tmp_path / "pool.gpkg")
    with ThreadPoolExecutor(max_workers=2) as threads:
        results = list(threads.map(lambda reviewer: service.claim_review_batch("masks", reviewer), (ada, bernat)))
    assert [entry["claimed"] for entry in results] == [2, 2]
    identifiers = [{feature["id"] for feature in entry["features"]} for entry in results]
    assert identifiers[0].isdisjoint(identifiers[1])
    assert "mask-0" not in identifiers[0] | identifiers[1]
    assert service.claim_review_batch("masks", ada)["claimed"] == 0
    for item in identifiers[0]:
        service.submit_reviews("masks", ada, [{"item_id": item, "assignment_version": 1}], decision="uncertain")
    helper = service.create_reviewer("Carla", enroll=False).reviewer_id
    service.add_review_pool_member("masks", helper)
    service.add_review_pool_member("masks", helper)
    assert service.claim_review_batch("masks", helper)["claimed"] == 2
    summary = service.repository.workflow_summary("masks")
    assert summary["unclaimed"] == 0 and summary["assignment_count"] == 6
    assert (summary["pending_count"], summary["capture_count"]) == (6, 7)
    assert service.repository.get_item("masks", "mask-0").review_state == "reviewed"


def test_pilot_shares_map_context_with_scoped_assignments(tmp_path: Path) -> None:
    """Map context is shared without giving reviewers write access to peer assignments."""
    workspace = tmp_path / "pilot.gpkg"
    _, (ada, bernat) = generous_workspace(workspace)
    with fiona.open(workspace, "w", layer="source_seeds", driver="GPKG", crs="EPSG:4326",
                    schema={"geometry": "Point", "properties": {}}) as seeds:
        seeds.write({"geometry": mapping(Point(1, 41)), "properties": {}})
    origin = "https://pilot.example.ts.net:8443"
    config = tmp_path / "access.yaml"
    config.write_text(yaml.safe_dump({
        "origin": origin, "collection": "masks", "reviewers": {"ada@example.test": ada, "bernat@example.test": bernat},
        "reference_maps": [
            {"url": "https://maps.example.test/wms", "layer": "ortofoto-2024", "year": 2024},
            {"url": "https://maps.example.test/wms", "layer": "ortofoto-2025", "year": 2025},
        ],
    }))
    with TestClient(create_pilot_app(workspace, config)) as client:
        assert client.get("/api/workspaces", headers={"X-Reviewer-ID": ada}).status_code == 401
        headers = {"Tailscale-User-Login": "ada@example.test", "X-Reviewer-ID": bernat, "Origin": origin}
        workspace_id = client.get("/api/workspaces", headers=headers).json()[0]["workspace_id"]
        collection, = client.get(f"/api/workspaces/{workspace_id}/collections", headers=headers).json()
        assert collection["wms"]["layer"] == "ortofoto-2024"
        assert [entry["year"] for entry in collection["reference_maps"]] == [2024, 2025]
        base = f"/api/workspaces/{workspace_id}/collections/masks"
        evidence = f"/api/workspaces/{workspace_id}/evidence"
        assert "source_seeds" in client.get(evidence + "/coverage", headers=headers).json()["layers"]
        assert len(client.get(evidence + "/source_seeds", headers=headers).json()["features"]) == 1
        assert client.get("/api/control/projects", headers=headers).status_code == 404
        assert client.get(base + "/items", headers=headers).status_code == 404
        assert client.get(base + "/export.geojson", headers=headers).status_code == 404
        assert client.post(base + "/workflow", headers=headers, json={}).status_code == 404
        assert client.get(base + "/geometry-proposals?mine=false", headers=headers).status_code == 404
        cross_site = client.post(base + "/review-queue/claim", headers={**headers, "Origin": "https://other.example"})
        assert cross_site.status_code == 403
        claim = client.post(base + "/review-queue/claim", headers=headers)
        assert claim.status_code == 200 and claim.json()["claimed"] == 2
        assert {item["properties"]["_review_reviewer_id"] for item in claim.json()["features"]} == {ada}
        originals = client.get(base + "/original-geometries", headers=headers).json()["features"]
        assert {item["id"] for item in originals} == {f"mask-{i}" for i in range(7)}
        peer_headers = {"Tailscale-User-Login": "bernat@example.test", "X-Reviewer-ID": ada, "Origin": origin}
        peer = client.get(base + "/review-queue?include_context=true", headers=peer_headers)
        assert len(peer.json()["features"]) == 7
        assert all("_review_assignment_id" not in item["properties"] for item in peer.json()["features"])
        visible = client.post(base + "/review-queue/claim?include_context=true", headers=peer_headers).json()
        owned = {item["id"] for item in visible["features"] if "_review_assignment_id" in item["properties"]}
        assert len(owned) == 2 and owned.isdisjoint(item["id"] for item in claim.json()["features"])
        foreign_item = claim.json()["features"][0]
        vote = client.post(base + "/reviews/batch", headers=peer_headers, json={
            "decision": "include", "items": [{
                "item_id": foreign_item["id"],
                "assignment_version": foreign_item["properties"]["_review_assignment_version"],
            }],
        })
        assert vote.status_code == 404
        decision = client.get(base + "/review-queue", headers=headers).json()["features"][0]
        assert decision["properties"]["_review_own_decision"] is None
