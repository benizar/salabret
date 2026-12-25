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


def test_pilot_can_propose_new_capture_and_accept_its_edited_contour(tmp_path: Path) -> None:
    """Keep the original proposal and confirm the assigned edit and vote atomically."""
    workspace = tmp_path / "pilot.gpkg"
    service, (ada, bernat) = generous_workspace(workspace)
    origin = "https://pilot.example.ts.net:8443"
    config = tmp_path / "access.yaml"
    config.write_text(yaml.safe_dump({
        "origin": origin, "collection": "masks", "reviewers": {"ada@example.test": ada, "bernat@example.test": bernat},
    }))
    with TestClient(create_pilot_app(workspace, config)) as client:
        author = {"Tailscale-User-Login": "ada@example.test", "Origin": origin}
        reviewer = {"Tailscale-User-Login": "bernat@example.test", "Origin": origin}
        workspace_id = client.get("/api/workspaces", headers=author).json()[0]["workspace_id"]
        base = f"/api/workspaces/{workspace_id}/collections/masks"
        original = box(349980, 4550000, 349985, 4550005)
        body = {"geometry": mapping(original), "crs": "EPSG:25831"}
        proposed = client.post(base + "/items/manual", json=body, headers=author)
        assert proposed.status_code == 201
        proposal = proposed.json()["properties"]
        item_id = proposal["_proposal_materialized_item_id"]
        assert proposal["_proposal_state"] == "submitted"
        assert service.repository.get_item("masks", item_id).review_state == "pending"

        claimed = client.post(base + "/review-queue/claim", headers=reviewer).json()["features"]
        own, other = claimed
        assert own["id"] == item_id
        edited = box(349980, 4550000, 349986, 4550006)
        edit = {"item_id": item_id, "version": 1, "assignment_version": 1, "geometry": mapping(edited)}
        payload = {"items": [edit], "accept": True, "crs": "EPSG:25831"}
        invalid = {"item_id": other["id"], "version": 2, "assignment_version": 1}
        assert client.put(base + "/items/batch/geometry", headers=reviewer,
                          json={**payload, "items": [edit, invalid]}).status_code == 409
        assert service.repository.get_item("masks", item_id).geometry.equals(original)
        accepted = client.put(base + "/items/batch/geometry", headers=reviewer, json=payload)
        assert accepted.status_code == 200
        item = service.repository.get_item("masks", item_id)
        assert item.review_state == "reviewed" and item.geometry.equals(edited)
        assert item.properties["review_contribution_reviewer_id"] == ada
        original_proposal, = service.repository.list_geometry_proposals("masks")
        assert original_proposal.state == "accepted" and original_proposal.geometry.equals(original)

        direct = client.post(base + "/items/manual", headers=author, json={
            **body, "accept": True, "geometry_tools": ["clone", "split"],
            "properties": {"created_from_review_item_id": item_id},
        })
        assert direct.status_code == 201
        contribution = direct.json()["properties"]
        direct_id = contribution["_proposal_materialized_item_id"]
        assert contribution["_proposal_state"] == "accepted"
        item = service.repository.get_item("masks", direct_id)
        assert item.review_state == "reviewed" and item.geometry.equals(original)
        assert item.properties["review_contribution_reviewer_id"] == ada
        assert item.properties["created_from_review_item_id"] == item_id
        assert service.repository.workflow_summary("masks")["pending_count"] == 6
        claimed = client.post(base + "/review-queue/claim", headers=author).json()["features"]
        assert direct_id not in {feature["id"] for feature in claimed}

        def capture_properties(headers: dict[str, str], capture_id: str) -> dict:
            response = client.get(base + "/review-queue?include_context=true", headers=headers)
            return next(item["properties"] for item in response.json()["features"] if item["id"] == capture_id)

        assert capture_properties(author, direct_id)["_review_can_revise"]
        assert "_review_can_revise" not in capture_properties(reviewer, direct_id)
        assert capture_properties(reviewer, item_id)["_review_can_revise"]
        assert "_review_can_revise" not in capture_properties(author, item_id)
        assert "_review_can_revise" not in capture_properties(author, "mask-0")

        revised = box(349980, 4550000, 349987, 4550007)
        revision = {**payload, "items": [{**edit, "version": 2, "assignment_version": 2,
                                        "geometry": mapping(revised)}]}
        endpoint = base + "/items/batch/geometry"
        assert client.put(endpoint, json=revision, headers=author).status_code == 404
        assert client.put(endpoint, json=revision, headers=reviewer).status_code == 200
        assert client.put(endpoint, json=revision, headers=reviewer).status_code == 409

        for version, decision in ((3, "remove"), (4, "uncertain"), (5, "include")):
            response = client.post(base + "/reviews/batch", headers=reviewer, json={
                "items": [{"item_id": item_id, "version": version, "assignment_version": version}],
                "decision": decision,
                **({"reason": "incomplete_capture"} if decision == "remove" else {}),
            })
            assert response.status_code == 200
            item = service.repository.get_item("masks", item_id)
            assert item.geometry.equals(revised)
            assert item.review_state == ("pending" if decision == "uncertain" else "reviewed")
            outcomes = service.repository.list_outcomes("masks", item_id=item_id)
            assert [outcome.final_decision for outcome in outcomes] == ([] if decision == "uncertain" else [decision])

        versions = service.repository.list_versions("masks", item_id=item_id)
        assert {entry.version: entry.decision for entry in versions} == {
            1: "include", 2: "include", 3: "include", 4: "remove", 5: "include", 6: "include",
        }
        assert next(entry for entry in versions if entry.version == 1).geometry.equals(original)
        direct_review = {
            "items": [{"item_id": direct_id, "version": 1, "assignment_version": 1}],
            "decision": "remove", "reason": "duplicate",
        }
        assert client.post(base + "/reviews/batch", json=direct_review, headers=reviewer).status_code == 404
        assert client.post(base + "/reviews/batch", json=direct_review, headers=author).status_code == 200
        assert service.repository.get_item("masks", direct_id).decision == "remove"


def test_pilot_reloads_account_grants_and_revocations(tmp_path: Path) -> None:
    """Recheck the private identity map and pool membership without restarting."""
    workspace = tmp_path / "pilot.gpkg"
    service, (ada, bernat) = generous_workspace(workspace)
    outsider = service.create_reviewer("Carla", enroll=False).reviewer_id
    origin = "https://pilot.example.ts.net:8443"
    config = tmp_path / "access.yaml"

    def grant(accounts: dict[str, str]) -> None:
        replacement = config.with_suffix(".tmp")
        replacement.write_text(yaml.safe_dump({
            "origin": origin, "collection": "masks", "reviewers": accounts,
        }))
        replacement.replace(config)

    grant({"ada@example.test": ada, "bernat@example.test": bernat})
    ada_headers = {"Tailscale-User-Login": "ada@example.test", "Origin": origin}
    bernat_headers = {"Tailscale-User-Login": "bernat@example.test", "Origin": origin}
    carla_headers = {"Tailscale-User-Login": "carla@example.test", "Origin": origin}
    with TestClient(create_pilot_app(workspace, config)) as client:
        workspace_id = client.get("/api/workspaces", headers=ada_headers).json()[0]["workspace_id"]
        claim = f"/api/workspaces/{workspace_id}/collections/masks/review-queue/claim"
        assert client.post(claim, headers=ada_headers).json()["claimed"] == 2
        grant({"bernat@example.test": bernat, "carla@example.test": outsider})
        assert client.get("/api/workspaces", headers=ada_headers).status_code == 401
        assert client.post(claim, headers=ada_headers).status_code == 401
        assert client.get("/api/workspaces", headers=carla_headers).status_code == 401
        assert client.get("/api/workspaces", headers=bernat_headers).status_code == 200
        assert len(service.repository.reviewer_queue("masks", ada)) == 2
        service.add_review_pool_member("masks", outsider)
        assert client.get("/api/workspaces", headers=carla_headers).status_code == 200
        config.write_text("reviewers: [")
        assert client.get("/api/workspaces", headers=carla_headers).status_code == 401
        grant({})
        assert client.post(claim, headers=bernat_headers).status_code == 401
        grant({"ada@example.test": ada})
        assert client.post(claim, headers=ada_headers).json()["claimed"] == 0
