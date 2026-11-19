"""Versionable source catalogs used by the project workbench."""

from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Any, Mapping
from uuid import uuid4

import yaml


RESOURCE_KINDS = ("seed_sources", "imagery_sources", "context_sources")
_ALLOWED_CONFIG_FIELDS = {
    "seed_sources": {
        "source_path",
        "source_layer",
        "source_crs",
    },
    "imagery_sources": {
        "imagery_type",
        "imagery_name",
        "imagery_crs",
        "imagery_provider",
        "imagery_product",
        "imagery_year",
        "imagery_attribution",
        "imagery_license",
        "resolution_m",
        "context_size_m",
        "minimum_coverage",
        "wms_url",
        "wms_layer",
        "wms_version",
        "imagery_folders",
    },
    "context_sources": {
        "context_source_type",
        "context_name",
        "context_buffer_m",
        "context_spatial_predicate",
        "context_path",
        "context_service_url",
        "context_layer",
        "context_id_attribute",
        "context_filter",
        "context_margin_m",
        "context_attribution",
        "context_license",
    },
}


def _slug(value: object, name: str) -> str:
    text = str(value or "").strip()
    if not text or any(
        character not in "abcdefghijklmnopqrstuvwxyz0123456789-"
        for character in text
    ):
        raise ValueError(f"{name} must be a lowercase slug")
    return text


def _plain_value(value: object, name: str) -> object:
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    if isinstance(value, list):
        return [_plain_value(item, name) for item in value]
    raise ValueError(f"{name} must contain only scalar values or lists")


class ResourceCatalogStore:
    """Load and atomically append to administrator-approved YAML catalogs."""

    def __init__(self, paths: Mapping[str, Path]) -> None:
        unknown = set(paths).difference(RESOURCE_KINDS)
        if unknown:
            raise ValueError(f"Unsupported resource catalog: {sorted(unknown)[0]}")
        self._paths = {kind: Path(path).resolve() for kind, path in paths.items()}
        self._lock = threading.Lock()

    def catalogs(self) -> dict[str, list[dict[str, object]]]:
        """Return every configured catalog in stable file order."""
        return {
            kind: [
                {**resource, "catalog_file": self._paths[kind].name}
                for resource in self.resources(kind)
            ]
            if kind in self._paths
            else []
            for kind in RESOURCE_KINDS
        }

    def resources(self, kind: str) -> list[dict[str, object]]:
        """Return validated resources from one configured catalog."""
        path = self._path(kind)
        if not path.exists():
            return []
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"Resource catalog must be a regular file: {path.name}")
        with path.open(encoding="utf-8") as stream:
            raw = yaml.safe_load(stream) or {}
        if not isinstance(raw, Mapping) or raw.get("schema_version") != 1:
            raise ValueError(f"Invalid resource catalog schema: {path.name}")
        if raw.get("kind") != kind:
            raise ValueError(f"Unexpected resource catalog kind: {path.name}")
        entries = raw.get("resources", [])
        if not isinstance(entries, list):
            raise ValueError(f"Resource catalog entries must be a list: {path.name}")
        resources = [self._validate_entry(kind, entry) for entry in entries]
        identifiers = [str(entry["id"]) for entry in resources]
        if len(identifiers) != len(set(identifiers)):
            raise ValueError(f"Duplicate resource IDs in {path.name}")
        if sum(bool(entry.get("default")) for entry in resources) > 1:
            raise ValueError(f"Resource catalog has multiple defaults: {path.name}")
        return resources

    def add(self, kind: str, payload: Mapping[str, Any]) -> dict[str, object]:
        """Append one validated resource and atomically replace its YAML file."""
        with self._lock:
            resources = self.resources(kind)
            resource = self._validate_entry(kind, payload)
            if any(entry["id"] == resource["id"] for entry in resources):
                raise FileExistsError(f"Resource already exists: {resource['id']}")
            if resource.get("default"):
                resources = [{**entry, "default": False} for entry in resources]
            resources.append(resource)
            path = self._path(kind)
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.exists() and path.is_symlink():
                raise ValueError(f"Resource catalog cannot be a symlink: {path.name}")
            document = {
                "schema_version": 1,
                "kind": kind,
                "resources": resources,
            }
            temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
            try:
                with temporary.open("x", encoding="utf-8") as stream:
                    yaml.safe_dump(
                        document,
                        stream,
                        sort_keys=False,
                        allow_unicode=True,
                    )
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, path)
            finally:
                temporary.unlink(missing_ok=True)
            return {**resource, "catalog_file": path.name}

    def _path(self, kind: str) -> Path:
        if kind not in RESOURCE_KINDS or kind not in self._paths:
            raise KeyError(f"Resource catalog is not configured: {kind}")
        return self._paths[kind]

    @staticmethod
    def _validate_entry(
        kind: str,
        value: object,
    ) -> dict[str, object]:
        if not isinstance(value, Mapping):
            raise ValueError("Resource entry must be an object")
        identifier = _slug(value.get("id"), "Resource id")
        label = str(value.get("label", "")).strip()
        if not label:
            raise ValueError("Resource label is required")
        description = str(value.get("description", "")).strip()
        raw_config = value.get("config")
        if not isinstance(raw_config, Mapping) or not raw_config:
            raise ValueError("Resource config must be a non-empty object")
        unknown = set(raw_config).difference(_ALLOWED_CONFIG_FIELDS[kind])
        if unknown:
            raise ValueError(
                f"Unsupported {kind} resource field: {sorted(unknown)[0]}"
            )
        config = {
            str(key): _plain_value(item, f"Resource config field {key}")
            for key, item in raw_config.items()
        }
        return {
            "id": identifier,
            "label": label,
            "description": description,
            "default": bool(value.get("default", False)),
            "config": config,
        }
