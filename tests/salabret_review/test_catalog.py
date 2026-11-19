"""Tests for portable multi-workspace review discovery."""

from __future__ import annotations

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from time import sleep

import pytest
from shapely.geometry import box

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient

import salabret_review.catalog as catalog_module
from salabret_review import (
    GeoPackageReviewRepository,
    ImportItem,
    ReviewService,
    WorkspaceCatalog,
    create_catalog_app,
)


def _create_workspace(
    path: Path,
    *,
    project_name: str | None = None,
    run_id: str | None = None,
    include_proposals: bool = False,
) -> None:
    repository = GeoPackageReviewRepository(path)
    service = ReviewService(repository)
    service.create_collection(
        "Masks",
        collection_id="masks",
        working_crs="EPSG:4326",
    )
    if include_proposals:
        service.create_collection(
            "Proposals",
            collection_id="proposals",
            working_crs="EPSG:4326",
            purpose="proposal_triage",
        )
    service.import_items(
        "masks",
        [
            ImportItem(
                item_id="shared-item",
                geometry=box(1, 41, 1.01, 41.01),
                properties={},
                source_id="shared-item",
            )
        ],
        source_crs="EPSG:4326",
    )
    if project_name is None and run_id is None:
        return
    with sqlite3.connect(path) as connection:
        connection.execute(
            "CREATE TABLE run_metadata (section TEXT PRIMARY KEY, value_json TEXT)"
        )
        connection.executemany(
            "INSERT INTO run_metadata (section, value_json) VALUES (?, ?)",
            [
                (
                    "project",
                    json.dumps({"slug": "portable", "name": project_name}),
                ),
                (
                    "run",
                    json.dumps(
                        {
                            "run_id": run_id,
                            "run_kind": "project_test",
                            "created_at": "2026-08-24T10:00:00+00:00",
                        }
                    ),
                ),
            ],
        )


def test_catalog_discovers_valid_packages_without_mutating_other_gpkgs(
    tmp_path: Path,
) -> None:
    """Discovery follows review schema, not repository or YAML structure."""
    first = tmp_path / "projects" / "alpha" / "dist" / "full" / "review.gpkg"
    second = tmp_path / "sandbox" / "shared-package" / "review.gpkg"
    first.parent.mkdir(parents=True)
    second.parent.mkdir(parents=True)
    _create_workspace(
        first,
        project_name="Alpha roofs",
        run_id="full",
        include_proposals=True,
    )
    _create_workspace(second)
    with sqlite3.connect(second) as connection:
        connection.execute("CREATE TABLE run_metadata (legacy_value TEXT)")
    unrelated = tmp_path / "sandbox" / "source.gpkg"
    with sqlite3.connect(unrelated) as connection:
        connection.execute("CREATE TABLE source_data (id INTEGER)")

    catalog = WorkspaceCatalog((tmp_path,))
    workspaces = catalog.list_workspaces()

    assert [item.label for item in workspaces] == [
        "Alpha roofs · full",
        "shared-package",
    ]
    assert workspaces[0].collection_count == 2
    assert workspaces[0].mask_collection_count == 1
    assert all("path" not in item.as_dict() for item in workspaces)
    with sqlite3.connect(unrelated) as connection:
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
    assert tables == {"source_data"}

    added = tmp_path / "sandbox" / "added-later" / "review.gpkg"
    added.parent.mkdir()
    _create_workspace(added)
    assert len(catalog.list_workspaces()) == 3


def test_catalog_opens_each_workspace_once_under_concurrent_requests(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Concurrent first reads must share one initialized repository handle."""
    workspace = tmp_path / "review.gpkg"
    _create_workspace(workspace)
    catalog = WorkspaceCatalog((tmp_path,))
    workspace_id = catalog.list_workspaces(refresh=False)[0].workspace_id
    callers_ready = Barrier(2)
    repository_calls = 0

    def slow_repository(*_args: object, **_kwargs: object) -> object:
        nonlocal repository_calls
        repository_calls += 1
        sleep(0.05)
        return object()

    monkeypatch.setattr(
        catalog_module,
        "GeoPackageReviewRepository",
        slow_repository,
    )

    def open_workspace() -> object:
        callers_ready.wait()
        return catalog.open(workspace_id)

    with ThreadPoolExecutor(max_workers=2) as executor:
        handles = list(executor.map(lambda _index: open_workspace(), range(2)))

    assert repository_calls == 1
    assert handles[0] is handles[1]


def test_catalog_api_scopes_identical_collection_and_item_ids(
    tmp_path: Path,
) -> None:
    """Selecting a package isolates reads and audited mutations by workspace."""
    first = tmp_path / "first" / "review.gpkg"
    second = tmp_path / "second" / "review.gpkg"
    first.parent.mkdir()
    second.parent.mkdir()
    _create_workspace(first)
    _create_workspace(second)
    app = create_catalog_app((tmp_path,))

    try:
        with TestClient(app) as client:
            descriptors = client.get("/api/workspaces").json()
            by_package = {
                item["package_name"]: item["workspace_id"]
                for item in descriptors
            }
            first_id = by_package["first"]
            second_id = by_package["second"]
            first_prefix = f"/api/workspaces/{first_id}"
            second_prefix = f"/api/workspaces/{second_id}"

            descriptor = client.get(first_prefix)
            assert descriptor.status_code == 200
            assert "path" not in descriptor.json()
            assert client.get(f"{first_prefix}/collections").status_code == 200
            accepted = client.post(
                f"{first_prefix}/collections/masks/items/shared-item/accept",
                json={"version": 1},
            )
            assert accepted.status_code == 200
            untouched = client.get(
                f"{second_prefix}/collections/masks/items/shared-item"
            )
            assert untouched.status_code == 200
            assert untouched.json()["properties"]["_review_state"] == "pending"
            assert client.get("/api/collections").status_code == 409
            assert client.get(
                "/api/workspaces/not-a-workspace/collections"
            ).status_code == 404
    except TypeError as error:
        pytest.skip(f"Incompatible optional FastAPI/httpx versions: {error}")
