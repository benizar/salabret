"""Transactional SQLite connection, schema upgrades and row decoding."""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

from shapely import from_wkb

from ..models import (
    Collection,
    GeometryProposal,
    ReviewAssignment,
    ReviewItem,
    ReviewOutcome,
    ReviewVersion,
    Reviewer,
)


class ReviewRepositoryError(Exception):
    """Base class for repository-level review errors."""


class ItemNotFoundError(ReviewRepositoryError):
    """Raised when a collection or item does not exist."""


class VersionConflictError(ReviewRepositoryError):
    """Raised when an optimistic item version no longer matches."""

    def __init__(self, expected: int, actual: int) -> None:
        super().__init__(
            f"Version conflict: expected {expected}, current version is {actual}"
        )
        self.expected = expected
        self.actual = actual


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _gpkg_timestamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


class ReviewDatabase:
    """Transactional SQLite connection, schema upgrades and row decoding."""

    path: Path
    defer_layer_sync: bool

    @contextmanager
    def _connection(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        with self._review_sync_lock if write else nullcontext():
            connection = sqlite3.connect(self.path, timeout=30, check_same_thread=False)
            try:
                connection.row_factory = sqlite3.Row
                connection.execute("PRAGMA foreign_keys = ON")
                if write:
                    connection.execute("PRAGMA synchronous = FULL")
                    connection.execute("BEGIN IMMEDIATE")
                yield connection
                if write:
                    connection.commit()
            except Exception:
                if write:
                    connection.rollback()
                raise
            finally:
                connection.close()

    def initialize(self) -> None:
        """Create GeoPackage core tables and auditable review tables."""
        with self._connection(write=True) as connection:
            connection.execute("PRAGMA application_id = 1196444487")
            connection.execute("PRAGMA user_version = 10400")
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS gpkg_spatial_ref_sys (
                    srs_name TEXT NOT NULL,
                    srs_id INTEGER NOT NULL PRIMARY KEY,
                    organization TEXT NOT NULL,
                    organization_coordsys_id INTEGER NOT NULL,
                    definition TEXT NOT NULL,
                    description TEXT
                );
                CREATE TABLE IF NOT EXISTS gpkg_contents (
                    table_name TEXT NOT NULL PRIMARY KEY,
                    data_type TEXT NOT NULL,
                    identifier TEXT UNIQUE,
                    description TEXT DEFAULT '',
                    last_change DATETIME NOT NULL,
                    min_x DOUBLE,
                    min_y DOUBLE,
                    max_x DOUBLE,
                    max_y DOUBLE,
                    srs_id INTEGER,
                    FOREIGN KEY (srs_id) REFERENCES gpkg_spatial_ref_sys(srs_id)
                );
                CREATE TABLE IF NOT EXISTS gpkg_geometry_columns (
                    table_name TEXT NOT NULL,
                    column_name TEXT NOT NULL,
                    geometry_type_name TEXT NOT NULL,
                    srs_id INTEGER NOT NULL,
                    z TINYINT NOT NULL,
                    m TINYINT NOT NULL,
                    PRIMARY KEY (table_name, column_name),
                    FOREIGN KEY (srs_id) REFERENCES gpkg_spatial_ref_sys(srs_id),
                    FOREIGN KEY (table_name) REFERENCES gpkg_contents(table_name)
                );

                INSERT OR IGNORE INTO gpkg_spatial_ref_sys VALUES
                    ('Undefined Cartesian', -1, 'NONE', -1, 'undefined',
                     'undefined Cartesian coordinate reference system'),
                    ('Undefined Geographic', 0, 'NONE', 0, 'undefined',
                     'undefined geographic coordinate reference system'),
                    ('WGS 84 geodetic', 4326, 'EPSG', 4326,
                     'GEOGCS["WGS 84",DATUM["WGS_1984",SPHEROID["WGS 84",6378137,298.257223563]],PRIMEM["Greenwich",0],UNIT["degree",0.0174532925199433]]',
                     'longitude/latitude coordinates in decimal degrees on the WGS 84 spheroid');

                CREATE TABLE IF NOT EXISTS gr_collections (
                    collection_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    working_crs TEXT NOT NULL,
                    wms_json TEXT NOT NULL,
                    purpose TEXT NOT NULL DEFAULT 'mask_output',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS gr_schema_migrations (
                    version INTEGER PRIMARY KEY,
                    name TEXT NOT NULL,
                    applied_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS gr_review_layer_sync (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    event_id INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS gr_items (
                    collection_id TEXT NOT NULL,
                    item_id TEXT NOT NULL,
                    geometry_wkb BLOB NOT NULL,
                    properties_json TEXT NOT NULL,
                    source_id TEXT,
                    decision TEXT NOT NULL
                        CHECK (decision IN ('include', 'remove')),
                    review_state TEXT NOT NULL
                        CHECK (review_state IN ('pending', 'reviewed')),
                    removal_reason TEXT,
                    version INTEGER NOT NULL CHECK (version >= 1),
                    sort_key TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (collection_id, item_id),
                    FOREIGN KEY (collection_id)
                        REFERENCES gr_collections(collection_id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS gr_item_versions (
                    collection_id TEXT NOT NULL,
                    item_id TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    action TEXT NOT NULL,
                    geometry_wkb BLOB NOT NULL,
                    properties_json TEXT NOT NULL,
                    source_id TEXT,
                    decision TEXT NOT NULL,
                    review_state TEXT NOT NULL,
                    removal_reason TEXT,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (collection_id, item_id, version),
                    FOREIGN KEY (collection_id, item_id)
                        REFERENCES gr_items(collection_id, item_id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS gr_audit_events (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    collection_id TEXT NOT NULL,
                    item_id TEXT,
                    action TEXT NOT NULL,
                    version INTEGER,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (collection_id)
                        REFERENCES gr_collections(collection_id) ON DELETE CASCADE,
                    FOREIGN KEY (collection_id, item_id)
                        REFERENCES gr_items(collection_id, item_id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS gr_reviewers (
                    reviewer_id TEXT PRIMARY KEY,
                    display_name TEXT NOT NULL UNIQUE,
                    active INTEGER NOT NULL DEFAULT 1
                        CHECK (active IN (0, 1)),
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS gr_review_assignments (
                    assignment_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    collection_id TEXT NOT NULL,
                    item_id TEXT NOT NULL,
                    round_no INTEGER NOT NULL DEFAULT 1,
                    reviewer_id TEXT NOT NULL,
                    role TEXT NOT NULL
                        CHECK (role IN ('primary', 'adjudicator')),
                    slot INTEGER NOT NULL,
                    state TEXT NOT NULL
                        CHECK (state IN ('blocked', 'assigned', 'submitted', 'cancelled')),
                    base_item_version INTEGER NOT NULL,
                    assignment_version INTEGER NOT NULL DEFAULT 1,
                    decision TEXT
                        CHECK (decision IS NULL OR decision IN ('include', 'remove', 'uncertain')),
                    removal_reason TEXT,
                    follow_up_category TEXT,
                    note TEXT,
                    assigned_at TEXT NOT NULL,
                    submitted_at TEXT,
                    UNIQUE (collection_id, item_id, round_no, reviewer_id),
                    UNIQUE (collection_id, item_id, round_no, role, slot),
                    FOREIGN KEY (collection_id, item_id)
                        REFERENCES gr_items(collection_id, item_id) ON DELETE CASCADE,
                    FOREIGN KEY (reviewer_id)
                        REFERENCES gr_reviewers(reviewer_id)
                );

                CREATE TABLE IF NOT EXISTS gr_review_outcomes (
                    collection_id TEXT NOT NULL,
                    item_id TEXT NOT NULL,
                    round_no INTEGER NOT NULL,
                    final_decision TEXT NOT NULL
                        CHECK (final_decision IN ('include', 'remove')),
                    resolution TEXT NOT NULL
                        CHECK (resolution IN ('agreement', 'adjudication')),
                    decided_by_assignment_id INTEGER,
                    removal_reason TEXT,
                    finalized_at TEXT NOT NULL,
                    PRIMARY KEY (collection_id, item_id, round_no),
                    FOREIGN KEY (collection_id, item_id)
                        REFERENCES gr_items(collection_id, item_id) ON DELETE CASCADE,
                    FOREIGN KEY (decided_by_assignment_id)
                        REFERENCES gr_review_assignments(assignment_id)
                );

                CREATE TABLE IF NOT EXISTS gr_review_pools (
                    collection_id TEXT PRIMARY KEY REFERENCES gr_collections(collection_id) ON DELETE CASCADE,
                    batch_size INTEGER NOT NULL CHECK (batch_size BETWEEN 1 AND 250)
                );

                CREATE TABLE IF NOT EXISTS gr_review_pool_members (
                    collection_id TEXT NOT NULL REFERENCES gr_review_pools(collection_id) ON DELETE CASCADE,
                    reviewer_id TEXT NOT NULL REFERENCES gr_reviewers(reviewer_id),
                    PRIMARY KEY (collection_id, reviewer_id)
                );

                CREATE TABLE IF NOT EXISTS gr_geometry_proposals (
                    proposal_id TEXT PRIMARY KEY,
                    collection_id TEXT NOT NULL,
                    source_item_id TEXT,
                    round_no INTEGER NOT NULL DEFAULT 1,
                    reviewer_id TEXT NOT NULL,
                    kind TEXT NOT NULL CHECK (kind IN ('edit', 'new')),
                    geometry_wkb BLOB NOT NULL,
                    properties_json TEXT NOT NULL,
                    base_item_version INTEGER,
                    state TEXT NOT NULL DEFAULT 'submitted'
                        CHECK (state IN (
                            'submitted', 'accepted', 'rejected', 'superseded'
                        )),
                    materialized_item_id TEXT,
                    materialized_item_version INTEGER,
                    created_at TEXT NOT NULL,
                    resolved_at TEXT,
                    FOREIGN KEY (collection_id)
                        REFERENCES gr_collections(collection_id) ON DELETE CASCADE,
                    FOREIGN KEY (collection_id, source_item_id)
                        REFERENCES gr_items(collection_id, item_id) ON DELETE CASCADE,
                    FOREIGN KEY (reviewer_id)
                        REFERENCES gr_reviewers(reviewer_id)
                );

                CREATE INDEX IF NOT EXISTS gr_items_navigation
                    ON gr_items(collection_id, sort_key, item_id);
                CREATE INDEX IF NOT EXISTS gr_items_status
                    ON gr_items(collection_id, decision, review_state);
                CREATE INDEX IF NOT EXISTS gr_versions_item
                    ON gr_item_versions(collection_id, item_id, version);
                CREATE INDEX IF NOT EXISTS gr_audit_item
                    ON gr_audit_events(collection_id, item_id, event_id);
                CREATE INDEX IF NOT EXISTS gr_assignments_reviewer_queue
                    ON gr_review_assignments (
                        reviewer_id, state, role, collection_id
                    );
                CREATE INDEX IF NOT EXISTS gr_assignments_item
                    ON gr_review_assignments (
                        collection_id, item_id, round_no
                    );
                CREATE INDEX IF NOT EXISTS gr_geometry_proposals_reviewer
                    ON gr_geometry_proposals (
                        collection_id, reviewer_id, state, kind, created_at
                    );
                CREATE INDEX IF NOT EXISTS gr_geometry_proposals_source
                    ON gr_geometry_proposals (
                        collection_id, source_item_id, state
                    );
                """
            )
            collection_columns = {
                row["name"]
                for row in connection.execute(
                    "PRAGMA table_info(gr_collections)"
                ).fetchall()
            }
            if "purpose" not in collection_columns:
                connection.execute(
                    "ALTER TABLE gr_collections ADD COLUMN purpose TEXT "
                    "NOT NULL DEFAULT 'mask_output'"
                )
            if "review_policy" not in collection_columns:
                connection.execute(
                    "ALTER TABLE gr_collections ADD COLUMN review_policy TEXT "
                    "NOT NULL DEFAULT 'single'"
                )
            audit_columns = {
                row["name"]
                for row in connection.execute(
                    "PRAGMA table_info(gr_audit_events)"
                ).fetchall()
            }
            if "actor_reviewer_id" not in audit_columns:
                connection.execute(
                    "ALTER TABLE gr_audit_events ADD COLUMN actor_reviewer_id TEXT"
                )
            if "assignment_id" not in audit_columns:
                connection.execute(
                    "ALTER TABLE gr_audit_events ADD COLUMN assignment_id INTEGER"
                )
            for table_name, description in (
                ("gr_collections", "Review collection configuration"),
                ("gr_items", "Canonical current review state"),
                ("gr_item_versions", "Immutable review item versions"),
                ("gr_audit_events", "Immutable review mutation audit log"),
                ("gr_schema_migrations", "Review application schema migrations"),
                ("gr_reviewers", "Named review participants"),
                ("gr_review_assignments", "Independent review assignments"),
                ("gr_review_pools", "Review pools and batch sizes"),
                ("gr_review_pool_members", "Participants allowed to claim a review batch"),
                ("gr_review_outcomes", "Final review outcomes"),
                ("gr_geometry_proposals", "Reviewer geometry proposals"),
            ):
                connection.execute(
                    """
                    INSERT OR IGNORE INTO gpkg_contents (
                        table_name, data_type, identifier, description,
                        last_change, srs_id
                    ) VALUES (?, 'attributes', ?, ?, ?, NULL)
                    """,
                    (
                        table_name,
                        table_name,
                        description,
                        _gpkg_timestamp(),
                    ),
                )
            connection.execute(
                """
                INSERT OR IGNORE INTO gr_schema_migrations
                    (version, name, applied_at)
                VALUES (1, 'independent-review-workflow', ?)
                """,
                (_now(),),
            )
            connection.execute(
                """
                INSERT OR IGNORE INTO gr_schema_migrations
                    (version, name, applied_at)
                VALUES (2, 'all-reviewers-and-geometry-proposals', ?)
                """,
                (_now(),),
            )

    @staticmethod
    def _collection(row: sqlite3.Row) -> Collection:
        return Collection(
            collection_id=row["collection_id"],
            name=row["name"],
            working_crs=row["working_crs"],
            wms=json.loads(row["wms_json"]),
            purpose=row["purpose"],
            created_at=row["created_at"],
            review_policy=(
                row["review_policy"]
                if "review_policy" in set(row.keys())
                else "single"
            ),
        )

    @staticmethod
    def _reviewer(row: sqlite3.Row) -> Reviewer:
        return Reviewer(
            reviewer_id=row["reviewer_id"],
            display_name=row["display_name"],
            active=bool(row["active"]),
            created_at=row["created_at"],
        )

    @staticmethod
    def _assignment(row: sqlite3.Row) -> ReviewAssignment:
        return ReviewAssignment(
            assignment_id=int(row["assignment_id"]),
            collection_id=row["collection_id"],
            item_id=row["item_id"],
            round_no=int(row["round_no"]),
            reviewer_id=row["reviewer_id"],
            reviewer_name=row["reviewer_name"],
            role=row["role"],
            slot=int(row["slot"]),
            state=row["state"],
            base_item_version=int(row["base_item_version"]),
            assignment_version=int(row["assignment_version"]),
            decision=row["decision"],
            removal_reason=row["removal_reason"],
            follow_up_category=row["follow_up_category"],
            note=row["note"],
            assigned_at=row["assigned_at"],
            submitted_at=row["submitted_at"],
        )

    @staticmethod
    def _outcome(row: sqlite3.Row) -> ReviewOutcome:
        return ReviewOutcome(
            collection_id=row["collection_id"],
            item_id=row["item_id"],
            round_no=int(row["round_no"]),
            final_decision=row["final_decision"],
            resolution=row["resolution"],
            decided_by_assignment_id=(
                int(row["decided_by_assignment_id"])
                if row["decided_by_assignment_id"] is not None
                else None
            ),
            removal_reason=row["removal_reason"],
            finalized_at=row["finalized_at"],
        )

    @staticmethod
    def _geometry_proposal(row: sqlite3.Row) -> GeometryProposal:
        return GeometryProposal(
            proposal_id=str(row["proposal_id"]),
            collection_id=str(row["collection_id"]),
            source_item_id=(
                str(row["source_item_id"])
                if row["source_item_id"] is not None
                else None
            ),
            round_no=int(row["round_no"]),
            reviewer_id=str(row["reviewer_id"]),
            reviewer_name=str(row["reviewer_name"]),
            kind=str(row["kind"]),
            geometry=from_wkb(bytes(row["geometry_wkb"])),
            properties=json.loads(str(row["properties_json"])),
            base_item_version=(
                int(row["base_item_version"])
                if row["base_item_version"] is not None
                else None
            ),
            state=str(row["state"]),
            materialized_item_id=(
                str(row["materialized_item_id"])
                if row["materialized_item_id"] is not None
                else None
            ),
            materialized_item_version=(
                int(row["materialized_item_version"])
                if row["materialized_item_version"] is not None
                else None
            ),
            created_at=str(row["created_at"]),
            resolved_at=(
                str(row["resolved_at"])
                if row["resolved_at"] is not None
                else None
            ),
        )

    @staticmethod
    def _item(row: sqlite3.Row) -> ReviewItem:
        columns = set(row.keys())
        last_action = (
            str(row["last_action"])
            if "last_action" in columns and row["last_action"] is not None
            else "imported"
        )
        last_payload = (
            json.loads(row["last_payload_json"])
            if "last_payload_json" in columns
            and row["last_payload_json"] is not None
            else {}
        )
        can_undo = int(row["version"]) > 1 and last_action != "split_undone" and (
            last_action != "undone"
            or last_payload.get("next_target_version") is not None
        )
        return ReviewItem(
            collection_id=row["collection_id"],
            item_id=row["item_id"],
            geometry=from_wkb(bytes(row["geometry_wkb"])),
            properties=json.loads(row["properties_json"]),
            source_id=row["source_id"],
            decision=row["decision"],
            review_state=row["review_state"],
            removal_reason=row["removal_reason"],
            version=int(row["version"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            sort_key=row["sort_key"],
            geometry_edited=(
                bool(row["geometry_edited"])
                if "geometry_edited" in columns
                else False
            ),
            manually_created=(
                bool(row["manually_created"])
                if "manually_created" in columns
                else False
            ),
            last_action=last_action,
            can_undo=can_undo,
        )

    @staticmethod
    def _version(row: sqlite3.Row) -> ReviewVersion:
        return ReviewVersion(
            collection_id=row["collection_id"],
            item_id=row["item_id"],
            version=int(row["version"]),
            action=row["action"],
            geometry=from_wkb(bytes(row["geometry_wkb"])),
            properties=json.loads(row["properties_json"]),
            source_id=row["source_id"],
            decision=row["decision"],
            review_state=row["review_state"],
            removal_reason=row["removal_reason"],
            created_at=row["created_at"],
        )
