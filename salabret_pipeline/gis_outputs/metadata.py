"""Portable run metadata and canonical WMS provenance."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import uuid4
import json
import os
import sqlite3

import yaml

from ..imagery.wms import redact_url



def _review_wms_descriptor(
    review_config: dict[str, Any],
    imagery_config: dict[str, Any],
) -> dict[str, Any]:
    """Combine review WMS settings with canonical imagery provenance."""
    configured = review_config.get("wms", {})
    if not isinstance(configured, dict):
        return {}
    descriptor = dict(configured)
    if descriptor.get("url") is not None:
        descriptor["url"] = redact_url(str(descriptor["url"]))
    for key in (
        "provider",
        "product",
        "year",
        "attribution",
        "license",
        "published_at",
        "terms_url",
    ):
        if imagery_config.get(key) is not None:
            descriptor.setdefault(key, imagery_config[key])
    if descriptor.get("url") and descriptor.get("layers"):
        descriptor.setdefault("format", "image/jpeg")
        descriptor.setdefault("transparent", False)
    return json.loads(json.dumps(descriptor, default=str))


def write_run_metadata(
    gpkg_path: Path,
    manifest_path: Path,
    manifest: dict[str, Any],
) -> None:
    """Synchronize run metadata in the GeoPackage and YAML manifest."""
    temporary_path = manifest_path.with_name(
        f".{manifest_path.name}.{uuid4().hex}.tmp"
    )
    try:
        with temporary_path.open("x", encoding="utf-8") as stream:
            yaml.safe_dump(manifest, stream, sort_keys=False, allow_unicode=True)
            stream.flush()
            os.fsync(stream.fileno())
        with sqlite3.connect(gpkg_path) as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS run_metadata (
                    section TEXT PRIMARY KEY,
                    value_json TEXT NOT NULL
                )
                """
            )
            connection.execute("DELETE FROM run_metadata")
            connection.executemany(
                "INSERT INTO run_metadata (section, value_json) VALUES (?, ?)",
                [
                    (
                        str(section),
                        json.dumps(
                            value,
                            sort_keys=True,
                            ensure_ascii=False,
                            default=str,
                        ),
                    )
                    for section, value in manifest.items()
                ],
            )
            connection.execute(
                """
                INSERT OR REPLACE INTO gpkg_contents (
                    table_name, data_type, identifier, description,
                    last_change, srs_id
                ) VALUES (
                    'run_metadata', 'attributes', 'run_metadata',
                    'Pipeline configuration, model revisions, parameters, and counts',
                    strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), NULL
                )
                """
            )
        temporary_path.replace(manifest_path)
    finally:
        temporary_path.unlink(missing_ok=True)
