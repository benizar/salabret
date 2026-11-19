"""Tests for versionable workbench source catalogs."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from salabret_web.resources import ResourceCatalogStore


def test_shipped_resources_are_opt_in() -> None:
    """Territorial examples must never populate an unrelated new project."""
    catalog_root = Path(__file__).parents[2] / "res" / "catalogs"

    for name in ("seed-sources.yaml", "imagery-sources.yaml"):
        document = yaml.safe_load(
            (catalog_root / name).read_text(encoding="utf-8")
        )
        assert all(
            not resource.get("default", False)
            for resource in document["resources"]
        )


def test_resource_catalog_adds_entries_atomically(tmp_path: Path) -> None:
    """One web addition produces a reloadable, versionable YAML document."""
    path = tmp_path / "catalogs" / "context-sources.yaml"
    store = ResourceCatalogStore({"context_sources": path})

    added = store.add(
        "context_sources",
        {
            "id": "municipalities",
            "label": "Municipalities",
            "description": "Administrative limits",
            "default": True,
            "config": {
                "context_source_type": "wfs",
                "context_name": "Municipalities",
                "context_service_url": "https://example.test/wfs",
                "context_layer": "admin:municipality",
                "context_spatial_predicate": "intersects",
            },
        },
    )

    assert added["catalog_file"] == "context-sources.yaml"
    assert store.resources("context_sources")[0]["id"] == "municipalities"
    assert store.catalogs()["context_sources"][0]["catalog_file"] == (
        "context-sources.yaml"
    )
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert document["schema_version"] == 1
    assert document["kind"] == "context_sources"
    assert document["resources"][0]["default"] is True
    assert not list(path.parent.glob(".*.tmp"))

    with pytest.raises(FileExistsError, match="already exists"):
        store.add("context_sources", document["resources"][0])


def test_resource_catalog_rejects_unknown_fields_and_symlinks(
    tmp_path: Path,
) -> None:
    """Users cannot expand the write contract or redirect a configured file."""
    path = tmp_path / "seed-sources.yaml"
    store = ResourceCatalogStore({"seed_sources": path})

    with pytest.raises(ValueError, match="Unsupported.*field"):
        store.add(
            "seed_sources",
            {
                "id": "unsafe",
                "label": "Unsafe",
                "config": {"source_path": "data.gpkg", "arbitrary": "value"},
            },
        )

    target = tmp_path / "target.yaml"
    target.write_text("unchanged", encoding="utf-8")
    path.symlink_to(target)
    with pytest.raises(ValueError, match="regular file|symlink"):
        store.add(
            "seed_sources",
            {
                "id": "safe",
                "label": "Safe",
                "config": {"source_path": "data.gpkg"},
            },
        )
    assert target.read_text(encoding="utf-8") == "unchanged"
