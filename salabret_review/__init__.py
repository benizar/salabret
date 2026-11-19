"""Auditable GeoPackage review service and optional web application."""

from .app import create_app, create_catalog_app
from .catalog import (
    WorkspaceCatalog,
    WorkspaceDescriptor,
    inspect_workspace,
)
from .export import (
    ExportTopologyError,
    overlap_report,
    review_feature_collection,
    validate_export_topology,
    write_review_geojson,
    write_review_geopackage,
)
from .models import (
    AuditEvent,
    Collection,
    GeometryProposal,
    ImportItem,
    OverlapReport,
    ReviewAssignment,
    ReviewItem,
    ReviewOutcome,
    Reviewer,
    ReviewVersion,
    TopologyOverlap,
)
from .repository import (
    GeoPackageReviewRepository,
    ItemNotFoundError,
    ReviewRepositoryError,
    VersionConflictError,
)
from .service import ReviewService
from .workspace import (
    evidence_feature_collection,
    list_evidence_layers,
    prepare_review_workspace,
)

__all__ = [
    "AuditEvent",
    "Collection",
    "ExportTopologyError",
    "GeoPackageReviewRepository",
    "GeometryProposal",
    "ImportItem",
    "ItemNotFoundError",
    "OverlapReport",
    "ReviewAssignment",
    "ReviewItem",
    "ReviewOutcome",
    "Reviewer",
    "ReviewVersion",
    "ReviewRepositoryError",
    "ReviewService",
    "TopologyOverlap",
    "VersionConflictError",
    "WorkspaceCatalog",
    "WorkspaceDescriptor",
    "create_app",
    "create_catalog_app",
    "evidence_feature_collection",
    "list_evidence_layers",
    "inspect_workspace",
    "overlap_report",
    "prepare_review_workspace",
    "review_feature_collection",
    "validate_export_topology",
    "write_review_geojson",
    "write_review_geopackage",
]
