"""Configuration contract for the unified salabret web server."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

import yaml

from salabret_pipeline.transfer import DEFAULT_MAX_BYTES


@dataclass(frozen=True)
class InputRoot:
    """One administrator-approved directory for browsing spatial inputs."""

    root_id: str
    label: str
    path: Path


@dataclass(frozen=True)
class WebConfig:
    """Resolved server, storage, and worker settings."""

    host: str
    port: int
    projects_root: Path
    review_roots: tuple[Path, ...]
    jobs_database: Path
    logs_dir: Path
    max_parallel_runs: int
    input_roots: tuple[InputRoot, ...] = ()
    resource_catalogs: tuple[tuple[str, Path], ...] = ()
    project_transfer_max_bytes: int = DEFAULT_MAX_BYTES


def _mapping(value: object, name: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError(f"Web configuration requires a '{name}' mapping")
    return value


def _resolved(base: Path, value: object, name: str) -> Path:
    if not isinstance(value, (str, Path)) or not str(value).strip():
        raise ValueError(f"Web configuration requires {name}")
    path = Path(value)
    return path.resolve() if path.is_absolute() else (base / path).resolve()


def load_web_config(path: Path) -> WebConfig:
    """Load and validate one web-server YAML configuration."""
    config_path = Path(path).resolve()
    if not config_path.is_file():
        raise FileNotFoundError(f"Web configuration not found: {config_path}")
    with config_path.open(encoding="utf-8") as stream:
        raw = yaml.safe_load(stream) or {}
    if not isinstance(raw, Mapping) or raw.get("schema_version") != 1:
        raise ValueError("Unsupported or missing web schema_version")
    server = _mapping(raw.get("server"), "server")
    storage = _mapping(raw.get("storage"), "storage")
    workers = _mapping(raw.get("workers", {}), "workers")
    host = str(server.get("host", "127.0.0.1")).strip()
    port = int(server.get("port", 8000))
    if not host:
        raise ValueError("Web server host cannot be empty")
    if not 1 <= port <= 65535:
        raise ValueError("Web server port must be between 1 and 65535")
    roots = storage.get("review_roots", [])
    if not isinstance(roots, list) or not roots:
        raise ValueError("Web storage review_roots must be a non-empty list")
    parallel = int(workers.get("max_parallel_runs", 1))
    if parallel < 1:
        raise ValueError("Web max_parallel_runs must be at least one")
    transfer_max_bytes = int(storage.get("project_transfer_max_bytes", DEFAULT_MAX_BYTES))
    if transfer_max_bytes < 1:
        raise ValueError("Web project_transfer_max_bytes must be positive")
    base = config_path.parent
    raw_input_roots = storage.get("input_roots", [])
    if not isinstance(raw_input_roots, list):
        raise ValueError("Web storage input_roots must be a list")
    input_roots: list[InputRoot] = []
    root_ids: set[str] = set()
    for index, raw_root in enumerate(raw_input_roots, start=1):
        root = _mapping(raw_root, f"input_roots entry {index}")
        root_id = str(root.get("id", "")).strip()
        label = str(root.get("label", "")).strip()
        if not root_id or any(
            character not in "abcdefghijklmnopqrstuvwxyz0123456789-"
            for character in root_id
        ):
            raise ValueError("Web input root id must be a lowercase slug")
        if root_id in root_ids:
            raise ValueError(f"Duplicate web input root id: {root_id}")
        if not label:
            raise ValueError(f"Web input root {root_id} requires a label")
        root_path = _resolved(base, root.get("path"), f"input root {root_id}")
        if not root_path.is_dir():
            raise ValueError(f"Web input root {root_id} must be a directory")
        if root_path == Path(root_path.anchor):
            raise ValueError("Web input roots cannot expose a filesystem root")
        root_ids.add(root_id)
        input_roots.append(InputRoot(root_id, label, root_path))
    raw_catalogs = storage.get("resource_catalogs", {})
    if not isinstance(raw_catalogs, Mapping):
        raise ValueError("Web storage resource_catalogs must be a mapping")
    allowed_catalogs = {"seed_sources", "imagery_sources", "context_sources"}
    unknown_catalogs = set(raw_catalogs).difference(allowed_catalogs)
    if unknown_catalogs:
        raise ValueError(
            f"Unsupported web resource catalog: {sorted(unknown_catalogs)[0]}"
        )
    return WebConfig(
        host=host,
        port=port,
        projects_root=_resolved(base, storage.get("projects_root"), "projects_root"),
        review_roots=tuple(
            _resolved(base, value, "review_roots entry") for value in roots
        ),
        jobs_database=_resolved(
            base,
            storage.get("jobs_database"),
            "jobs_database",
        ),
        logs_dir=_resolved(base, storage.get("logs_dir"), "logs_dir"),
        max_parallel_runs=parallel,
        project_transfer_max_bytes=transfer_max_bytes,
        input_roots=tuple(input_roots),
        resource_catalogs=tuple(
            (
                kind,
                _resolved(base, raw_catalogs[kind], f"resource catalog {kind}"),
            )
            for kind in ("seed_sources", "imagery_sources", "context_sources")
            if kind in raw_catalogs
        ),
    )
