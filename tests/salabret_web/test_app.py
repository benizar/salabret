"""Integration tests for the unified web application and configuration."""

from __future__ import annotations

from dataclasses import replace
from io import BytesIO
from pathlib import Path
from typing import Any
import json
import zipfile

import pytest
import yaml
import fiona
from shapely.geometry import MultiPoint, Point, box, mapping

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from click.testing import CliRunner
from fastapi import FastAPI
from fastapi.testclient import TestClient

import salabret_pipeline.config as pipeline_config
import salabret_web.app as web_app_module
from salabret_review import GeoPackageReviewRepository, ImportItem, ReviewService
from salabret_pipeline.calades import new_calada
from salabret_pipeline.project import ProjectContext, initialize_project
from salabret_pipeline.gis_outputs.metadata import write_run_metadata
from salabret_web import WebConfig, create_web_app, load_web_config
from salabret_web.app import _run_spec
from salabret_web.config import InputRoot, ReferenceMap
from salabret_web.model_library import register_model_library
from scripts.cli import cli


def test_model_library_registers_only_valid_new_yaml(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The form publishes definitions that model discovery can load immediately."""
    assets = Path(web_app_module.__file__).parent / "static"
    original = pipeline_config.load_model_config("solarseg")
    task_defaults = pipeline_config.load_task_defaults()
    monkeypatch.setattr(pipeline_config, "PROJECT_ROOT", tmp_path)
    (tmp_path / "modules").mkdir()
    catalog = tmp_path / "res" / "catalogs" / "task-defaults.yaml"
    catalog.parent.mkdir(parents=True)
    catalog.write_text(yaml.safe_dump(task_defaults), encoding="utf-8")
    app = FastAPI()
    register_model_library(app, assets)
    definition = {**original, "module": "model-local"}
    headers = {"Origin": "http://testserver"}
    with TestClient(app) as client:
        assert client.post("/models", data={"definition": yaml.safe_dump(definition)}).status_code == 403
        bad = yaml.safe_dump({**definition, "adapter": "unknown"})
        assert client.post("/models", headers=headers, data={"definition": bad}).status_code == 400
        assert not list((tmp_path / "modules").iterdir())
        response = client.post(
            "/models", headers=headers, data={"definition": yaml.safe_dump(definition)},
            follow_redirects=False,
        )
        assert response.status_code == 303
        assert "/api/control/model-yaml/model-local" in client.get("/models").text
        duplicate = yaml.safe_dump({**definition, "model_name": "changed"})
        assert client.post("/models", headers=headers, data={"definition": duplicate}).status_code == 409
        assert yaml.safe_load(client.get("/api/control/model-yaml/model-local").text) == definition


def test_web_browses_local_vrt_and_rejects_unapproved_dependencies(tmp_path: Path) -> None:
    """Raster selection uses the same approved roots as the vector browser."""
    import numpy as np
    import rasterio
    from PIL import Image
    from rasterio.shutil import copy as raster_copy
    from rasterio.transform import from_origin

    config = replace(_web_config(tmp_path), reference_maps=tuple(
        ReferenceMap.from_mapping({
            "label": f"ICGC {year}", "url": "https://example.test/wms",
            "layer": f"ortho-{year}", "attribution": "ICGC",
            "provider": "ICGC", "product": "Ortofoto Territorial RGB", "year": year,
        })
        for year in (2023, 2024)
    ))
    directory = config.input_roots[0].path
    tile, vrt = directory / "tile.tif", directory / "mosaic.vrt"
    with rasterio.open(tile, "w", driver="GTiff", width=2, height=2, count=3,
                       dtype="uint8", crs="EPSG:25831", transform=from_origin(400000, 4600000, 1, 1)) as source:
        source.write(np.ones((3, 2, 2), dtype="uint8"))
    raster_copy(tile, vrt, driver="VRT")
    workspace = config.review_roots[1] / "review.gpkg"
    workspace.parent.mkdir(parents=True)
    ReviewService(GeoPackageReviewRepository(workspace)).create_collection(
        "Masks", collection_id="masks", working_crs="EPSG:25831",
    )
    write_run_metadata(workspace, workspace.with_name("run.yaml"), {
        "imagery": {
            "provider": "ICGC", "product": "Ortofoto Territorial RGB", "year": 2024, "source": "local",
            "sources": [{"type": "geotiff_collection", "name": "local", "folders": [str(vrt)]}],
        },
    })
    with TestClient(create_web_app(config)) as client:
        listed = client.get("/api/control/spatial/entries", params={"root_id": "inputs", "kind": "raster"})
        assert {item["name"] for item in listed.json()["entries"]} == {"mosaic.vrt"}
        inspected = client.post("/api/control/spatial/inspect", json={"root_id": "inputs", "path": "mosaic.vrt", "kind": "raster"})
        assert inspected.status_code == 200, inspected.text
        assert inspected.json()["raster"]["resolution_m"] == 1
        assert inspected.json()["raster"]["dependencies"] == 2
        assert inspected.json()['pantena'] is None
        workspace_id = client.get("/api/workspaces").json()[0]["workspace_id"]
        basemap = client.get(f"/api/control/review-imagery/{workspace_id}").json()
        assert basemap["local"]["value"] == str(vrt)
        assert basemap["local"]["year"] == 2024
        assert basemap["local"]["label"] == "ICGC · 2024 · Local · Ortofoto Territorial RGB"
        assert basemap["matching_reference"]["layer"] == "ortho-2024"
        url = "/api/control/spatial/raster-preview"
        viewport = {"value": str(vrt), "crs": "EPSG:25831", "bbox": "400000,4599998,400002,4600000",
                    "width": 4, "height": 4}
        preview = client.get(url, params=viewport)
        assert preview.status_code == 200 and preview.headers["content-type"] == "image/png"
        image = Image.open(BytesIO(preview.content))
        assert image.size == (4, 4) and image.getpixel((1, 1)) == (1, 1, 1, 255)
        assert client.get(url, params={**viewport, "bbox": "400010,4599998,400012,4600000"}).status_code == 204
        assert client.get(url, params={**viewport, "bbox": "380000,4599998,400002,4600000"}).status_code == 422
        assert client.get(url, params={**viewport, "width": 1025}).status_code == 422
        import json
        (directory / 'PANTENA.json').write_text(json.dumps({
            'format': 'pantena-package', 'id': 'local', 'provider': 'fixture',
            'products': [{'path': 'other.vrt', 'year': 2018}, {'path':'mosaic.vrt', 'year':2024}],
        }), encoding='utf-8')
        metadata = client.post('/api/control/spatial/inspect', json={'root_id':'inputs','path':'mosaic.vrt','kind':'raster'}).json()['pantena']
        assert metadata['year'] == 2024 and metadata['manifest'] == 'PANTENA.json'
        basemap = client.get(f"/api/control/review-imagery/{workspace_id}").json()
        assert basemap["local"]["label"] == "ICGC · 2024 · Local (Pantena) · Ortofoto Territorial RGB"
        outside = tmp_path / "outside.tif"
        outside.write_bytes(tile.read_bytes())
        raster_copy(outside, directory / "escape.vrt", driver="VRT")
        blocked = client.post("/api/control/spatial/inspect", json={"root_id": "inputs", "path": "escape.vrt", "kind": "raster"})
        assert blocked.status_code == 422
        assert client.get(url, params={**viewport, "value": str(directory / "escape.vrt")}).status_code == 422
        assert client.get(url, params={**viewport, "value": str(outside)}).status_code == 404
        tile.unlink()
        missing = client.post("/api/control/spatial/inspect", json={"root_id": "inputs", "path": "mosaic.vrt", "kind": "raster"})
        assert missing.status_code == 422


def _web_config(tmp_path: Path) -> WebConfig:
    inputs = tmp_path / "inputs"
    inputs.mkdir(exist_ok=True)
    return WebConfig(
        host="127.0.0.1",
        port=8123,
        projects_root=tmp_path / "projects",
        review_roots=(tmp_path / "projects", tmp_path / "reviews"),
        jobs_database=tmp_path / "state" / "jobs.sqlite",
        logs_dir=tmp_path / "state" / "logs",
        max_parallel_runs=1,
        input_roots=(InputRoot("inputs", "Input data", inputs.resolve()),),
    )


def test_review_uses_project_map_catalog_without_changing_the_calada(tmp_path: Path) -> None:
    """Project entries augment server maps and override the same WMS layer."""
    base = {
        "label": "WMS del servidor", "url": "https://example.test/wms",
        "layer": "ortho-2024", "attribution": "Prova",
        "provider": "Prova", "product": "RGB", "year": 2024,
    }
    config = replace(_web_config(tmp_path), reference_maps=(ReferenceMap.from_mapping(base),))
    project = initialize_project("mapes", projects_root=config.projects_root)
    workspace = project.configured_path("output_dir") / "review.gpkg"
    ReviewService(GeoPackageReviewRepository(workspace)).create_collection(
        "Masks", collection_id="masks", working_crs="EPSG:25831",
    )
    write_run_metadata(workspace, workspace.with_name("run.yaml"), {
        "imagery": {"provider": "Prova", "product": "RGB", "year": 2024},
    })
    catalog = project.root / "resources" / "reference-maps.yaml"
    catalog.parent.mkdir()
    project_base = {**base, "label": "WMS del projecte"}
    older = {**base, "label": "WMS històric", "layer": "ortho-2020", "year": 2020}
    with TestClient(create_web_app(config)) as client:
        workspace_id = client.get("/api/workspaces").json()[0]["workspace_id"]
        imagery_url = f"/api/control/review-imagery/{workspace_id}"
        resources_url = "/api/control/projects/mapes/map-resources"
        assert client.get(imagery_url).json()["matching_reference"] == base
        assert client.get(resources_url).json() == {
            "reference_maps": [{**base, "scope": "server"}], "reference_map_warning": None,
        }

        catalog.write_text(yaml.safe_dump({"reference_maps": [project_base, older]}), encoding="utf-8")
        maps = client.get(imagery_url).json()
        assert maps["reference_maps"] == [project_base, older]
        assert maps["matching_reference"] == project_base
        roots_url = "/api/control/spatial/roots"
        assert client.get(roots_url, params={"project": "mapes"}).json()["reference_maps"] == [project_base, older]
        assert client.get(roots_url).json()["reference_maps"] == [base]
        assert client.get(resources_url).json()["reference_maps"] == [
            {**project_base, "scope": "project"}, {**older, "scope": "project"},
        ]
        extra = {**base, "layer": "ortho-2017", "year": 2017}
        assert client.post(resources_url, json=extra).status_code == 201
        assert client.post(resources_url, json=extra).status_code == 409
        assert client.get(imagery_url).json()["reference_maps"] == [project_base, older, extra]
        assert client.get("/api/control/projects/absent/map-resources").status_code == 404

        catalog.write_text("reference_maps: {invalid: true}\n", encoding="utf-8")
        maps = client.get(imagery_url).json()
        assert maps["matching_reference"] == base
        assert "catàleg WMS del projecte" in maps["reference_map_warning"]
        assert client.get(resources_url).json()["reference_map_warning"] == maps["reference_map_warning"]
        assert ProjectContext.load("mapes", projects_root=config.projects_root).config_sha256 == project.config_sha256


def test_project_roster_can_change_with_saved_calada(tmp_path: Path) -> None:
    """Keep immutable plans and recorded sessions while rejecting stale roster edits."""
    config = _web_config(tmp_path)
    project = initialize_project("persones", projects_root=config.projects_root)
    project.config["project"]["team"] = ["Llegat"]
    project.layout.config_path.write_text(yaml.safe_dump(project.config), encoding="utf-8")
    calada = new_calada(project, "prova", "Prova")
    plan_before = calada.layout.config_path.read_bytes()
    url = "/api/control/projects/persones"
    with TestClient(create_web_app(config)) as client:
        assert client.get(f"{url}/people").json() == {"team": ["Llegat"]}
        opened = client.post(f"{url}/sessions").json()
        headers = {"X-Salabret-Session": opened["token"]}
        assert client.patch(f"{url}/sessions/current", headers=headers, json={"actor": "Llegat"}).status_code == 200
        assert client.put(
            f"{url}/people", headers=headers, json={"team": ["Ada", " Ada "], "previous": ["Llegat"]},
        ).status_code == 422
        assert client.put(
            f"{url}/people", headers=headers, json={"team": ["Ada"], "previous": ["Llegat"]},
        ).json() == {"team": ["Ada"]}
        assert client.put(
            f"{url}/people", headers=headers, json={"team": ["Bernat"], "previous": ["Llegat"]},
        ).status_code == 409
        assert client.get("/api/control/catalog").json()["projects"][0]["team"] == ["Ada"]
        assert client.get(f"{url}/activity").json()["sessions"][0]["actor"] == "Llegat"
    assert calada.layout.config_path.read_bytes() == plan_before


def test_review_source_seeds_uses_recorded_source_and_viewport(tmp_path: Path) -> None:
    """Source points outside the prepared chips are still available to the map."""
    config = _web_config(tmp_path)
    points = config.input_roots[0].path / "source.gpkg"
    with fiona.open(points, "w", driver="GPKG", layer="seeds", crs="EPSG:4326",
                    schema={"geometry": "Point", "properties": {"private": "str"}}) as output:
        for x in (1, 1.1, 2):
            output.write({"geometry": mapping(Point(x, 41)), "properties": {"private": "value"}})
    workspace = config.review_roots[1] / "review.gpkg"
    workspace.parent.mkdir(parents=True)
    ReviewService(GeoPackageReviewRepository(workspace)).create_collection(
        "Masks", collection_id="masks", working_crs="EPSG:4326",
    )
    run = workspace.with_name("run.yaml")
    write_run_metadata(workspace, run, {"source": {"path": str(points), "layer": "seeds"}})
    with TestClient(create_web_app(config)) as client:
        workspace_id = client.get("/api/workspaces").json()[0]["workspace_id"]
        url = f"/api/control/review-source-seeds/{workspace_id}"
        viewport = {"minx": 1.05, "miny": 40.9, "maxx": 1.15, "maxy": 41.1}
        response = client.get(url, params=viewport)
        assert response.status_code == 200 and not response.json()["truncated"]
        feature, = response.json()["features"]
        assert feature["geometry"]["coordinates"] == [1.1, 41]
        assert set(feature["properties"]) == {"source_fid"}
        outside = tmp_path / "outside.gpkg"
        outside.write_bytes(points.read_bytes())
        write_run_metadata(workspace, run, {"source": {"path": str(outside), "layer": "seeds"}})
        assert client.get(url, params=viewport).status_code == 404


def test_openapi_exposes_session_and_verification_routes(tmp_path: Path) -> None:
    """The complete public schema resolves response types without opening a project."""
    with TestClient(create_web_app(_web_config(tmp_path))) as client:
        response = client.get('/openapi.json')
        assert response.status_code == 200
        paths = response.json()['paths']
        for endpoint in ('sessions', 'verify-inputs'):
            assert 'post' in paths[f'/api/control/projects/{{slug}}/{endpoint}']


def _job_project(config: WebConfig) -> ProjectContext:
    """Use a real permitted VRT in tests that mock model preflight and the worker."""
    import rasterio
    from rasterio.shutil import copy as raster_copy
    from rasterio.transform import from_origin

    context = initialize_project('configured', projects_root=config.projects_root)
    folder = config.input_roots[0].path
    with rasterio.open(folder / 'tile.tif', 'w', driver='GTiff', width=2, height=2, count=3,
                       dtype='uint8', crs='EPSG:25831', transform=from_origin(400000, 4600000, 1, 1)):
        pass
    raster_copy(folder / 'tile.tif', folder / 'mosaic.vrt', driver='VRT')
    context.config['pipeline']['imagery']['sources'][0]['folders'] = [str(folder / 'mosaic.vrt')]
    context.layout.config_path.write_text(yaml.safe_dump(context.config), encoding='utf-8')
    return context


def test_load_web_config_resolves_storage_relative_to_yaml(tmp_path: Path) -> None:
    """Relative storage paths are stable regardless of the current directory."""
    path = tmp_path / "config" / "web.yaml"
    path.parent.mkdir()
    (path.parent / "data").mkdir()
    path.write_text(
        yaml.safe_dump(
            {
                "schema_version": 1,
                "server": {"host": "0.0.0.0", "port": 9000},
                "storage": {
                    "projects_root": "../projects",
                    "review_roots": ["../projects", "../reviews"],
                    "jobs_database": "../state/jobs.sqlite",
                    "logs_dir": "../state/logs",
                    "input_roots": [
                        {"id": "data", "label": "Spatial data", "path": "data"}
                    ],
                    "resource_catalogs": {
                        "seed_sources": "seed-sources.yaml",
                        "imagery_sources": "imagery-sources.yaml",
                        "context_sources": "context-sources.yaml",
                    },
                },
                "workers": {"max_parallel_runs": 2},
            }
        ),
        encoding="utf-8",
    )

    config = load_web_config(path)

    assert config.host == "0.0.0.0"
    assert config.port == 9000
    assert config.projects_root == (tmp_path / "projects").resolve()
    assert config.review_roots == (
        (tmp_path / "projects").resolve(),
        (tmp_path / "reviews").resolve(),
    )
    assert config.max_parallel_runs == 2
    assert config.input_roots == (
        InputRoot("data", "Spatial data", (path.parent / "data").resolve()),
    )
    assert config.resource_catalogs == (
        ("seed_sources", (path.parent / "seed-sources.yaml").resolve()),
        ("imagery_sources", (path.parent / "imagery-sources.yaml").resolve()),
        ("context_sources", (path.parent / "context-sources.yaml").resolve()),
    )


def test_web_app_does_not_publish_or_create_resource_catalog_entries(tmp_path: Path) -> None:
    """Disk selection must not depend on, or modify, legacy YAML catalogs."""
    config = _web_config(tmp_path)
    path = tmp_path / "catalogs" / "seed-sources.yaml"
    config = replace(
        config,
        resource_catalogs=(("seed_sources", path),),
    )

    with TestClient(create_web_app(config)) as client:
        response = client.post(
            "/api/control/resource-catalogs/seed_sources",
            json={
                "id": "shared-seeds",
                "label": "Shared seeds",
                "description": "Reusable point source",
                "config": {
                    "source_path": "repository://res/data/seeds.gpkg",
                    "source_layer": "seeds",
                    "source_crs": "EPSG:25831",
                },
            },
        )
        catalog = client.get("/api/control/catalog").json()

    assert response.status_code == 404
    assert 'resource_catalogs' not in catalog
    assert not path.exists()


def test_web_app_clones_a_saved_project_for_an_experiment(tmp_path: Path) -> None:
    """The clone endpoint creates an independent project without a result."""
    config = _web_config(tmp_path)
    initialize_project("configured", projects_root=config.projects_root)

    with TestClient(create_web_app(config)) as client:
        response = client.post(
            "/api/control/projects/configured/clone",
            json={
                "slug": "configured-experiment",
                "name": "Configured experiment",
                "description": "Change one model",
            },
        )

    assert response.status_code == 201
    assert response.json()["slug"] == "configured-experiment"
    cloned = config.projects_root / "configured-experiment"
    assert (cloned / "project.yaml").is_file()
    assert not (cloned / "dist" / "run.yaml").exists()


def test_web_transports_project_and_discovers_restored_reviews(tmp_path: Path) -> None:
    """Download/upload preserves review metadata and refreshes both catalogs."""
    source_config = _web_config(tmp_path)
    context = initialize_project("portable", projects_root=source_config.projects_root)
    context = context.with_overrides({"paths": {"model_cache_dir": "sandbox/models"}})
    context.layout.config_path.write_text(yaml.safe_dump(context.config), encoding="utf-8")
    workspace = context.layout.dist_dir / "review.gpkg"
    workspace.parent.mkdir(exist_ok=True)
    service = ReviewService(GeoPackageReviewRepository(workspace))
    service.create_collection("Reviewed masks", collection_id="masks", working_crs="EPSG:4326")
    item = service.import_items(
        "masks", [ImportItem("mask", box(1, 1, 2, 2))], source_crs="EPSG:4326",
    )[0]
    service.review_many(
        "masks", [(item.item_id, item.version)], action="remove", reason="shadow",
    )
    reviewer = service.create_reviewer("Ada")
    (context.layout.cache_dir / "prepared.tif").write_bytes(b"cached crop")
    with TestClient(create_web_app(source_config)) as client:
        page = client.get("/segment").text
        assert 'id="export-project"' not in page
        assert 'id="import-project-form"' in page
        response = client.get("/api/control/projects/portable/export")
        assert response.status_code == 200
        assert "portable.salabret" in response.headers["content-disposition"]
        assert client.post('/api/control/projects/portable/package', json={'exported_by':' '}).status_code == 422
        snapshot = client.post('/api/control/projects/portable/package', json={'exported_by':' Júlia '})
        assert snapshot.status_code == 200, snapshot.text
        with zipfile.ZipFile(source_config.projects_root / snapshot.json()['filename']) as saved:
            receipt = json.loads(saved.read('salabret-transfer.json'))['salabret_export']
            assert receipt['exported_by'] == 'Júlia' and receipt['exported_at']
        assert 'Júlia' in client.get('/api/control/people?project=portable').json()['participants']
        archive = response.content

    destination = replace(
        source_config, projects_root=tmp_path / "restored",
        review_roots=(tmp_path / "restored",),
    )
    with TestClient(create_web_app(destination)) as client:
        assert client.get("/api/control/catalog").json()["projects"] == []
        response = client.post(
            "/api/control/projects/import", content=archive,
            headers={"Content-Type": "application/zip"},
        )
        assert response.status_code == 201, response.text
        assert response.json()["slug"] == "portable"
        catalog = client.get("/api/control/catalog").json()
        assert catalog["projects"][0]["slug"] == "portable"
        assert len(client.get("/api/workspaces").json()) == 1
        restored = GeoPackageReviewRepository(destination.projects_root / "portable/dist/review.gpkg")
        assert restored.list_reviewers()[0].reviewer_id == reviewer.reviewer_id
        decision = restored.get_item("masks", "mask")
        assert decision.decision == "remove"
        assert decision.review_state == "reviewed"
        assert decision.geometry.equals(item.geometry)
        assert (destination.projects_root / "portable/sandbox/cache/prepared.tif").read_bytes() == b"cached crop"
        conflict = client.post("/api/control/projects/import", content=archive)
        assert conflict.status_code == 409
        invalid = client.post("/api/control/projects/import", content=b"not a zip")
        assert invalid.status_code == 422


def test_web_transfer_rejects_active_runs_and_oversized_uploads(tmp_path: Path) -> None:
    """An executing project cannot be archived and upload size is bounded."""
    config = replace(_web_config(tmp_path), project_transfer_max_bytes=10)
    initialize_project("active", projects_root=config.projects_root)
    app = create_web_app(config)
    with TestClient(app) as client:
        app.state.job_store.create_job("active", "active", "cpu", {})
        assert client.get("/api/control/projects/active/export").status_code == 409
        response = client.post("/api/control/projects/import", content=b"x" * 11)
        assert response.status_code == 422
        assert "size limit" in response.json()["detail"]


def test_web_model_metadata_exposes_provenance_and_planned_candidates(tmp_path: Path) -> None:
    """One YAML registry backs selectable models and inspectable future models."""
    with TestClient(create_web_app(_web_config(tmp_path))) as client:
        models = {item["name"]: item for item in client.get("/api/control/models").json()}
        manifests = {item["name"]: item for item in client.get("/api/control/model-manifests").json()}
        assert models["solarseg"]["provenance"]["publisher"] == "finloop"
        assert models["solarseg"]["download"]["filename"] == "best.pt"
        assert "sam3" not in models
        assert manifests["sam3"]["status"] == "planned"


def test_control_catalog_caches_reads_and_invalidates_mutations(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Frequent job polling must not repeatedly rescan every project."""
    config = _web_config(tmp_path)
    initialize_project("configured", projects_root=config.projects_root)
    original = web_app_module.list_project_descriptors
    calls = 0

    def counting_descriptors(projects_root: Path) -> list[dict[str, Any]]:
        nonlocal calls
        calls += 1
        return original(projects_root)

    monkeypatch.setattr(
        web_app_module,
        "list_project_descriptors",
        counting_descriptors,
    )
    app = create_web_app(config)
    with TestClient(app) as client:
        assert client.get("/api/control/catalog").status_code == 200
        assert client.get("/api/control/catalog").status_code == 200
        assert calls == 1
        cloned = client.post(
            "/api/control/projects/configured/clone",
            json={
                "slug": "configured-copy",
                "name": "Configured copy",
                "description": "Invalidate cached catalog",
            },
        )
        assert cloned.status_code == 201
        catalog = client.get("/api/control/catalog").json()
        assert calls == 2
        job = app.state.job_store.create_job(
            "configured",
            "configured",
            "cpu",
            {},
        )
        app.state.job_store.mark_running(job.job_id, 123)
        assert client.get("/api/control/catalog").status_code == 200
        assert calls == 3
        app.state.job_store.finish(job.job_id, "cancelled")
        assert client.get("/api/control/catalog").status_code == 200
        project_config = config.projects_root / "configured" / "project.yaml"
        project_config.write_text(
            project_config.read_text(encoding="utf-8") + "\n",
            encoding="utf-8",
        )
        assert client.get("/api/control/catalog").status_code == 200

    assert calls == 5
    assert {project["slug"] for project in catalog["projects"]} == {
        "configured",
        "configured-copy",
    }


def test_web_app_serves_all_tools_and_workspace_statistics(tmp_path: Path) -> None:
    """One process exposes the workbench without breaking scoped review APIs."""
    config = _web_config(tmp_path)
    workspace = config.review_roots[1] / "example" / "review.gpkg"
    workspace.parent.mkdir(parents=True)
    external_review = ReviewService(GeoPackageReviewRepository(workspace))
    external_review.create_collection(
        "Masks",
        collection_id="masks",
        working_crs="EPSG:4326",
    )
    context = initialize_project("configured", projects_root=config.projects_root)
    project_review = ReviewService(
        GeoPackageReviewRepository(context.layout.dist_dir / "review.gpkg")
    )
    project_review.create_collection(
        "Project masks",
        collection_id="project-masks",
        working_crs="EPSG:4326",
    )
    project_review.import_items(
        "project-masks", [ImportItem("first", box(1, 41, 1.01, 41.01))], source_crs="EPSG:4326",
    )
    project_review.accept("project-masks", "first", expected_version=1)
    (context.layout.dist_dir / "run.yaml").write_text(
        yaml.safe_dump(
            {
                "run": {
                    "completed_at": "2026-08-31T12:00:00+00:00",
                    "project_config_sha256": context.config_sha256,
                    'prepare_only': False, 'models_requested':['solarseg'],
                }, 'models':{'solarseg':{'status':'ok'}}, 'segmenter':{'status':'ok'},
            }
        ),
        encoding="utf-8",
    )
    app = create_web_app(config)

    with TestClient(app) as client:
        assert client.get("/", follow_redirects=False).headers["location"] == "/projects"
        assert '<h1 class="visually-hidden">Campanyes</h1>' in client.get('/projects').text
        segment = client.get("/segment?project=configured")
        assert segment.status_code == 200
        assert '<h1 class="visually-hidden">Eixides</h1>' in segment.text
        assert "Projectes de segmentació" not in segment.text
        assert '>Campanyes</a>' in segment.text
        assert "Revisió</span></a>" in segment.text
        assert "Anàlisi</span></a>" in segment.text
        assert 'aria-labelledby="identity-heading"' in segment.text
        assert "Repartir equilibradament per" in segment.text
        assert 'id="browse-seeds"' in segment.text and 'id="browse-imagery"' in segment.text
        assert 'id="seed-resource"' not in segment.text and 'id="imagery-resource"' not in segment.text
        assert 'id="pantena-preview"' in segment.text
        assert 'id="seed-selection-dialog"' in segment.text
        assert 'name="selection_mode"' in segment.text and 'value="all">Totes les filtrades' in segment.text
        assert 'id="execution-plan-summary"' in segment.text
        assert 'id="execution-estimate"' in segment.text
        assert 'href="/static/workbench.svg#seeds"' in segment.text
        sprite = client.get('/static/workbench.svg').text
        seed_symbol = sprite.split('id="seeds"', 1)[1].split(
            "</symbol>", 1
        )[0]
        assert seed_symbol.count("<circle") == 6
        assert "<path" not in seed_symbol
        for icon in ('save','validate','play'):
            assert f'href="/static/workbench.svg#{icon}"' in segment.text
        assert "Aplica la plantilla" not in segment.text
        assert 'id="resource-detail-dialog"' in segment.text
        assert 'data-add-resource=' not in segment.text
        assert "resource-backed-fields" in segment.text
        assert "Clona la campanya sense eixides" in segment.text
        assert 'id="status-project-name"' in segment.text
        assert 'id="segment-open-review"' in segment.text
        assert 'id="segment-open-analysis"' in segment.text
        assert 'id="project-list"' not in segment.text
        assert "Un projecte · una configuració · una execució" not in segment.text
        assert 'id="seed-layer-select"' in segment.text
        assert 'id="context-layer-select"' in segment.text
        assert (
            'class="field span-2 context-local context-layer" hidden'
            in segment.text
        )
        assert 'id="stratify-field-select"' in segment.text
        assert 'id="filter-attribute" data-transient' in segment.text
        assert 'id="filter-operator" data-transient' in segment.text
        people_shell = client.get("/static/shell.html").text
        assert 'id="project-team"' in people_shell and 'id="project-team"' not in segment.text
        assert 'id="team-add"' in people_shell and 'id="team-suggestions"' in people_shell
        assert 'id="filter-boolean-value" data-transient hidden' in segment.text
        assert 'id="context-id-select"' in segment.text
        assert '/web-static/segment.js?v=' in segment.text
        assert "Servei WFS" not in segment.text
        assert 'id="context-role"' in segment.text
        assert "URL WFS cadastral" not in segment.text
        assert "Parcel·les cadastrals INSPIRE" not in segment.text
        assert "https://ovc.catastro.meh.es/INSPIRE/wfsCP.aspx" not in segment.text
        assert "OGC API Features" not in segment.text
        assert "Predicat llavor" in segment.text
        assert "Carrega context" in segment.text
        assert "FIDs interns separats per coma" in segment.text
        for assumed_example in (
            "Municipis",
            "municipalities",
            "Vila-seca",
            "municipi-solar",
            "Inventari solar municipal",
            "Ortofoto 2024",
        ):
            assert assumed_example not in segment.text
        assert 'name="source_crs" value="EPSG:25831"' not in segment.text
        assert 'name="imagery_crs" value="EPSG:25831"' not in segment.text
        assert 'name="resolution_m"' in segment.text
        assert 'name="chip_size_px"' not in segment.text
        assert 'name="chip_overlap_px"' not in segment.text
        assert "COORD_1K" not in segment.text
        assert 'id="models-heading"' in segment.text
        assert "Retall compartit (px)" not in segment.text
        assert "Cada adaptador redimensiona després" not in segment.text
        assert "Indica la resolució de la font" not in segment.text
        assert "80 m a 0,25 m/px" not in segment.text
        assert "Data / edició" in segment.text
        assert "Validar automàticament" not in segment.text
        assert "Retalls d’inferència" in segment.text
        assert "Models de proposta" in segment.text
        assert "Comparació zero-shot" in segment.text
        assert "no generen màscares" in segment.text
        assert 'id="stage-progress"' in segment.text
        assert "regular rows of photovoltaic panels" not in segment.text
        assert 'id="run-heading"' in segment.text
        assert 'id="preflight-dialog"' in segment.text
        assert segment.text.index('id="validate-project"') < segment.text.index(
            'id="save-plan"'
        ) < segment.text.index('id="execute-project"')
        assert "Consens entre models" not in segment.text
        zero_shot_section = segment.text.index(
            'class="calada-column form-section zero-shot-section"'
        )
        general_vocabulary = segment.text.index("Vocabulari compartit")
        zero_shot_models = segment.text.index('id="zero-shot-models"')
        assert zero_shot_section < zero_shot_models < general_vocabulary
        assert 'id="zero-shot-model-summary"' in segment.text
        assert 'id="vocabulary-preset"' in segment.text and "Afegeix el vocabulari FV" not in segment.text
        assert 'id="open-review-plan"' in client.get("/projects").text
        assert [plan["calada_id"] for plan in client.get("/api/control/projects/configured/calades").json()] == ["inicial"]
        assert "Fotovoltaica" in client.get("/models").text
        assert "module: solarseg" in client.get("/api/control/model-yaml/solarseg").text
        assert "Excepcions de vocabulari per model" not in segment.text
        assert "Utilitza vocabulari específic" not in segment.text
        assert "Configuració desada al projecte" not in segment.text
        assert 'aria-labelledby="spatial-dialog-title"' in segment.text
        assert '/web-static/segment_logic.js?v=' in segment.text
        review = client.get("/review?project=configured")
        assert review.status_code == 200
        analysis = client.get("/analysis?project=configured")
        assert analysis.status_code == 200
        assert analysis.headers["cache-control"] == "no-store"
        for page in (segment, review, analysis):
            assert 'class="suite-header"' in page.text
            assert '>Eixides</a>' in page.text
            assert "Revisió</span></a>" in page.text
            assert "Anàlisi</span></a>" in page.text
            assert 'Campanya</span>' in page.text or 'id="status-project-name"' in page.text
        assert 'id="reviewer-menu"' in review.text
        assert 'id="reviewer-menu"' not in segment.text
        assert 'id="reviewer-menu"' not in analysis.text
        assert 'id="review-link"' in review.text
        assert 'class="active" href="/review" aria-current="page"' in review.text
        assert "Mètriques de revisió i models" in analysis.text
        assert 'id="analysis-panes"' in analysis.text
        assert 'class="tool-ribbon"' in analysis.text and 'class="tool-ribbon"' not in review.text
        assert 'id="region-picker"' in segment.text and 'id="seed-preview"' not in segment.text
        assert 'class="table-scroll"' in analysis.text
        assert "Confiança automàtica × revisió" in analysis.text
        assert "Consens entre models" in analysis.text
        assert 'id="open-execution"' in analysis.text
        assert 'id="open-review"' in analysis.text
        assert 'id="workflow-panel"' in analysis.text
        assert 'id="workflow-reviewer-table"' in analysis.text
        assert 'id="duration-projection-panel"' in analysis.text
        assert 'id="duration-projection-seed-count"' in analysis.text
        assert "/web-static/analysis_logic.js?v=" in analysis.text
        assert 'id="workspace"' not in analysis.text
        assert "Grup de resultats" not in analysis.text
        segment_script = client.get("/web-static/segment.js")
        analysis_script = client.get("/web-static/analysis.js")
        web_styles = client.get("/web-static/web.css")
        assert segment_script.status_code == 200
        assert "revisió independent" in client.get('/web-static/panels/run-options.js').text
        assert "function modelVocabularyOverride(model)" not in segment_script.text
        assert "data-vocabulary-override" not in segment_script.text
        assert "modelInputDescription" in client.get('/web-static/panels/model-controls.js').text
        assert 'id="launch-actor"' in segment.text
        assert "isReadOnlyExecution" in segment_script.text
        assert "executionEstimatePresentation" in segment_script.text
        assert "./panels/dom.js" in segment_script.text
        assert 'log.setAttribute("aria-expanded"' in client.get('/web-static/panels/execution-result.js').text
        assert analysis_script.status_code == 200
        assert "activeWorkspace" in analysis_script.text
        assert 'window.SalabretFlow.open()' in analysis_script.text
        assert client.get('/api/control/workflow?project=configured').json()['analysis'] is True
        assert "workspaceSelect" not in analysis_script.text
        tables = client.get('/web-static/statistics/evidence-tables.js').text
        widgets = client.get('/web-static/statistics/widgets.js').text
        duration_panel = client.get('/web-static/statistics/duration.js').text
        workflow_panel = client.get('/web-static/statistics/review-workflow.js').text
        assert all(label in tables for label in ('Confiança alta', 'Confiança mitjana', 'Confiança baixa'))
        assert "function renderConsensus(consensus)" in client.get('/web-static/statistics/consensus.js').text
        assert "Copia el valor complet" in widgets
        assert 'const units = ["B", "KiB", "MiB", "GiB", "TiB"]' in widgets
        assert "function renderWorkflow(workflow)" in workflow_panel
        assert "function renderDurationProjection(projection)" in duration_panel
        assert "T(n) = n × D / N" in duration_panel
        assert "./panels/dom.js" in analysis_script.text
        assert "(workflow.reviewers || []).forEach" in workflow_panel
        assert "showResourceDetails(kind)" in segment_script.text
        assert "function updateExecutionPlanSummary()" in segment_script.text
        assert 'new URLSearchParams(window.location.search).get("project")' in segment_script.text
        assert "ui.seedSelectionDialog.showModal()" in segment_script.text
        assert "Configuració desada al projecte" not in segment_script.text
        assert 'querySelectorAll(".context-layer").forEach' not in segment_script.text
        segment_logic = client.get("/web-static/segment_logic.js")
        assert segment_logic.status_code == 200
        assert '["point", "multipoint"]' in segment_logic.text
        assert "Oculta el registre d’execució" in segment_logic.text
        assert "Durada total no disponible" in segment_logic.text
        assert "Pressupost màxim de pauses WFS" in segment_logic.text
        assert web_styles.status_code == 200
        assert ".model-config-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr))" in web_styles.text
        assert ".execution-model-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr))" in web_styles.text
        assert ".model-config-grid, .execution-model-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }" in web_styles.text
        assert "@media (max-width: 850px)" in web_styles.text
        assert ".suite-project-selector { min-width: 0; width: 100%; flex: 0 0 auto;" in web_styles.text
        assert "@media (prefers-reduced-motion: reduce)" in web_styles.text
        assert client.get("/static/app.js").status_code == 200
        roots = client.get("/api/control/spatial/roots").json()
        assert roots["roots"] == [{"id": "inputs", "label": "Input data"}]
        assert {item["name"] for item in roots["formats"]} == {
            "GeoPackage",
            "GeoJSON",
        }
        assert [
            project["slug"]
            for project in client.get("/api/control/projects").json()
        ] == ["configured"]
        model_catalog = client.get("/api/control/models").json()
        assert {model["name"] for model in model_catalog} == {
            "solarseg",
            "agademer",
            "deeppvmapper",
            "groundingdino",
            "owlv2",
            "yoloworld",
            "omdet",
        }
        assert all("validator" not in model["roles"] for model in model_catalog)
        assert all(
            "validator_score_threshold" not in model["configurable_parameters"]
            for model in model_catalog
        )
        preprocessing = {
            model["name"]: model["input_preprocessing"] for model in model_catalog
        }
        assert preprocessing["solarseg"]["size_parameter"] == "image_size_px"
        assert preprocessing["owlv2"]["size_px"] == 960
        control_catalog = client.get("/api/control/catalog").json()
        assert control_catalog["models"] == model_catalog
        assert 'resource_catalogs' not in control_catalog
        assert control_catalog["projects"][0]["slug"] == "configured"
        execution = control_catalog["projects"][0]["execution"]
        assert execution["state"] == "reviewable"
        assert execution["workspace_id"]
        assert execution["review_url"].startswith("/review?project=configured")
        assert len(control_catalog["external_workspaces"]) == 1
        external_id = control_catalog["external_workspaces"][0]["workspace_id"]
        external_flow = client.get("/api/control/workflow", params={"workspace": external_id}).json()
        assert external_flow["segment_url"].startswith("/segment?")
        recorded = client.get(external_flow["segment_url"])
        assert recorded.status_code == 200
        assert "Només lectura" in recorded.text
        assert "El paquet no inclou les metadades de l’eixida" in recorded.text
        assert 'id="execute-project"' not in recorded.text and 'id="project-form"' not in recorded.text
        assert client.get(f'/api/control/workspaces/{external_id}/pending').json() == {'pending': 0}
        assert client.get(f'/api/control/workspaces/{external_id}/statistics').status_code == 409
        external_review.import_items(
            "masks", [ImportItem("first", box(1, 41, 1.01, 41.01))], source_crs="EPSG:4326",
        )
        external_review.accept("masks", "first", expected_version=1)
        statistics = client.get(
            f"/api/control/workspaces/{external_id}/statistics"
        )

    assert statistics.status_code == 200
    assert statistics.json()["summary"]["accepted"] == 1
    assert statistics.json()["review_workflow"] is None


def test_spatial_api_browses_and_inspects_only_configured_roots(
    tmp_path: Path,
) -> None:
    """The server reveals vector headers without exposing arbitrary paths."""
    config = _web_config(tmp_path)
    source_path = config.input_roots[0].path / "municipalities.gpkg"
    with fiona.open(
        source_path,
        "w",
        driver="GPKG",
        layer="municipalities",
        schema={
            "geometry": "MultiPoint",
            "properties": {"municipality": "str", "population": "int"},
        },
        crs="EPSG:25831",
    ) as sink:
        sink.write(
            {
                "geometry": mapping(MultiPoint([(1, 2)])),
                "properties": {"municipality": "Vila-seca", "population": 1},
            }
        )
    (config.input_roots[0].path / "notes.txt").write_text("hidden", encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    (config.input_roots[0].path / "linked").symlink_to(
        outside,
        target_is_directory=True,
    )

    with TestClient(create_web_app(config)) as client:
        listing = client.get(
            "/api/control/spatial/entries",
            params={"root_id": "inputs"},
        )
        inspection = client.post(
            "/api/control/spatial/inspect",
            json={"root_id": "inputs", "path": "municipalities.gpkg"},
        )
        escaped = client.get(
            "/api/control/spatial/entries",
            params={"root_id": "inputs", "path": "../"},
        )
        symlinked = client.get(
            "/api/control/spatial/entries",
            params={"root_id": "inputs", "path": "linked"},
        )

    assert listing.status_code == 200
    assert [entry["name"] for entry in listing.json()["entries"]] == [
        "municipalities.gpkg"
    ]
    assert inspection.status_code == 200
    assert inspection.json()["layers"] == [
        {
            "name": "municipalities",
            "driver": "GPKG",
            "geometry": "MultiPoint",
            "feature_count": 1,
            "bounds": [1, 2, 1, 2],
            "crs": "EPSG:25831",
            "fields": [
                {"name": "municipality", "type": "str"},
                {"name": "population", "type": "int"},
            ],
        }
    ]
    assert escaped.status_code == 422
    assert symlinked.status_code == 422


@pytest.mark.parametrize(
    ("suffix", "driver"),
    [
        (".geojson", "GeoJSON"),
        (".shp", "ESRI Shapefile"),
        (".gml", "GML"),
    ],
)
def test_spatial_api_derives_crs_from_common_vector_formats(
    tmp_path: Path,
    suffix: str,
    driver: str,
) -> None:
    """Header inspection exposes geometry and CRS independently of format."""
    config = _web_config(tmp_path)
    source_path = config.input_roots[0].path / f"seeds{suffix}"
    with fiona.open(
        source_path,
        "w",
        driver=driver,
        schema={"geometry": "Point", "properties": {"seed_id": "int"}},
        crs="EPSG:25831",
    ) as sink:
        sink.write(
            {
                "geometry": mapping(Point(350000, 4550000)),
                "properties": {"seed_id": 1},
            }
        )

    with TestClient(create_web_app(config)) as client:
        response = client.post(
            "/api/control/spatial/inspect",
            json={"root_id": "inputs", "path": source_path.name},
        )

    if suffix in ('.shp', '.gml'):
        assert response.status_code == 422
        return
    assert response.status_code == 200
    assert response.json()["layers"][0]["geometry"] == "Point"
    assert response.json()["layers"][0]["crs"] == "EPSG:25831"


def test_spatial_api_lists_each_geometric_layer_and_its_crs(tmp_path: Path) -> None:
    """A GeoPackage exposes every layer independently for the UI selector."""
    config = _web_config(tmp_path)
    source_path = config.input_roots[0].path / "mixed.gpkg"
    with fiona.open(
        source_path,
        "w",
        driver="GPKG",
        layer="seeds",
        schema={"geometry": "Point", "properties": {"seed_id": "int"}},
        crs="EPSG:25831",
    ) as sink:
        sink.write(
            {
                "geometry": mapping(Point(350000, 4550000)),
                "properties": {"seed_id": 1},
            }
        )
    with fiona.open(
        source_path,
        "w",
        driver="GPKG",
        layer="reference",
        schema={"geometry": "Point", "properties": {"name": "str"}},
        crs="EPSG:4326",
    ) as sink:
        sink.write(
            {
                "geometry": mapping(Point(1, 41)),
                "properties": {"name": "reference"},
            }
        )

    with TestClient(create_web_app(config)) as client:
        response = client.post(
            "/api/control/spatial/inspect",
            json={"root_id": "inputs", "path": source_path.name},
        )

    assert response.status_code == 200
    assert {
        layer["name"]: (layer["geometry"], layer["crs"])
        for layer in response.json()["layers"]
    } == {
        "seeds": ("Point", "EPSG:25831"),
        "reference": ("Point", "EPSG:4326"),
    }


def test_run_spec_uses_saved_project_configuration(
    tmp_path: Path,
) -> None:
    """Execution controls come from project.yaml rather than transient payloads."""
    context = initialize_project("configured", projects_root=tmp_path / "projects")
    context = context.with_overrides(
        {
            "selection": {
                "count": None,
                "source_fids": [7, 9],
                "filters": {"municipality": "Test"},
                "strategy": "random",
                "random_seed": 42,
            },
            "pipeline": {"models": ["solarseg", "owlv2"]},
            "run": {"device": "cuda", "visual_limit": 7},
        }
    )

    spec = _run_spec(
        context,
        {
            "count": 1,
            "models": ["groundingdino"],
            "operators": ["first reviewer", "second reviewer"],
            "overwrite": True,
        },
    )

    assert spec.count is None
    assert spec.source_fids == (7, 9)
    assert dict(spec.source_filters) == {"municipality": "Test"}
    assert spec.selection_strategy == "random"
    assert spec.random_seed == 42
    assert spec.model_names == ("solarseg", "owlv2")
    assert spec.device == "cuda"
    assert spec.visual_limit == 7
    assert spec.operators == ("first reviewer", "second reviewer")
    assert spec.overwrite is False

    legacy = _run_spec(context, {"operator": "legacy reviewer"})
    assert legacy.operators == ("legacy reviewer",)


def test_job_api_persists_and_returns_canonical_operator_lists(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """Launch requests, job snapshots, and responses expose every operator."""
    config = _web_config(tmp_path)
    _job_project(config)
    monkeypatch.setattr(
        "salabret_web.app.preflight_project",
        lambda *_args: {"ready": True, "checks": []},
    )
    app = create_web_app(config)
    monkeypatch.setattr(
        app.state.job_runner,
        "launch",
        lambda job: app.state.job_store.mark_running(job.job_id, 123),
    )

    with TestClient(app) as client:
        assert client.post('/api/control/jobs', json={'project_slug':'configured'}).status_code == 422
        response = client.post(
            "/api/control/jobs",
            json={
                "project_slug": "configured",
                "operators": ["first operator", "second operator"],
            },
        )
        listed = client.get(
            "/api/control/jobs", params={"project_slug": "configured"}
        ).json()

    assert response.status_code == 202
    assert response.json()["operators"] == ["first operator", "second operator"]
    assert response.json()["request"]["operators"] == [
        "first operator",
        "second operator",
    ]
    assert "operator" not in response.json()
    assert listed == [response.json()]


def test_run_spec_does_not_apply_transient_source_filters(tmp_path: Path) -> None:
    """Filters must be edited and saved before execution."""
    context = initialize_project("configured", projects_root=tmp_path / "projects")
    context = context.with_overrides(
        {"selection": {"filters": {"municipality": "Vila-seca"}}}
    )

    inherited = _run_spec(context, {})
    attempted_override = _run_spec(context, {"source_filters": {}})

    assert dict(inherited.source_filters) == {"municipality": "Vila-seca"}
    assert dict(attempted_override.source_filters) == {"municipality": "Vila-seca"}


def test_job_api_has_no_result_replacement_path(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """Neither a normal request nor a legacy overwrite flag can replace a run."""
    config = _web_config(tmp_path)
    context = initialize_project("configured", projects_root=config.projects_root)
    context.layout.dist_dir.mkdir(exist_ok=True)
    (context.layout.dist_dir / "run.yaml").write_text(
        "run:\n  completed_at: '2026-08-31T12:00:00+00:00'\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "salabret_web.app.preflight_project",
        lambda *_args: {"ready": True, "checks": []},
    )
    app = create_web_app(config)
    monkeypatch.setattr(
        app.state.job_runner,
        "launch",
        lambda job: app.state.job_store.mark_running(job.job_id, 123),
    )

    with TestClient(app) as client:
        refused = client.post(
            "/api/control/jobs",
            json={"project_slug": "configured", "overwrite": False},
        )
        legacy_overwrite = client.post(
            "/api/control/jobs",
            json={"project_slug": "configured", "overwrite": True},
        )

    assert refused.status_code == 409
    assert legacy_overwrite.status_code == 409
    assert "immutable" in refused.json()["detail"]
    assert "immutable" in legacy_overwrite.json()["detail"]


@pytest.mark.parametrize(
    "manifest_content",
    [
        "run:\n  started_at: '2026-08-31T12:00:00+00:00'\n",
        "run: [broken\n",
    ],
    ids=["incomplete", "invalid"],
)
def test_job_api_launches_recoverable_project_runs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    manifest_content: str,
) -> None:
    """Interrupted artifacts can be replaced when relaunching the same project."""
    config = _web_config(tmp_path)
    context = _job_project(config)
    (context.layout.dist_dir / "review.gpkg").write_bytes(b"partial workspace")
    (context.layout.dist_dir / "run.yaml").write_text(
        manifest_content,
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "salabret_web.app.preflight_project",
        lambda *_args: {"ready": True, "checks": []},
    )
    app = create_web_app(config)
    monkeypatch.setattr(
        app.state.job_runner,
        "launch",
        lambda job: app.state.job_store.mark_running(job.job_id, 123),
    )

    with TestClient(app) as client:
        response = client.post(
            "/api/control/jobs",
            json={"project_slug": "configured", "operators": ["Ada"]},
        )

    assert response.status_code == 202
    assert response.json()["state"] == "running"


def test_terminal_runs_block_mutation_and_deletion_but_allow_clone(
    tmp_path: Path,
) -> None:
    """Completed, prepared, reviewable, and stale runs are immutable."""
    config = _web_config(tmp_path)
    contexts = {}
    for state in ("completed", "prepared", "reviewable", "stale"):
        context = initialize_project(state, projects_root=config.projects_root)
        contexts[state] = context
        recorded_hash = (
            "outdated-configuration"
            if state == "stale"
            else context.config_sha256
        )
        (context.layout.dist_dir / "run.yaml").write_text(
            yaml.safe_dump(
                {
                        "run": {
                            "completed_at": "2026-08-31T12:00:00+00:00",
                            "project_config_sha256": recorded_hash,
                            "prepare_only": state == "prepared",
                    }
                }
            ),
            encoding="utf-8",
        )
        if state == "reviewable":
            ReviewService(
                GeoPackageReviewRepository(context.layout.dist_dir / "review.gpkg")
            ).create_collection(
                "Masks",
                collection_id="masks",
                working_crs="EPSG:4326",
            )

    app = create_web_app(config)
    with TestClient(app) as client:
        for state in contexts:
            responses = [
                client.put(f"/api/control/projects/{state}", json={}),
                client.post(f"/api/control/projects/{state}/preflight", json={}),
                client.post(
                    f"/api/control/projects/{state}/preflight-draft",
                    json={},
                ),
                client.post(
                    "/api/control/jobs",
                    json={"project_slug": state, "overwrite": True},
                ),
            ]
            assert {response.status_code for response in responses} == {409}
            assert all(
                "immutable" in response.json()["detail"]
                for response in responses
            )

        cloned = client.post(
            "/api/control/projects/completed/clone",
            json={
                "slug": "completed-copy",
                "name": "Completed copy",
                "description": "Independent execution",
            },
        )
        deleted = client.request(
            "DELETE",
            "/api/control/projects/stale",
            json={"confirmation": "stale"},
        )

    assert cloned.status_code == 201
    assert cloned.json()["slug"] == "completed-copy"
    assert deleted.status_code == 409
    assert contexts["stale"].root.exists()


def test_delete_api_requires_exact_slug_and_no_active_execution(
    tmp_path: Path,
) -> None:
    """The destructive endpoint validates identity and active project work."""
    config = _web_config(tmp_path)
    context = initialize_project("configured", projects_root=config.projects_root)
    app = create_web_app(config)

    with TestClient(app) as client:
        mismatch = client.request(
            "DELETE",
            "/api/control/projects/configured",
            json={"confirmation": "other"},
        )
        job = app.state.job_store.create_job("configured", "configured", "cpu", {})
        active = client.request(
            "DELETE",
            "/api/control/projects/configured",
            json={"confirmation": "configured"},
        )
        app.state.job_store.finish(job.job_id, "cancelled")
        deleted = client.request(
            "DELETE",
            "/api/control/projects/configured",
            json={"confirmation": "configured"},
        )

    assert mismatch.status_code == 422
    assert active.status_code == 409
    assert deleted.status_code == 204
    assert not context.root.exists()


def test_delete_preserves_even_a_project_test_result(tmp_path: Path) -> None:
    """The delete API must not rely on the current catalog badge or a production manifest."""
    config = _web_config(tmp_path)
    context = initialize_project('pilot', projects_root=config.projects_root)
    results = context.configured_path('test_output_dir') / 'first-five'
    results.mkdir(parents=True, exist_ok=True)
    workspace = results / 'review.gpkg'
    ReviewService(GeoPackageReviewRepository(workspace)).create_collection('Masks', collection_id='masks', working_crs='EPSG:25831')
    with TestClient(create_web_app(config)) as client:
        assert client.get('/api/control/projects/pilot').json()['has_results']
        assert client.request('DELETE', '/api/control/projects/pilot', json={'confirmation':'pilot'}).status_code == 409
    assert workspace.is_file()


def test_remote_project_can_be_opened_but_not_launched(tmp_path: Path) -> None:
    """Legacy projects are inspectable; the interactive launch path never acquires WMS."""
    config = _web_config(tmp_path)
    initialize_project('legacy', projects_root=config.projects_root, imagery_source='wms')
    with TestClient(create_web_app(config)) as client:
        assert client.get('/api/control/projects/legacy').status_code == 200
        assert client.post('/api/control/projects/legacy/preflight', json={}).status_code == 422
        assert client.post('/api/control/jobs', json={'project_slug':'legacy'}).status_code == 422
        assert client.get('/api/control/jobs').json() == []


def test_web_serve_uses_yaml_host_and_port(tmp_path: Path, monkeypatch) -> None:
    """The CLI starts uvicorn with the resolved workbench configuration."""
    config_path = tmp_path / "web.yaml"
    config_path.write_text(
        yaml.safe_dump(
            {
                "schema_version": 1,
                "server": {"host": "0.0.0.0", "port": 8765},
                "storage": {
                    "projects_root": "projects",
                    "review_roots": ["reviews"],
                    "jobs_database": "state/jobs.sqlite",
                    "logs_dir": "state/logs",
                },
                "workers": {"max_parallel_runs": 1},
            }
        ),
        encoding="utf-8",
    )
    captured: dict[str, object] = {}

    def fake_run(application, *, host: str, port: int) -> None:
        captured.update(application=application, host=host, port=port)

    monkeypatch.setattr("uvicorn.run", fake_run)
    result = CliRunner().invoke(
        cli,
        ["web", "serve", "--config", str(config_path)],
    )

    assert result.exit_code == 0, result.output
    assert captured["host"] == "0.0.0.0"
    assert captured["port"] == 8765
    assert captured["application"].state.web_config.projects_root == (
        tmp_path / "projects"
    ).resolve()
