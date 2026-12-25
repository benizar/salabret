"""Read-only discovery and lazy access for portable review workspaces."""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from .repository import (
    GeoPackageReviewRepository,
    ItemNotFoundError,
    ReviewRepositoryError,
)
from .service import ReviewService


_REQUIRED_TABLES = {
    "gr_collections",
    "gr_items",
    "gr_item_versions",
    "gr_audit_events",
}


@dataclass(frozen=True)
class WorkspaceDescriptor:
    """Public metadata for one discovered review GeoPackage."""

    workspace_id: str
    label: str
    package_name: str
    project_slug: str | None
    project_name: str | None
    run_id: str | None
    run_kind: str | None
    created_at: str | None
    collection_count: int
    mask_collection_count: int

    def as_dict(self) -> dict[str, Any]:
        """Return the descriptor without exposing its filesystem path."""
        return {
            "workspace_id": self.workspace_id,
            "label": self.label,
            "package_name": self.package_name,
            "project_slug": self.project_slug,
            "project_name": self.project_name,
            "run_id": self.run_id,
            "run_kind": self.run_kind,
            "created_at": self.created_at,
            "collection_count": self.collection_count,
            "mask_collection_count": self.mask_collection_count,
        }


@dataclass(frozen=True)
class WorkspaceHandle:
    """Live repository and service pair for one approved workspace."""

    descriptor: WorkspaceDescriptor
    path: Path
    repository: GeoPackageReviewRepository
    service: ReviewService


def _workspace_id(path: Path) -> str:
    digest = hashlib.sha256(str(path).encode("utf-8")).hexdigest()[:20]
    return f"workspace-{digest}"


def _read_json_mapping(value: object) -> dict[str, Any]:
    try:
        parsed = json.loads(str(value))
    except (TypeError, ValueError, json.JSONDecodeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def inspect_workspace(path: Path) -> WorkspaceDescriptor | None:
    """Inspect a GeoPackage without creating tables or derived GIS layers."""
    resolved = path.resolve()
    if not resolved.is_file() or resolved.suffix.lower() != ".gpkg":
        return None
    try:
        with sqlite3.connect(f"{resolved.as_uri()}?mode=ro", uri=True) as connection:
            connection.row_factory = sqlite3.Row
            tables = {
                str(row[0])
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
            if not _REQUIRED_TABLES.issubset(tables):
                return None
            collection_columns = {
                str(row[1])
                for row in connection.execute(
                    "PRAGMA table_info(gr_collections)"
                )
            }
            required_columns = {
                "collection_id",
                "name",
                "working_crs",
                "wms_json",
                "created_at",
            }
            if not required_columns.issubset(collection_columns):
                return None
            purpose_expression = (
                "purpose" if "purpose" in collection_columns else "'mask_output'"
            )
            collections = connection.execute(
                "SELECT collection_id, name, "
                f"{purpose_expression} AS purpose FROM gr_collections"
            ).fetchall()
            metadata: dict[str, dict[str, Any]] = {}
            if "run_metadata" in tables:
                metadata_columns = {
                    str(row[1])
                    for row in connection.execute(
                        "PRAGMA table_info(run_metadata)"
                    )
                }
                if {"section", "value_json"}.issubset(metadata_columns):
                    metadata = {
                        str(row["section"]): _read_json_mapping(
                            row["value_json"]
                        )
                        for row in connection.execute(
                            "SELECT section, value_json FROM run_metadata "
                            "WHERE section IN ('project', 'run')"
                        )
                    }
    except (OSError, sqlite3.DatabaseError):
        return None

    project = metadata.get("project", {})
    run = metadata.get("run", {})
    project_slug = str(project["slug"]) if project.get("slug") else None
    project_name = str(project["name"]) if project.get("name") else None
    run_id = str(run["run_id"]) if run.get("run_id") else None
    run_kind = str(run["run_kind"]) if run.get("run_kind") else None
    created_at = str(run["created_at"]) if run.get("created_at") else None
    package_name = resolved.parent.name if resolved.name == "review.gpkg" else resolved.stem
    if project_name and run_id:
        label = f"{project_name} · {run_id}"
    elif project_name:
        label = project_name
    elif run_id:
        label = run_id
    else:
        label = package_name
    return WorkspaceDescriptor(
        workspace_id=_workspace_id(resolved),
        label=label,
        package_name=package_name,
        project_slug=project_slug,
        project_name=project_name,
        run_id=run_id,
        run_kind=run_kind,
        created_at=created_at,
        collection_count=len(collections),
        mask_collection_count=sum(
            str(row["purpose"]) == "mask_output" for row in collections
        ),
    )


class WorkspaceCatalog:
    """Discover approved workspaces and retain activated repositories."""

    def __init__(
        self,
        roots: Iterable[Path] = (),
        *,
        fixed_paths: Iterable[Path] = (),
    ) -> None:
        self.roots = tuple(Path(root).resolve() for root in roots)
        self.fixed_paths = tuple(Path(path).resolve() for path in fixed_paths)
        self._descriptors: dict[str, WorkspaceDescriptor] = {}
        self._paths: dict[str, Path] = {}
        self._handles: dict[str, WorkspaceHandle] = {}
        self._lock = threading.RLock()
        self.refresh()

    @classmethod
    def from_repository(
        cls,
        repository: GeoPackageReviewRepository,
    ) -> WorkspaceCatalog:
        """Build a single-workspace catalog around an existing repository."""
        catalog = cls(fixed_paths=(repository.path,))
        descriptor = inspect_workspace(repository.path)
        if descriptor is None:
            raise ValueError(f"Invalid review workspace: {repository.path}")
        catalog._handles[descriptor.workspace_id] = WorkspaceHandle(
            descriptor=descriptor,
            path=repository.path.resolve(),
            repository=repository,
            service=ReviewService(repository),
        )
        return catalog

    def _candidate_paths(self) -> list[Path]:
        candidates = set(self.fixed_paths)
        for root in self.roots:
            if root.is_file():
                candidates.add(root)
                continue
            if not root.is_dir():
                continue
            for candidate in root.rglob("*.gpkg"):
                resolved = candidate.resolve()
                try:
                    resolved.relative_to(root)
                except ValueError:
                    continue
                candidates.add(resolved)
        return sorted(candidates, key=lambda path: str(path).casefold())

    def refresh(self) -> list[WorkspaceDescriptor]:
        """Rescan configured roots without mutating candidate GeoPackages."""
        descriptors: dict[str, WorkspaceDescriptor] = {}
        paths: dict[str, Path] = {}
        for path in self._candidate_paths():
            descriptor = inspect_workspace(path)
            if descriptor is None:
                continue
            descriptors[descriptor.workspace_id] = descriptor
            paths[descriptor.workspace_id] = path.resolve()
        with self._lock:
            self._descriptors = descriptors
            self._paths = paths
            self._handles = {
                workspace_id: handle
                for workspace_id, handle in self._handles.items()
                if descriptors.get(workspace_id) == handle.descriptor
                and paths.get(workspace_id) == handle.path
            }
        return self.list_workspaces(refresh=False)

    def list_workspaces(
        self,
        *,
        refresh: bool = True,
    ) -> list[WorkspaceDescriptor]:
        """List discovered workspaces in deterministic display order."""
        if refresh:
            return self.refresh()
        with self._lock:
            return sorted(
                self._descriptors.values(),
                key=lambda item: (
                    (item.project_name or item.package_name).casefold(),
                    (item.run_id or item.label).casefold(),
                    item.workspace_id,
                ),
            )

    def open(self, workspace_id: str) -> WorkspaceHandle:
        """Open one approved workspace and cache its repository/service pair."""
        with self._lock:
            existing = self._handles.get(workspace_id)
            if existing is not None:
                return existing
            path = self._paths.get(workspace_id)
            if path is None:
                self.refresh()
                path = self._paths.get(workspace_id)
            if path is None:
                raise ItemNotFoundError(f"Workspace not found: {workspace_id}")
            repository = GeoPackageReviewRepository(path, defer_layer_sync=True)
            descriptor = inspect_workspace(path)
            if descriptor is None:
                raise ItemNotFoundError(
                    f"Workspace is no longer valid: {workspace_id}"
                )
            handle = WorkspaceHandle(
                descriptor=descriptor,
                path=path,
                repository=repository,
                service=ReviewService(repository),
            )
            self._handles[workspace_id] = handle
            return handle

    def get_descriptor(self, workspace_id: str) -> WorkspaceDescriptor:
        """Return public metadata without opening the workspace for writes."""
        with self._lock:
            descriptor = self._descriptors.get(workspace_id)
        if descriptor is None:
            self.refresh()
            with self._lock:
                descriptor = self._descriptors.get(workspace_id)
        if descriptor is None:
            raise ItemNotFoundError(f"Workspace not found: {workspace_id}")
        return descriptor

    def workspace_path(self, workspace_id: str) -> Path:
        """Return an approved server-side path without opening the workspace."""
        self.get_descriptor(workspace_id)
        with self._lock:
            path = self._paths.get(workspace_id)
        if path is None:
            raise ItemNotFoundError(f"Workspace not found: {workspace_id}")
        return path

    def open_unscoped(self) -> WorkspaceHandle:
        """Resolve legacy API routes only when exactly one workspace exists."""
        workspaces = self.list_workspaces()
        if len(workspaces) != 1:
            raise ReviewRepositoryError(
                "Unscoped review API requires exactly one workspace"
            )
        return self.open(workspaces[0].workspace_id)

    def flush_open_repositories(self, *, only_pending: bool = False) -> None:
        """Flush derived GIS mirrors for every workspace opened this session."""
        with self._lock:
            handles = list(self._handles.values())
        errors: list[Exception] = []
        for handle in handles:
            try:
                repository = handle.repository
                if not only_pending or any(repository.save_status().values()):
                    repository.synchronize_review()
            except Exception as error:
                if only_pending:
                    logging.getLogger(__name__).exception("Could not autosave %s", handle.descriptor.label)
                    continue
                errors.append(error)
        if errors:
            raise errors[0]
