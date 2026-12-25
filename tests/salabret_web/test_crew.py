"""Campaign membership, desktop privileges and explicit pilot accounts."""

from dataclasses import replace
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

from fastapi.testclient import TestClient
import pytest
from shapely.geometry import box, mapping
import yaml

from salabret_pipeline.project import initialize_project
from salabret_review import GeoPackageReviewRepository, ImportItem, ReviewService
from salabret_review.crew import CampaignCrew
from salabret_review.pilot import create_pilot_app
from salabret_review.review_workflow import (
    ASSIGNED_REVIEW_POLICIES, GENEROUS_REVIEW_POLICY, MANAGED_REVIEW_POLICY, QUEUE_REVIEW_POLICIES,
)
from salabret_web import WebConfig, create_web_app, load_web_config
from salabret_web.project_preferences import project_crew, save_crew


PROFILES = [{"name": "Beni", "role": "patron"}, {"name": "Toni", "role": "fisher"},
            {"name": "Lluís", "role": "fisher"}]
ORIGIN = "https://pilot.example.ts.net:8443"
URL = "/api/control/projects/estudi"


def test_pilot_access_files_are_private_per_campaign(tmp_path: Path) -> None:
    """Keep operator access maps outside campaign archives and resolve them beside web.yaml."""
    config = tmp_path / "web.yaml"
    data = {"schema_version": 1, "server": {}, "storage": {
        "projects_root": "projects", "review_roots": ["projects"],
        "jobs_database": "jobs.sqlite", "logs_dir": "logs",
    }}
    for pilots in ({"estudi": "projects/estudi/access.yaml"}, {"estudi": "access.yaml", "altre": "./access.yaml"}):
        config.write_text(yaml.safe_dump({**data, "review": {"pilots": pilots}}))
        with pytest.raises(ValueError):
            load_web_config(config)
    config.write_text(yaml.safe_dump({**data, "review": {"pilots": {"estudi": "private/access.yaml"}}}))
    assert load_web_config(config).review_pilots == {"estudi": tmp_path / "private/access.yaml"}


def test_campaign_creator_and_session(sample_config: WebConfig) -> None:
    """Create the patron with the campaign and keep their original ID on a transfer of command."""
    with TestClient(create_web_app(sample_config)) as client:
        preset = client.get("/api/control/startup-draft").json()
        data = {
            "name": "Estudi", "slug": "estudi", "source_path": preset["seeds"]["dataset"]["value"],
            "source_layer": "punts", "source_crs": "EPSG:25831", "imagery_type": "geotiff_collection",
            "imagery_folders": [preset["imagery"]["dataset"]["value"]], "imagery_product": "RGB",
            "imagery_provider": "Prova", "imagery_year": "mostra-v1", "imagery_crs": "EPSG:25831",
            "resolution_m": 1, "imagery_attribution": "Prova", "imagery_license": "CC0",
            "context_source_type": "disabled",
        }
        for invalid in [[], PROFILES[1:], PROFILES + [{"name": "Altre", "role": "patron"}],
                        [PROFILES[0], {"name": "beni", "role": "fisher"}]]:
            assert client.post("/api/control/projects", json={**data, "members": invalid}).status_code == 422
            assert not (sample_config.projects_root / "estudi").exists()
        response = client.post("/api/control/projects", json={**data, "members": PROFILES})
        assert response.status_code == 201, response.text
        session = response.json()["session"]
        assert session["actor"] == "Beni" and session["member"]["permissions"] == {"manage": True, "review": True}
        headers = {"X-Salabret-Session": session["token"]}
        assert client.get(URL + "/crew").status_code == 403
        assert client.get(URL + "/export").status_code == 403
        assert client.put(URL + "/people", headers=headers, json={"previous": [], "team": []}).status_code == 409
        assert client.patch(URL + "/sessions/current", headers=headers, json={"actor": "Toni"}).status_code == 403
        assert client.post(URL + "/sessions", headers={"Origin": "https://other.invalid"}).status_code == 403
        assert client.get("/api/control/catalog", headers={"Tailscale-User-Login": "Beni"}).status_code == 403
        crew = client.get(URL + "/crew", headers=headers).json()
        beni, toni, lluis = crew["members"]
        assert crew["creator_id"] == beni["reviewer_id"] == session["member"]["reviewer_id"]
        for invalid in [[beni], [beni, toni, {**lluis, "reviewer_id": "forged"}],
                        [{**beni, "active": False}, toni, lluis], [beni, toni, {**lluis, "login": "foreign"}]]:
            assert client.put(URL + "/crew", headers=headers, json={**crew, "members": invalid}).status_code == 422
        update = {**crew, "members": [{**beni, "role": "fisher"}, {**toni, "role": "patron"}, lluis]}
        result = client.put(URL + "/crew", headers=headers, json=update)
        assert result.status_code == 200 and result.json()["creator_id"] == beni["reviewer_id"]
        assert client.get(URL + "/crew", headers=headers).status_code == 409
        new = client.post(URL + "/sessions").json()
        assert new["actor"] == "Toni" and new["member"]["reviewer_id"] == toni["reviewer_id"]
        assert client.put(URL + "/crew", headers={"X-Salabret-Session": new["token"]}, json=update).status_code == 409
        assert client.get(URL + "/activity").json()["events"][1]["action"] == "crew_updated"
        copied = client.post(URL + "/clone", headers={"X-Salabret-Session": new["token"]},
                             json={"slug": "variant", "name": "Variant"}).json()["session"]
        clone = project_crew(sample_config.projects_root / "variant")
        assert copied["actor"] == "Toni" and copied["member"]["reviewer_id"] == clone.creator_id
        assert clone.creator_id != toni["reviewer_id"]
        assert clone.campaign_id != project_crew(sample_config.projects_root / "estudi").campaign_id


def _review(path: Path) -> ReviewService:
    service = ReviewService(GeoPackageReviewRepository(path))
    service.create_collection("Captures", collection_id="masks", working_crs="EPSG:4326")
    service.import_items("masks", [
        ImportItem(f"m{i}", box(1 + i * .01, 41, 1.001 + i * .01, 41.001))
        for i in range(6)
    ], source_crs="EPSG:4326")
    return service


@pytest.mark.parametrize("policy", sorted(QUEUE_REVIEW_POLICIES))
def test_scoped_campaign_review(sample_config: WebConfig, tmp_path: Path, policy: str) -> None:
    """Carry IDs from the local plan into a private review and forbid impersonation in both apps."""
    project = initialize_project("estudi", projects_root=sample_config.projects_root)
    crew = CampaignCrew.create(PROFILES)
    save_crew(project, crew)
    workspace = project.layout.dist_dir / "review.gpkg"
    service = _review(workspace)
    workspace.with_name("run.yaml").write_text(yaml.safe_dump({
        "run": {"completed_at": "2026-08-31T12:00:00+00:00", "project_config_sha256": project.config_sha256,
                "prepare_only": False, "models_requested": ["solarseg"]},
        "models": {"solarseg": {"status": "ok"}}, "segmenter": {"status": "ok"},
    }))
    with TestClient(create_web_app(sample_config)) as local:
        headers = {"X-Salabret-Session": local.post(URL + "/sessions").json()["token"]}
        wid = local.get("/api/workspaces").json()[0]["workspace_id"]
        workspace_url = f"/api/workspaces/{wid}"
        base = workspace_url + "/collections/masks"
        summary = local.get(base + "/workflow").json()
        members = [p["reviewer_id"] for p in summary["available_members"]]
        assert members == [p.reviewer_id for p in crew.members]
        assert local.post(workspace_url + "/reviewers", headers=headers, json={"display_name": "Toni"}).status_code == 403
        body = {"policy": policy, "reviewer_ids": members}
        if policy == GENEROUS_REVIEW_POLICY:
            body["batch_size"] = 2
        assert local.post(base + "/workflow", json=body).status_code == 403
        assert local.post(base + "/workflow", headers=headers, json={**body, "reviewer_ids": ["unknown"]}).status_code == 422
        result = local.post(base + "/workflow", headers=headers, json=body)
        assert result.status_code == 200, result.text
        assert local.get(base + "/review-queue", headers={"X-Reviewer-ID": members[1]}).status_code == 403
        assert local.get(base + "/review-queue", headers=headers).status_code == 200
        assert len(local.get(base + "/items", headers=headers).json()["features"]) == 6
        assert local.post(base + "/items/manual", json={}, headers={
            **headers, "X-Salabret-Member": members[1],
        }).status_code == 409
    config = tmp_path / "access.yaml"
    config.write_text(yaml.safe_dump({
        "origin": ORIGIN, "collection": "masks", "crew": crew.document(),
        "reviewers": {"beni@example.test": members[0], "toni@example.test": members[1]},
    }))
    with TestClient(create_pilot_app(workspace, config)) as remote:
        as_toni = {"Tailscale-User-Login": "toni@example.test", "X-Reviewer-ID": members[0], "Origin": ORIGIN}
        info, = remote.get("/api/workspaces", headers=as_toni).json()
        assert info["member"]["permissions"] == {"manage": False, "review": True}
        assert info["member"]["role_label"] == "Pescador" and info["member"]["name"] == "Toni"
        prefix = f"/api/workspaces/{info['workspace_id']}/collections/masks"
        for login in ("toni@example.test", "beni@example.test"):
            account = {**as_toni, "Tailscale-User-Login": login}
            for url in (URL + "/crew", URL + "/sessions", "/api/control/spatial/roots", "/analysis", "/projects",
                        prefix + "/export.geojson", prefix + "/geometry-proposals?mine=false", prefix + "/items",
                        "/api/workspaces/other/collections/masks/review-queue"):
                assert remote.get(url, headers=account).status_code == 404
            assert remote.post(prefix + "/workflow", headers=account, json=body).status_code == 404
        claim = remote.post(prefix + "/review-queue/claim", headers=as_toni)
        assert claim.status_code == (200 if policy == GENEROUS_REVIEW_POLICY else 404)
        tasks = remote.get(prefix + "/review-queue", headers=as_toni).json()["features"]
        assert {task["properties"]["_review_reviewer_id"] for task in tasks} == {members[1]}
        originals = remote.get(prefix + "/original-geometries", headers=as_toni).json()["features"]
        if policy != GENEROUS_REVIEW_POLICY:
            assert {item["id"] for item in originals} == {task["id"] for task in tasks}
        item = next(task for task in tasks if task["properties"]["_review_rights"]["decide"])
        duplicate = prefix + "/items/duplicate"
        copy = {"item_id": item["id"], "version": 1, "geometry": mapping(box(2.1, 41, 2.101, 41.001))}
        rights = item["properties"]["_review_rights"]
        assert rights["doubt"] and rights["publish_contour"] != rights["propose_contour"]
        assert rights["publish_contour"] == (policy in ASSIGNED_REVIEW_POLICIES)
        if policy == MANAGED_REVIEW_POLICY:
            blocked = next(task for task in tasks if task["properties"]["_review_assignment_role"] == "adjudicator")
            assert not any(blocked["properties"]["_review_rights"].values())
            assert "_review_primary_reviews" not in blocked["properties"]
            assert remote.post(duplicate, headers=as_toni, json={**copy, "item_id": blocked["id"]}).status_code == 409
            rejected = remote.post(prefix + "/reviews/batch", headers=as_toni, json={
                "items": [{"item_id": blocked["id"], "version": 1, "assignment_version": 1}],
                "decision": "include",
            })
            assert rejected.status_code == 409
        if rights["propose_contour"]:
            edit = {"item_id": item["id"], "version": 1, "assignment_version": 1,
                    "geometry": mapping(box(2, 41, 2.001, 41.001))}
            contour = {"crs": "EPSG:4326", "items": [edit]}
            target = prefix + "/items/batch/geometry"
            assert remote.put(target, headers=as_toni, json={**contour, "accept": True}).status_code == 422
            assert remote.put(target, headers=as_toni, json=contour).status_code == 200
            peer = {**as_toni, "Tailscale-User-Login": "beni@example.test"}
            assert not remote.get(prefix + "/geometry-proposals", headers=peer).json()["features"]
            assert len(remote.get(prefix + "/geometry-proposals", headers=as_toni).json()["features"]) == 1
            assert service.repository.get_item("masks", item["id"]).version == 1
        created = remote.post(duplicate, headers=as_toni, json=copy)
        assert created.status_code == 201, created.text
        props = created.json()["properties"]
        assert props["review_contribution_reviewer_id"] == members[1]
        assert props["_review_state"] == "pending" and props["_review_rights"]["publish_contour"]
        copy_id = created.json()["id"]
        other = {**as_toni, "Tailscale-User-Login": "beni@example.test"}
        assert remote.post(duplicate, headers=other, json={**copy, "item_id": copy_id}).status_code == 409
        personal = remote.get(prefix + "/review-queue", headers=as_toni).json()["features"]
        assert personal[-1]["id"] == copy_id and personal[-1]["properties"]["_review_rights"] == props["_review_rights"]
        result = remote.post(prefix + "/reviews/batch", headers=as_toni, json={
            "items": [{"item_id": key, "version": 1, "assignment_version": 1} for key in (item["id"], copy_id)],
            "reviewer_id": members[0], "decision": "include",
        })
        assert result.status_code == 200, result.text
        assert service.repository.get_item("masks", copy_id).review_state == "reviewed"
        assert {a.reviewer_id for a in service.repository.list_assignments("masks") if a.decision} == {members[1]}
        assert remote.get(prefix + "/workflow", headers=as_toni).status_code == 200


def test_live_suspension_private_grants_and_portable_roles(sample_config: WebConfig, tmp_path: Path) -> None:
    """Edit a published crew from one project and keep the login map off portable media."""
    context = initialize_project("estudi", projects_root=sample_config.projects_root)
    other = initialize_project("altre", projects_root=sample_config.projects_root)
    workspace = tmp_path / "review.gpkg"
    service = _review(workspace)
    original = service.create_reviewer("Revisor del pilot", enroll=False).reviewer_id
    service.configure_review_workflow("masks", [original], policy=GENEROUS_REVIEW_POLICY, batch_size=2)
    service.claim_review_batch("masks", original)
    proposal = CampaignCrew.create(PROFILES)
    crew = replace(proposal, creator_id=original,
                   members=(replace(proposal.patron, reviewer_id=original), *proposal.members[1:]))
    save_crew(context, crew)
    config = tmp_path / "access.yaml"
    config.write_text(yaml.safe_dump({
        "campaign": "estudi", "origin": ORIGIN, "collection": "masks", "crew": crew.document(),
        "reviewers": {"beni@example.test": original},
    }))
    app_config = replace(sample_config, review_pilots={"estudi": config})
    with TestClient(create_web_app(app_config)) as local, TestClient(create_pilot_app(workspace, config)) as remote:
        url = URL + "/crew"
        token = local.post(URL + "/sessions").json()["token"]
        headers = {"X-Salabret-Session": token}
        assert local.get(f"/api/control/projects/{other.project_slug}/crew", headers=headers).status_code == 409
        document = local.get(url, headers=headers).json()
        assert document["published"] and document["origin"] == ORIGIN
        beni, toni, lluis = document["members"]
        assert beni["login"] == "beni@example.test" and not toni["login"] and not lluis["login"]
        assert service.repository.get_reviewer(original).display_name == "Beni"
        assert len(service.repository.reviewer_queue("masks", original)) == 2
        assert remote.get("/", headers={"Tailscale-User-Login": "Toni"}).status_code == 401
        assert remote.get("/", headers=[("Tailscale-User-Login", "beni@example.test")] * 2).status_code == 401
        toni["login"] = "BENI@example.test"
        assert local.put(url, headers=headers, json=document).status_code == 422
        toni["login"] = "toni@example.test"
        fisher = {"Tailscale-User-Login": toni["login"]}
        for active in (True, False, True):
            document["members"][1]["active"] = active
            response = local.put(url, headers=headers, json=document)
            assert response.status_code == 200, response.text
            document = response.json()
            assert remote.get("/api/workspaces", headers=fisher).status_code == (200 if active else 401)
        assert remote.get("/api/workspaces", headers={**fisher, "X-Salabret-Member": original}).status_code == 409
        archive = local.get(URL + "/export", headers=headers)
        assert archive.status_code == 200, archive.text if archive.status_code != 200 else ""
        with ZipFile(BytesIO(archive.content)) as bundle:
            people = next(name for name in bundle.namelist() if name.endswith("resources/people.yaml"))
            assert not any(b"@example.test" in bundle.read(name) for name in bundle.namelist())
            assert yaml.safe_load(bundle.read(people))["crew"] == project_crew(context).document()
        restored_config = replace(sample_config, projects_root=tmp_path / "restored")
        with TestClient(create_web_app(restored_config)) as restored:
            response = restored.post("/api/control/projects/import", content=archive.content)
            assert response.status_code == 201, response.text
            opened = response.json()["session"]
            assert opened["member"]["reviewer_id"] == original
            restored_crew = restored.get(url, headers={"X-Salabret-Session": opened["token"]}).json()
            assert not restored_crew["published"] and not any(p["login"] for p in restored_crew["members"])
            assert [p["reviewer_id"] for p in restored_crew["members"]] == [p.reviewer_id for p in crew.members]
        document["members"][1]["login"] = ""
        assert local.put(url, headers=headers, json=document).status_code == 200
        assert remote.get("/", headers=fisher).status_code == 401
        assert remote.get("/", headers={"Tailscale-User-Login": "beni@example.test"}).status_code == 200
        config.write_text("reviewers: {}\nreviewers: {}\n")
        assert remote.get("/", headers={"Tailscale-User-Login": "beni@example.test"}).status_code == 401
