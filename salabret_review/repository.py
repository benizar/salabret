"""GeoPackage persistence for review state, history, and audit events."""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Sequence

import fiona
from shapely import from_wkb
from shapely.geometry import mapping

from .models import (
    AuditEvent,
    Collection,
    GeometryProposal,
    ReviewAssignment,
    ReviewItem,
    ReviewOutcome,
    Reviewer,
    ReviewVersion,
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


MANAGED_REVIEW_POLICY = "double_independent_adjudication"
ALL_REVIEW_POLICY = "all_reviewers_independent"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _gpkg_timestamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


class GeoPackageReviewRepository:
    """Transactional review repository stored inside one GIS GeoPackage."""

    def __init__(self, path: Path, *, defer_layer_sync: bool = False) -> None:
        self.path = Path(path)
        if self.path.suffix.lower() != ".gpkg":
            raise ValueError("Review workspace must use a .gpkg file")
        self.defer_layer_sync = defer_layer_sync
        self._review_layers_dirty = False
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.initialize()
        if self.list_collections():
            self._sync_review_layers()

    @contextmanager
    def _connection(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(
            self.path,
            timeout=30,
            check_same_thread=False,
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 30000")
        if write:
            connection.execute("BEGIN IMMEDIATE")
        try:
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
        can_undo = int(row["version"]) > 1 and (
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

    def create_collection(
        self,
        *,
        collection_id: str,
        name: str,
        working_crs: str,
        wms: dict[str, Any],
        purpose: str,
    ) -> Collection:
        """Create one review collection inside this workspace."""
        created_at = _now()
        with self._connection(write=True) as connection:
            existing_crs = connection.execute(
                "SELECT DISTINCT working_crs FROM gr_collections"
            ).fetchall()
            if existing_crs and any(
                row["working_crs"] != working_crs for row in existing_crs
            ):
                raise ReviewRepositoryError(
                    "Review collections in one GeoPackage must share a working CRS"
                )
            try:
                connection.execute(
                    """
                    INSERT INTO gr_collections
                        (collection_id, name, working_crs, wms_json, purpose,
                         created_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        collection_id,
                        name,
                        working_crs,
                        json.dumps(wms, sort_keys=True),
                        purpose,
                        created_at,
                    ),
                )
            except sqlite3.IntegrityError as error:
                raise ReviewRepositoryError(
                    f"Review collection already exists: {collection_id}"
                ) from error
            connection.execute(
                """
                INSERT INTO gr_audit_events
                    (collection_id, item_id, action, version,
                     payload_json, created_at)
                VALUES (?, NULL, 'collection_created', NULL, ?, ?)
                """,
                (
                    collection_id,
                    json.dumps(
                        {
                            "name": name,
                            "working_crs": working_crs,
                            "wms": wms,
                            "purpose": purpose,
                        },
                        sort_keys=True,
                    ),
                    created_at,
                ),
            )
        self._sync_after_mutation()
        return self.get_collection(collection_id)

    def get_collection(self, collection_id: str) -> Collection:
        """Return one collection or raise ``ItemNotFoundError``."""
        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM gr_collections WHERE collection_id = ?",
                (collection_id,),
            ).fetchone()
        if row is None:
            raise ItemNotFoundError(f"Collection not found: {collection_id}")
        return self._collection(row)

    def list_collections(self) -> list[Collection]:
        """List workspace collections."""
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT * FROM gr_collections ORDER BY name, collection_id"
            ).fetchall()
        return [self._collection(row) for row in rows]

    def create_reviewer(
        self,
        *,
        reviewer_id: str,
        display_name: str,
    ) -> Reviewer:
        """Register one named reviewer in the portable workspace."""
        timestamp = _now()
        try:
            with self._connection(write=True) as connection:
                connection.execute(
                    """
                    INSERT INTO gr_reviewers (
                        reviewer_id, display_name, active, created_at
                    ) VALUES (?, ?, 1, ?)
                    """,
                    (reviewer_id, display_name, timestamp),
                )
        except sqlite3.IntegrityError as error:
            raise ReviewRepositoryError(
                f"Reviewer already exists: {display_name}"
            ) from error
        self.enroll_reviewer(reviewer_id)
        return self.get_reviewer(reviewer_id)

    def enroll_reviewer(self, reviewer_id: str) -> None:
        """Give one reviewer every item in each eligible mask collection."""
        timestamp = _now()
        reopened = False
        with self._connection(write=True) as connection:
            reviewer = connection.execute(
                "SELECT 1 FROM gr_reviewers WHERE reviewer_id = ? AND active = 1",
                (reviewer_id,),
            ).fetchone()
            if reviewer is None:
                raise ItemNotFoundError(f"Reviewer not found: {reviewer_id}")
            collections = connection.execute(
                """
                SELECT * FROM gr_collections
                WHERE purpose = 'mask_output'
                ORDER BY collection_id
                """
            ).fetchall()
            for collection in collections:
                collection_id = str(collection["collection_id"])
                policy = str(collection["review_policy"])
                if policy == MANAGED_REVIEW_POLICY:
                    continue
                if policy == "single":
                    reviewed = int(
                        connection.execute(
                            """
                            SELECT COUNT(*) AS value FROM gr_items
                            WHERE collection_id = ? AND review_state = 'reviewed'
                            """,
                            (collection_id,),
                        ).fetchone()["value"]
                    )
                    if reviewed:
                        continue
                    connection.execute(
                        "UPDATE gr_collections SET review_policy = ? "
                        "WHERE collection_id = ?",
                        (ALL_REVIEW_POLICY, collection_id),
                    )
                    policy = ALL_REVIEW_POLICY
                if policy != ALL_REVIEW_POLICY:
                    continue
                existing = connection.execute(
                    """
                    SELECT 1 FROM gr_review_assignments
                    WHERE collection_id = ? AND reviewer_id = ?
                    LIMIT 1
                    """,
                    (collection_id, reviewer_id),
                ).fetchone()
                if existing is not None:
                    continue
                items = connection.execute(
                    """
                    SELECT i.item_id, i.version,
                           COALESCE(MAX(a.round_no), 1) AS round_no
                    FROM gr_items AS i
                    LEFT JOIN gr_review_assignments AS a
                      ON a.collection_id = i.collection_id
                     AND a.item_id = i.item_id
                    WHERE i.collection_id = ?
                    GROUP BY i.item_id, i.version, i.sort_key
                    ORDER BY i.sort_key, i.item_id
                    """,
                    (collection_id,),
                ).fetchall()
                for item in items:
                    round_no = int(item["round_no"])
                    slot = int(
                        connection.execute(
                            """
                            SELECT COALESCE(MAX(slot), 0) AS value
                            FROM gr_review_assignments
                            WHERE collection_id = ? AND item_id = ?
                              AND round_no = ? AND role = 'primary'
                            """,
                            (collection_id, item["item_id"], round_no),
                        ).fetchone()["value"]
                    ) + 1
                    connection.execute(
                        """
                        INSERT INTO gr_review_assignments (
                            collection_id, item_id, round_no, reviewer_id,
                            role, slot, state, base_item_version,
                            assignment_version, assigned_at
                        ) VALUES (?, ?, ?, ?, 'primary', ?, 'assigned', ?, 1, ?)
                        """,
                        (
                            collection_id,
                            item["item_id"],
                            round_no,
                            reviewer_id,
                            slot,
                            int(item["version"]),
                            timestamp,
                        ),
                    )
                    outcome = connection.execute(
                        """
                        SELECT 1 FROM gr_review_outcomes
                        WHERE collection_id = ? AND item_id = ? AND round_no = ?
                        """,
                        (collection_id, item["item_id"], round_no),
                    ).fetchone()
                    if outcome is not None:
                        connection.execute(
                            """
                            DELETE FROM gr_review_outcomes
                            WHERE collection_id = ? AND item_id = ? AND round_no = ?
                            """,
                            (collection_id, item["item_id"], round_no),
                        )
                        connection.execute(
                            """
                            UPDATE gr_items SET decision = 'include',
                                review_state = 'pending',
                                removal_reason = NULL, updated_at = ?
                            WHERE collection_id = ? AND item_id = ?
                            """,
                            (timestamp, collection_id, item["item_id"]),
                        )
                        reopened = True
                connection.execute(
                    """
                    INSERT INTO gr_audit_events (
                        collection_id, item_id, action, version,
                        payload_json, created_at, actor_reviewer_id
                    ) VALUES (?, NULL, 'reviewer_enrolled', NULL, ?, ?, ?)
                    """,
                    (
                        collection_id,
                        json.dumps(
                            {
                                "policy": ALL_REVIEW_POLICY,
                                "reviewer_id": reviewer_id,
                                "item_count": len(items),
                                "rounds": sorted({
                                    int(item["round_no"]) for item in items
                                }),
                            },
                            sort_keys=True,
                        ),
                        timestamp,
                        reviewer_id,
                    ),
                )
        if reopened:
            self._sync_after_mutation()

    def get_reviewer(self, reviewer_id: str) -> Reviewer:
        """Return one registered reviewer."""
        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM gr_reviewers WHERE reviewer_id = ?",
                (reviewer_id,),
            ).fetchone()
        if row is None:
            raise ItemNotFoundError(f"Reviewer not found: {reviewer_id}")
        return self._reviewer(row)

    def list_reviewers(self, *, active_only: bool = True) -> list[Reviewer]:
        """List registered reviewers in display-name order."""
        query = "SELECT * FROM gr_reviewers"
        if active_only:
            query += " WHERE active = 1"
        query += " ORDER BY display_name COLLATE NOCASE, reviewer_id"
        with self._connection() as connection:
            rows = connection.execute(query).fetchall()
        return [self._reviewer(row) for row in rows]

    def delete_reviewer(self, reviewer_id: str) -> None:
        """Delete a reviewer who has not submitted any independent decision."""
        restored_outcome = False
        timestamp = _now()
        with self._connection(write=True) as connection:
            assignments = connection.execute(
                """
                SELECT a.state, a.collection_id, a.item_id, a.round_no,
                       c.review_policy
                FROM gr_review_assignments AS a
                JOIN gr_collections AS c ON c.collection_id = a.collection_id
                WHERE a.reviewer_id = ?
                """,
                (reviewer_id,),
            ).fetchall()
            if any(row["state"] == "submitted" for row in assignments):
                raise ReviewRepositoryError(
                    "A reviewer with submitted decisions cannot be deleted"
                )
            proposal_count = int(
                connection.execute(
                    """
                    SELECT COUNT(*) AS value FROM gr_geometry_proposals
                    WHERE reviewer_id = ?
                    """,
                    (reviewer_id,),
                ).fetchone()["value"]
            )
            if proposal_count:
                raise ReviewRepositoryError(
                    "A reviewer with geometry proposals cannot be deleted"
                )
            if any(
                row["review_policy"] != ALL_REVIEW_POLICY for row in assignments
            ):
                raise ReviewRepositoryError(
                    "A reviewer in the legacy managed workflow cannot be deleted"
                )
            affected = {
                (str(row["collection_id"]), str(row["item_id"]), int(row["round_no"]))
                for row in assignments
            }
            connection.execute(
                "DELETE FROM gr_review_assignments WHERE reviewer_id = ?",
                (reviewer_id,),
            )
            for collection_id, item_id, round_no in affected:
                roster = connection.execute(
                    """
                    SELECT a.* FROM gr_review_assignments AS a
                    JOIN gr_reviewers AS r ON r.reviewer_id = a.reviewer_id
                    JOIN gr_collections AS c ON c.collection_id = a.collection_id
                    WHERE a.collection_id = ? AND a.item_id = ? AND a.round_no = ?
                      AND a.state != 'cancelled' AND r.active = 1
                      AND c.review_policy = ?
                    """,
                    (collection_id, item_id, round_no, ALL_REVIEW_POLICY),
                ).fetchall()
                if not roster or any(
                    row["state"] != "submitted" for row in roster
                ):
                    continue
                counts = {
                    value: sum(row["decision"] == value for row in roster)
                    for value in ("include", "remove")
                }
                final_decision = next(
                    (
                        value
                        for value, count in counts.items()
                        if count > len(roster) / 2
                    ),
                    None,
                )
                if final_decision is None:
                    continue
                reasons = list(
                    dict.fromkeys(
                        str(row["removal_reason"])
                        for row in roster
                        if row["removal_reason"]
                    )
                )
                final_reason = (
                    " | ".join(reasons) if final_decision == "remove" else None
                )
                resolution = (
                    "agreement"
                    if len({str(row["decision"]) for row in roster}) == 1
                    else "adjudication"
                )
                connection.execute(
                    """
                    INSERT OR IGNORE INTO gr_review_outcomes (
                        collection_id, item_id, round_no, final_decision,
                        resolution, decided_by_assignment_id, removal_reason,
                        finalized_at
                    ) VALUES (?, ?, ?, ?, ?, NULL, ?, ?)
                    """,
                    (
                        collection_id,
                        item_id,
                        round_no,
                        final_decision,
                        resolution,
                        final_reason,
                        timestamp,
                    ),
                )
                connection.execute(
                    """
                    UPDATE gr_items SET decision = ?, review_state = 'reviewed',
                        removal_reason = ?, updated_at = ?
                    WHERE collection_id = ? AND item_id = ?
                    """,
                    (
                        final_decision,
                        final_reason,
                        timestamp,
                        collection_id,
                        item_id,
                    ),
                )
                restored_outcome = True
            cursor = connection.execute(
                "DELETE FROM gr_reviewers WHERE reviewer_id = ?",
                (reviewer_id,),
            )
            if cursor.rowcount != 1:
                raise ItemNotFoundError(f"Reviewer not found: {reviewer_id}")
        if restored_outcome:
            self._sync_after_mutation()

    def configure_review_workflow(
        self,
        collection_id: str,
        reviewer_ids: Sequence[str],
    ) -> Collection:
        """Assign two rotating primaries and one adjudicator to every item."""
        normalized_ids = tuple(str(value) for value in reviewer_ids)
        if len(normalized_ids) != 3 or len(set(normalized_ids)) != 3:
            raise ValueError("Managed review requires exactly three reviewers")
        timestamp = _now()
        with self._connection(write=True) as connection:
            collection = connection.execute(
                "SELECT * FROM gr_collections WHERE collection_id = ?",
                (collection_id,),
            ).fetchone()
            if collection is None:
                raise ItemNotFoundError(f"Collection not found: {collection_id}")
            existing_policy = collection["review_policy"]
            existing_assignments = connection.execute(
                """
                SELECT reviewer_id FROM gr_review_assignments
                WHERE collection_id = ?
                """,
                (collection_id,),
            ).fetchall()
            if existing_policy == MANAGED_REVIEW_POLICY:
                configured = {row["reviewer_id"] for row in existing_assignments}
                if configured == set(normalized_ids):
                    return self._collection(collection)
                raise ReviewRepositoryError(
                    "This collection already has a managed review workflow"
                )
            if existing_policy != "single" or existing_assignments:
                raise ReviewRepositoryError(
                    "This collection has an incompatible review workflow"
                )
            reviewers = connection.execute(
                """
                SELECT reviewer_id FROM gr_reviewers
                WHERE active = 1 AND reviewer_id IN (?, ?, ?)
                """,
                normalized_ids,
            ).fetchall()
            if {row["reviewer_id"] for row in reviewers} != set(normalized_ids):
                raise ValueError("Every workflow reviewer must be registered and active")
            reviewed_count = int(
                connection.execute(
                    """
                    SELECT COUNT(*) AS value FROM gr_items
                    WHERE collection_id = ? AND review_state != 'pending'
                    """,
                    (collection_id,),
                ).fetchone()["value"]
            )
            if reviewed_count:
                raise ReviewRepositoryError(
                    "Managed review can only start before canonical review begins"
                )
            items = connection.execute(
                """
                SELECT item_id, version FROM gr_items
                WHERE collection_id = ?
                ORDER BY sort_key, item_id
                """,
                (collection_id,),
            ).fetchall()
            if not items:
                raise ValueError("Managed review requires at least one item")
            connection.execute(
                """
                UPDATE gr_collections SET review_policy = ?
                WHERE collection_id = ?
                """,
                (MANAGED_REVIEW_POLICY, collection_id),
            )
            rotations = ((0, 1, 2), (0, 2, 1), (1, 2, 0))
            for index, item in enumerate(items):
                first, second, adjudicator = rotations[index % len(rotations)]
                assignments = (
                    (normalized_ids[first], "primary", 1, "assigned"),
                    (normalized_ids[second], "primary", 2, "assigned"),
                    (normalized_ids[adjudicator], "adjudicator", 1, "blocked"),
                )
                for reviewer_id, role, slot, state in assignments:
                    connection.execute(
                        """
                        INSERT INTO gr_review_assignments (
                            collection_id, item_id, round_no, reviewer_id,
                            role, slot, state, base_item_version,
                            assignment_version, assigned_at
                        ) VALUES (?, ?, 1, ?, ?, ?, ?, ?, 1, ?)
                        """,
                        (
                            collection_id,
                            item["item_id"],
                            reviewer_id,
                            role,
                            slot,
                            state,
                            int(item["version"]),
                            timestamp,
                        ),
                    )
            connection.execute(
                """
                INSERT INTO gr_audit_events (
                    collection_id, item_id, action, version, payload_json,
                    created_at
                ) VALUES (?, NULL, 'review_workflow_configured', NULL, ?, ?)
                """,
                (
                    collection_id,
                    json.dumps(
                        {
                            "policy": MANAGED_REVIEW_POLICY,
                            "reviewer_ids": list(normalized_ids),
                            "item_count": len(items),
                        },
                        sort_keys=True,
                    ),
                    timestamp,
                ),
            )
        return self.get_collection(collection_id)

    def list_assignments(
        self,
        collection_id: str,
        *,
        item_id: str | None = None,
        reviewer_id: str | None = None,
    ) -> list[ReviewAssignment]:
        """List persisted review assignments with reviewer names."""
        clauses = ["a.collection_id = ?"]
        parameters: list[Any] = [collection_id]
        if item_id is not None:
            clauses.append("a.item_id = ?")
            parameters.append(item_id)
        if reviewer_id is not None:
            clauses.append("a.reviewer_id = ?")
            parameters.append(reviewer_id)
        query = (
            "SELECT a.*, r.display_name AS reviewer_name "
            "FROM gr_review_assignments AS a "
            "JOIN gr_reviewers AS r ON r.reviewer_id = a.reviewer_id "
            "WHERE "
            + " AND ".join(clauses)
            + " ORDER BY a.item_id, a.round_no, a.role DESC, a.slot"
        )
        with self._connection() as connection:
            rows = connection.execute(query, parameters).fetchall()
        return [self._assignment(row) for row in rows]

    def list_outcomes(
        self,
        collection_id: str,
        *,
        item_id: str | None = None,
    ) -> list[ReviewOutcome]:
        """List final managed-review outcomes."""
        query = "SELECT * FROM gr_review_outcomes WHERE collection_id = ?"
        parameters: list[Any] = [collection_id]
        if item_id is not None:
            query += " AND item_id = ?"
            parameters.append(item_id)
        query += " ORDER BY item_id, round_no"
        with self._connection() as connection:
            rows = connection.execute(query, parameters).fetchall()
        return [self._outcome(row) for row in rows]

    def create_geometry_proposals(
        self,
        collection_id: str,
        reviewer_id: str,
        proposals: Sequence[dict[str, Any]],
    ) -> list[GeometryProposal]:
        """Persist reviewer-attributed geometry proposals without mutating items."""
        if not proposals:
            raise ValueError("At least one geometry proposal is required")
        timestamp = _now()
        proposal_ids: list[str] = []
        with self._connection(write=True) as connection:
            reviewer = connection.execute(
                "SELECT 1 FROM gr_reviewers WHERE reviewer_id = ? AND active = 1",
                (reviewer_id,),
            ).fetchone()
            if reviewer is None:
                raise ItemNotFoundError(f"Reviewer not found: {reviewer_id}")
            for proposal in proposals:
                proposal_id = str(proposal["proposal_id"])
                kind = str(proposal["kind"])
                source_item_id = proposal.get("source_item_id")
                base_item_version = proposal.get("base_item_version")
                if kind == "edit":
                    current = connection.execute(
                        """
                        SELECT version FROM gr_items
                        WHERE collection_id = ? AND item_id = ?
                        """,
                        (collection_id, source_item_id),
                    ).fetchone()
                    if current is None:
                        raise ItemNotFoundError(
                            f"Review item not found: {collection_id}/{source_item_id}"
                        )
                    if int(current["version"]) != int(base_item_version or 0):
                        raise VersionConflictError(
                            int(base_item_version or 0),
                            int(current["version"]),
                        )
                elif kind != "new":
                    raise ValueError(f"Unsupported geometry proposal kind: {kind}")
                connection.execute(
                    """
                    INSERT INTO gr_geometry_proposals (
                        proposal_id, collection_id, source_item_id, round_no,
                        reviewer_id, kind, geometry_wkb, properties_json,
                        base_item_version, state, created_at
                    ) VALUES (?, ?, ?, 1, ?, ?, ?, ?, ?, 'submitted', ?)
                    """,
                    (
                        proposal_id,
                        collection_id,
                        source_item_id,
                        reviewer_id,
                        kind,
                        proposal["geometry_wkb"],
                        json.dumps(proposal.get("properties", {}), sort_keys=True),
                        base_item_version,
                        timestamp,
                    ),
                )
                connection.execute(
                    """
                    INSERT INTO gr_audit_events (
                        collection_id, item_id, action, version,
                        payload_json, created_at, actor_reviewer_id
                    ) VALUES (?, ?, ?, NULL, ?, ?, ?)
                    """,
                    (
                        collection_id,
                        source_item_id,
                        (
                            "geometry_edit_proposed"
                            if kind == "edit"
                            else "new_mask_proposed"
                        ),
                        json.dumps(
                            {
                                "proposal_id": proposal_id,
                                "base_item_version": base_item_version,
                            },
                            sort_keys=True,
                        ),
                        timestamp,
                        reviewer_id,
                    ),
                )
                proposal_ids.append(proposal_id)
        return self.list_geometry_proposals(
            collection_id,
            proposal_ids=proposal_ids,
        )

    def list_geometry_proposals(
        self,
        collection_id: str,
        *,
        reviewer_id: str | None = None,
        state: str | None = None,
        proposal_ids: Sequence[str] | None = None,
    ) -> list[GeometryProposal]:
        """List geometry proposals with reviewer attribution."""
        clauses = ["p.collection_id = ?"]
        parameters: list[Any] = [collection_id]
        if reviewer_id is not None:
            clauses.append("p.reviewer_id = ?")
            parameters.append(reviewer_id)
        if state is not None:
            clauses.append("p.state = ?")
            parameters.append(state)
        if proposal_ids is not None:
            identifiers = tuple(str(value) for value in proposal_ids)
            if not identifiers:
                return []
            clauses.append(
                "p.proposal_id IN (" + ", ".join("?" for _ in identifiers) + ")"
            )
            parameters.extend(identifiers)
        query = (
            "SELECT p.*, r.display_name AS reviewer_name "
            "FROM gr_geometry_proposals AS p "
            "JOIN gr_reviewers AS r ON r.reviewer_id = p.reviewer_id "
            "WHERE "
            + " AND ".join(clauses)
            + " ORDER BY p.created_at, p.proposal_id"
        )
        with self._connection() as connection:
            rows = connection.execute(query, parameters).fetchall()
        return [self._geometry_proposal(row) for row in rows]

    def resolve_geometry_proposal(
        self,
        collection_id: str,
        proposal_id: str,
        resolver_id: str,
        *,
        accept: bool,
        materialized_item_id: str | None = None,
        sort_key: str | None = None,
    ) -> GeometryProposal:
        """Resolve one proposal and enqueue accepted geometry for revalidation."""
        timestamp = _now()
        with self._connection(write=True) as connection:
            resolver = connection.execute(
                """
                SELECT 1 FROM gr_reviewers AS r
                WHERE r.reviewer_id = ? AND r.active = 1
                  AND EXISTS (
                    SELECT 1 FROM gr_review_assignments AS a
                    WHERE a.collection_id = ? AND a.reviewer_id = r.reviewer_id
                  )
                """,
                (resolver_id, collection_id),
            ).fetchone()
            if resolver is None:
                raise ValueError("The resolver must belong to the review roster")
            proposal = connection.execute(
                """
                SELECT p.*, r.display_name AS reviewer_name
                FROM gr_geometry_proposals AS p
                JOIN gr_reviewers AS r ON r.reviewer_id = p.reviewer_id
                WHERE p.collection_id = ? AND p.proposal_id = ?
                """,
                (collection_id, proposal_id),
            ).fetchone()
            if proposal is None:
                raise ItemNotFoundError(f"Geometry proposal not found: {proposal_id}")
            if proposal["state"] != "submitted":
                raise ReviewRepositoryError(
                    f"Geometry proposal is already resolved: {proposal_id}"
                )
            if not accept:
                connection.execute(
                    """
                    UPDATE gr_geometry_proposals
                    SET state = 'rejected', resolved_at = ?
                    WHERE proposal_id = ? AND state = 'submitted'
                    """,
                    (timestamp, proposal_id),
                )
                connection.execute(
                    """
                    INSERT INTO gr_audit_events (
                        collection_id, item_id, action, version,
                        payload_json, created_at, actor_reviewer_id
                    ) VALUES (?, ?, 'geometry_proposal_rejected', NULL, ?, ?, ?)
                    """,
                    (
                        collection_id,
                        proposal["source_item_id"],
                        json.dumps({"proposal_id": proposal_id}, sort_keys=True),
                        timestamp,
                        resolver_id,
                    ),
                )
            else:
                contribution = {
                    "proposal_id": proposal_id,
                    "reviewer_id": proposal["reviewer_id"],
                    "reviewer_name": proposal["reviewer_name"],
                    "kind": proposal["kind"],
                }
                properties = json.loads(str(proposal["properties_json"]))
                properties["review_contribution"] = contribution
                properties["review_contribution_reviewer_id"] = proposal[
                    "reviewer_id"
                ]
                properties["review_contribution_reviewer_name"] = proposal[
                    "reviewer_name"
                ]
                if proposal["kind"] == "edit":
                    item_id = str(proposal["source_item_id"])
                    current = connection.execute(
                        """
                        SELECT * FROM gr_items
                        WHERE collection_id = ? AND item_id = ?
                        """,
                        (collection_id, item_id),
                    ).fetchone()
                    base = connection.execute(
                        """
                        SELECT geometry_wkb FROM gr_item_versions
                        WHERE collection_id = ? AND item_id = ? AND version = ?
                        """,
                        (
                            collection_id,
                            item_id,
                            int(proposal["base_item_version"]),
                        ),
                    ).fetchone()
                    if current is None or base is None:
                        raise ItemNotFoundError(
                            f"Proposal source version not found: {item_id}"
                        )
                    if bytes(current["geometry_wkb"]) != bytes(base["geometry_wkb"]):
                        raise ReviewRepositoryError(
                            f"Candidate geometry changed after proposal: {item_id}"
                        )
                    self._update_item(
                        connection,
                        collection_id,
                        item_id,
                        expected_version=int(current["version"]),
                        action="geometry_proposal_materialized",
                        changes={
                            "geometry_wkb": proposal["geometry_wkb"],
                            "properties_json": json.dumps(properties, sort_keys=True),
                            "decision": "include",
                            "review_state": "pending",
                            "removal_reason": None,
                            "sort_key": sort_key or current["sort_key"],
                        },
                        payload={"proposal_id": proposal_id, "contribution": contribution},
                        timestamp=timestamp,
                        actor_reviewer_id=resolver_id,
                    )
                    materialized_version = int(current["version"]) + 1
                    connection.execute(
                        """
                        UPDATE gr_geometry_proposals
                        SET state = 'superseded', resolved_at = ?
                        WHERE collection_id = ? AND source_item_id = ?
                          AND proposal_id != ? AND state = 'submitted'
                        """,
                        (timestamp, collection_id, item_id, proposal_id),
                    )
                else:
                    if not materialized_item_id or not sort_key:
                        raise ValueError(
                            "A new accepted proposal requires item_id and sort_key"
                        )
                    item_id = materialized_item_id
                    materialized_version = 1
                    values = (
                        collection_id,
                        item_id,
                        proposal["geometry_wkb"],
                        json.dumps(properties, sort_keys=True),
                        proposal_id,
                        "include",
                        "pending",
                        sort_key,
                        timestamp,
                        timestamp,
                    )
                    try:
                        connection.execute(
                            """
                            INSERT INTO gr_items (
                                collection_id, item_id, geometry_wkb, properties_json,
                                source_id, decision, review_state, removal_reason,
                                version, sort_key, created_at, updated_at
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, NULL, 1, ?, ?, ?)
                            """,
                            values,
                        )
                    except sqlite3.IntegrityError as error:
                        raise ReviewRepositoryError(
                            f"Materialized item already exists: {item_id}"
                        ) from error
                    connection.execute(
                        """
                        INSERT INTO gr_item_versions (
                            collection_id, item_id, version, action, geometry_wkb,
                            properties_json, source_id, decision, review_state,
                            removal_reason, created_at
                        ) VALUES (?, ?, 1, 'new_proposal_materialized', ?, ?, ?,
                                  'include', 'pending', NULL, ?)
                        """,
                        (
                            collection_id,
                            item_id,
                            proposal["geometry_wkb"],
                            json.dumps(properties, sort_keys=True),
                            proposal_id,
                            timestamp,
                        ),
                    )
                    connection.execute(
                        """
                        INSERT INTO gr_audit_events (
                            collection_id, item_id, action, version,
                            payload_json, created_at, actor_reviewer_id
                        ) VALUES (?, ?, 'new_proposal_materialized', 1, ?, ?, ?)
                        """,
                        (
                            collection_id,
                            item_id,
                            json.dumps(
                                {"proposal_id": proposal_id, "contribution": contribution},
                                sort_keys=True,
                            ),
                            timestamp,
                            resolver_id,
                        ),
                    )
                connection.execute(
                    """
                    UPDATE gr_geometry_proposals
                    SET state = 'accepted', materialized_item_id = ?,
                        materialized_item_version = ?, resolved_at = ?
                    WHERE proposal_id = ? AND state = 'submitted'
                    """,
                    (
                        item_id,
                        materialized_version,
                        timestamp,
                        proposal_id,
                    ),
                )
                roster = connection.execute(
                    """
                    SELECT DISTINCT r.reviewer_id, r.display_name
                    FROM gr_review_assignments AS a
                    JOIN gr_reviewers AS r ON r.reviewer_id = a.reviewer_id
                    WHERE a.collection_id = ? AND r.active = 1
                    ORDER BY r.display_name COLLATE NOCASE, r.reviewer_id
                    """,
                    (collection_id,),
                ).fetchall()
                next_round = max(
                    int(proposal["round_no"]),
                    int(
                        connection.execute(
                            """
                            SELECT COALESCE(MAX(round_no), 0) AS value
                            FROM gr_review_assignments
                            WHERE collection_id = ? AND item_id = ?
                            """,
                            (collection_id, item_id),
                        ).fetchone()["value"]
                    ),
                ) + 1
                for slot, reviewer in enumerate(roster, start=1):
                    connection.execute(
                        """
                        INSERT INTO gr_review_assignments (
                            collection_id, item_id, round_no, reviewer_id,
                            role, slot, state, base_item_version,
                            assignment_version, assigned_at
                        ) VALUES (?, ?, ?, ?, 'primary', ?, 'assigned', ?, 1, ?)
                        """,
                        (
                            collection_id,
                            item_id,
                            next_round,
                            reviewer["reviewer_id"],
                            slot,
                            materialized_version,
                            timestamp,
                        ),
                    )
                connection.execute(
                    """
                    INSERT INTO gr_audit_events (
                        collection_id, item_id, action, version,
                        payload_json, created_at, actor_reviewer_id
                    ) VALUES (?, ?, 'geometry_proposal_accepted', ?, ?, ?, ?)
                    """,
                    (
                        collection_id,
                        item_id,
                        materialized_version,
                        json.dumps(
                            {
                                "proposal_id": proposal_id,
                                "contributor_reviewer_id": proposal["reviewer_id"],
                                "revalidation_round": next_round,
                                "reviewer_ids": [row["reviewer_id"] for row in roster],
                            },
                            sort_keys=True,
                        ),
                        timestamp,
                        resolver_id,
                    ),
                )
        self._sync_after_mutation()
        return self.list_geometry_proposals(
            collection_id,
            proposal_ids=[proposal_id],
        )[0]

    def reviewer_queue(
        self,
        collection_id: str,
        reviewer_id: str,
    ) -> list[tuple[ReviewItem, dict[str, Any]]]:
        """Return every item assigned to one reviewer with scoped workflow state."""
        collection = self.get_collection(collection_id)
        if collection.review_policy not in {
            MANAGED_REVIEW_POLICY,
            ALL_REVIEW_POLICY,
        }:
            raise ValueError("This collection does not use managed review")
        reviewer = self.get_reviewer(reviewer_id)
        if not reviewer.active:
            raise ValueError("The selected reviewer is inactive")
        items = {item.item_id: item for item in self.list_items(collection_id)}
        assignments = self.list_assignments(collection_id)
        outcomes = {
            outcome.item_id: outcome
            for outcome in self.list_outcomes(collection_id)
        }
        by_item: dict[str, list[ReviewAssignment]] = {}
        own_by_item: dict[str, ReviewAssignment] = {}
        for assignment in assignments:
            by_item.setdefault(assignment.item_id, []).append(assignment)
            if assignment.reviewer_id == reviewer_id:
                own_by_item[assignment.item_id] = assignment

        queue = []
        for item in items.values():
            own = own_by_item.get(item.item_id)
            if own is None:
                continue
            item_assignments = by_item[item.item_id]
            if collection.review_policy == ALL_REVIEW_POLICY:
                workflow_state = (
                    "pending"
                    if own.state == "assigned"
                    else {
                        "include": "accepted",
                        "remove": "removed",
                        "uncertain": "doubt",
                    }.get(str(own.decision), "pending")
                )
                queue.append(
                    (
                        item,
                        {
                            "policy": ALL_REVIEW_POLICY,
                            "state": workflow_state,
                            "reviewer_id": reviewer.reviewer_id,
                            "reviewer_name": reviewer.display_name,
                            "assignment_id": own.assignment_id,
                            "assignment_version": own.assignment_version,
                            "round_no": own.round_no,
                            "assignment_role": "reviewer",
                            "assignment_state": own.state,
                            "own_decision": own.decision,
                            "primary_review_count": None,
                            "reviewer_count": None,
                            "final_decision": None,
                            "resolution": None,
                            "finalized_at": None,
                        },
                    )
                )
                continue
            primaries = [
                assignment
                for assignment in item_assignments
                if assignment.role == "primary"
            ]
            outcome = outcomes.get(item.item_id)
            if outcome is not None:
                workflow_state = f"finalized_{outcome.resolution}"
            elif own.role == "adjudicator":
                workflow_state = (
                    "needs_adjudication"
                    if own.state == "assigned"
                    else "standby"
                )
            elif own.state == "assigned":
                workflow_state = "pending"
            elif sum(value.state == "submitted" for value in primaries) < 2:
                workflow_state = "waiting_for_peer"
            else:
                workflow_state = "waiting_for_adjudication"
            details: dict[str, Any] = {
                "policy": MANAGED_REVIEW_POLICY,
                "state": workflow_state,
                "reviewer_id": reviewer.reviewer_id,
                "reviewer_name": reviewer.display_name,
                "assignment_id": own.assignment_id,
                "assignment_version": own.assignment_version,
                "assignment_role": own.role,
                "assignment_state": own.state,
                "own_decision": own.decision,
                "primary_review_count": sum(
                    value.state == "submitted" for value in primaries
                ),
                "final_decision": (
                    outcome.final_decision if outcome is not None else None
                ),
                "resolution": outcome.resolution if outcome is not None else None,
                "finalized_at": (
                    outcome.finalized_at if outcome is not None else None
                ),
            }
            if own.role == "adjudicator" and own.state in {"assigned", "submitted"}:
                details["primary_reviews"] = [
                    {
                        "reviewer_id": value.reviewer_id,
                        "reviewer_name": value.reviewer_name,
                        "decision": value.decision,
                        "removal_reason": value.removal_reason,
                        "follow_up_category": value.follow_up_category,
                        "note": value.note,
                    }
                    for value in primaries
                    if value.state == "submitted"
                ]
            queue.append((item, details))
        return queue

    def workflow_summary(self, collection_id: str) -> dict[str, Any]:
        """Return aggregate progress for one managed or legacy collection."""
        collection = self.get_collection(collection_id)
        reviewers = self.list_reviewers()
        if collection.review_policy not in {
            MANAGED_REVIEW_POLICY,
            ALL_REVIEW_POLICY,
        }:
            return {
                "policy": collection.review_policy,
                "reviewers": [
                    {
                        "reviewer_id": reviewer.reviewer_id,
                        "display_name": reviewer.display_name,
                    }
                    for reviewer in reviewers
                ],
                "configured": False,
            }
        outcomes = self.list_outcomes(collection_id)
        assignments = self.list_assignments(collection_id)
        counts_by_reviewer = {}
        for reviewer in reviewers:
            states: dict[str, int] = {}
            for _item, details in self.reviewer_queue(
                collection_id,
                reviewer.reviewer_id,
            ):
                state = str(details["state"])
                states[state] = states.get(state, 0) + 1
            counts_by_reviewer[reviewer.reviewer_id] = states
        if collection.review_policy == ALL_REVIEW_POLICY:
            enrolled_reviewers = [
                reviewer
                for reviewer in reviewers
                if any(
                    assignment.reviewer_id == reviewer.reviewer_id
                    for assignment in assignments
                )
            ]
            proposals = self.list_geometry_proposals(collection_id)
            rounds = [
                {
                    "round_no": round_no,
                    "item_count": len({
                        assignment.item_id
                        for assignment in assignments
                        if assignment.round_no == round_no
                    }),
                    "assignment_count": sum(
                        assignment.round_no == round_no
                        for assignment in assignments
                    ),
                    "submitted": sum(
                        assignment.round_no == round_no
                        and assignment.state == "submitted"
                        for assignment in assignments
                    ),
                    "open": sum(
                        assignment.round_no == round_no
                        and assignment.state == "assigned"
                        for assignment in assignments
                    ),
                }
                for round_no in sorted({
                    assignment.round_no for assignment in assignments
                })
            ]
            initial_round = next(
                (round_state for round_state in rounds if round_state["round_no"] == 1),
                None,
            )
            latest_round_by_item = {
                item_id: max(
                    assignment.round_no
                    for assignment in assignments
                    if assignment.item_id == item_id
                )
                for item_id in {assignment.item_id for assignment in assignments}
            }
            outcome_rounds = {
                (outcome.item_id, outcome.round_no) for outcome in outcomes
            }
            disagreement_count = 0
            for item_id, round_no in latest_round_by_item.items():
                roster = [
                    assignment
                    for assignment in assignments
                    if assignment.item_id == item_id
                    and assignment.round_no == round_no
                    and assignment.state != "cancelled"
                ]
                if (
                    bool(roster)
                    and all(assignment.state == "submitted" for assignment in roster)
                    and (item_id, round_no) not in outcome_rounds
                ):
                    disagreement_count += 1
            return {
                "policy": collection.review_policy,
                "configured": True,
                "reviewers": [
                    {
                        "reviewer_id": reviewer.reviewer_id,
                        "display_name": reviewer.display_name,
                        "states": counts_by_reviewer.get(reviewer.reviewer_id, {}),
                        "proposals": {
                            state: sum(
                                proposal.reviewer_id == reviewer.reviewer_id
                                and proposal.state == state
                                for proposal in proposals
                            )
                            for state in (
                                "submitted", "accepted", "rejected", "superseded"
                            )
                        },
                    }
                    for reviewer in enrolled_reviewers
                ],
                "rounds": rounds,
                "initial_round_complete": bool(initial_round)
                and int(initial_round["open"]) == 0,
                "item_count": len({
                    assignment.item_id for assignment in assignments
                }),
                "assignment_count": len(assignments),
                "submitted": sum(
                    assignment.state == "submitted" for assignment in assignments
                ),
                "open": sum(
                    assignment.state == "assigned" for assignment in assignments
                ),
                "finalized": len(outcomes),
                "finalized_by_agreement": sum(
                    outcome.resolution == "agreement" for outcome in outcomes
                ),
                "finalized_by_majority": sum(
                    outcome.resolution == "adjudication" for outcome in outcomes
                ),
                "proposals": {
                    "total": len(proposals),
                    **{
                        state: sum(proposal.state == state for proposal in proposals)
                        for state in (
                            "submitted", "accepted", "rejected", "superseded"
                        )
                    },
                },
                "disagreements": disagreement_count,
            }
        return {
            "policy": collection.review_policy,
            "configured": True,
            "reviewers": [
                {
                    "reviewer_id": reviewer.reviewer_id,
                    "display_name": reviewer.display_name,
                    "states": counts_by_reviewer.get(reviewer.reviewer_id, {}),
                }
                for reviewer in reviewers
                if any(
                    assignment.reviewer_id == reviewer.reviewer_id
                    for assignment in assignments
                )
            ],
            "item_count": len({assignment.item_id for assignment in assignments}),
            "primary_submitted": sum(
                assignment.role == "primary" and assignment.state == "submitted"
                for assignment in assignments
            ),
            "finalized_by_agreement": sum(
                outcome.resolution == "agreement" for outcome in outcomes
            ),
            "finalized_by_adjudication": sum(
                outcome.resolution == "adjudication" for outcome in outcomes
            ),
            "awaiting_adjudication": sum(
                assignment.role == "adjudicator"
                and assignment.state == "assigned"
                for assignment in assignments
            ),
        }

    def _submit_all_reviewer_reviews(
        self,
        collection_id: str,
        reviewer_id: str,
        submissions: Sequence[dict[str, Any]],
        *,
        decision: str,
        removal_reason: str | None,
        follow_up_category: str | None,
        note: str | None,
    ) -> list[tuple[ReviewItem, dict[str, Any]]]:
        """Submit all-review decisions and resolve a completed roster by majority."""
        if not submissions:
            raise ValueError("At least one review assignment is required")
        item_ids = [str(value.get("item_id", "")) for value in submissions]
        if any(not item_id for item_id in item_ids) or len(set(item_ids)) != len(
            item_ids
        ):
            raise ValueError("Review item identifiers must be non-empty and unique")
        if decision not in {"include", "remove", "uncertain"}:
            raise ValueError("Decision must be include, remove, or uncertain")
        normalized_reason = (removal_reason or "").strip()
        if decision == "remove" and not normalized_reason:
            raise ValueError("A removal reason is required")
        normalized_category = (follow_up_category or "").strip() or None
        normalized_note = (note or "").strip() or None
        timestamp = _now()
        with self._connection(write=True) as connection:
            reviewer = connection.execute(
                "SELECT 1 FROM gr_reviewers WHERE reviewer_id = ? AND active = 1",
                (reviewer_id,),
            ).fetchone()
            if reviewer is None:
                raise ItemNotFoundError(f"Reviewer not found: {reviewer_id}")
            for submission in submissions:
                item_id = str(submission["item_id"])
                expected_assignment_version = int(
                    submission.get("assignment_version", 0)
                )
                assignment = connection.execute(
                    """
                    SELECT * FROM gr_review_assignments
                    WHERE collection_id = ? AND item_id = ?
                      AND reviewer_id = ?
                    ORDER BY round_no DESC LIMIT 1
                    """,
                    (collection_id, item_id, reviewer_id),
                ).fetchone()
                if assignment is None:
                    raise ItemNotFoundError(
                        f"Review assignment not found: {item_id}/{reviewer_id}"
                    )
                actual_version = int(assignment["assignment_version"])
                if actual_version != expected_assignment_version:
                    raise VersionConflictError(expected_assignment_version, actual_version)
                if assignment["state"] != "assigned":
                    raise ReviewRepositoryError(
                        f"Review assignment is not open: {item_id}"
                    )
                current = connection.execute(
                    """
                    SELECT * FROM gr_items
                    WHERE collection_id = ? AND item_id = ?
                    """,
                    (collection_id, item_id),
                ).fetchone()
                if current is None:
                    raise ItemNotFoundError(
                        f"Review item not found: {collection_id}/{item_id}"
                    )
                if int(current["version"]) != int(assignment["base_item_version"]):
                    raise ReviewRepositoryError(
                        f"Candidate geometry changed after assignment: {item_id}"
                    )
                connection.execute(
                    """
                    UPDATE gr_review_assignments
                    SET state = 'submitted', decision = ?, removal_reason = ?,
                        follow_up_category = ?, note = ?, submitted_at = ?,
                        assignment_version = assignment_version + 1
                    WHERE assignment_id = ? AND assignment_version = ?
                      AND state = 'assigned'
                    """,
                    (
                        decision,
                        normalized_reason or None,
                        normalized_category,
                        normalized_note,
                        timestamp,
                        int(assignment["assignment_id"]),
                        expected_assignment_version,
                    ),
                )
                connection.execute(
                    """
                    INSERT INTO gr_audit_events (
                        collection_id, item_id, action, version,
                        payload_json, created_at, actor_reviewer_id,
                        assignment_id
                    ) VALUES (?, ?, 'independent_review_submitted', NULL, ?, ?, ?, ?)
                    """,
                    (
                        collection_id,
                        item_id,
                        json.dumps(
                            {
                                "round_no": int(assignment["round_no"]),
                                "decision": decision,
                                "removal_reason": normalized_reason or None,
                                "follow_up_category": normalized_category,
                                "note": normalized_note,
                            },
                            sort_keys=True,
                        ),
                        timestamp,
                        reviewer_id,
                        int(assignment["assignment_id"]),
                    ),
                )
                roster = connection.execute(
                    """
                    SELECT a.* FROM gr_review_assignments AS a
                    JOIN gr_reviewers AS r ON r.reviewer_id = a.reviewer_id
                    WHERE a.collection_id = ? AND a.item_id = ?
                      AND a.round_no = ? AND a.state != 'cancelled'
                      AND r.active = 1
                    ORDER BY a.slot, a.reviewer_id
                    """,
                    (collection_id, item_id, int(assignment["round_no"])),
                ).fetchall()
                if not roster or any(
                    row["state"] != "submitted" for row in roster
                ):
                    continue
                counts = {
                    value: sum(row["decision"] == value for row in roster)
                    for value in ("include", "remove")
                }
                final_decision = next(
                    (
                        value
                        for value, count in counts.items()
                        if count > len(roster) / 2
                    ),
                    None,
                )
                if final_decision is None:
                    continue
                unique_decisions = {str(row["decision"]) for row in roster}
                resolution = (
                    "agreement" if len(unique_decisions) == 1 else "adjudication"
                )
                reasons = list(
                    dict.fromkeys(
                        str(row["removal_reason"])
                        for row in roster
                        if row["removal_reason"]
                    )
                )
                final_reason = (
                    " | ".join(reasons)
                    if final_decision == "remove"
                    else None
                )
                connection.execute(
                    """
                    INSERT INTO gr_review_outcomes (
                        collection_id, item_id, round_no, final_decision,
                        resolution, decided_by_assignment_id, removal_reason,
                        finalized_at
                    ) VALUES (?, ?, ?, ?, ?, NULL, ?, ?)
                    """,
                    (
                        collection_id,
                        item_id,
                        int(assignment["round_no"]),
                        final_decision,
                        resolution,
                        final_reason,
                        timestamp,
                    ),
                )
                properties = json.loads(str(current["properties_json"]))
                properties.pop("review_follow_up", None)
                properties.pop("review_follow_up_note", None)
                self._update_item(
                    connection,
                    collection_id,
                    item_id,
                    expected_version=int(current["version"]),
                    action=f"review_{resolution}",
                    changes={
                        "decision": final_decision,
                        "review_state": "reviewed",
                        "removal_reason": final_reason,
                        "properties_json": json.dumps(properties, sort_keys=True),
                    },
                    payload={
                        "resolution": resolution,
                        "round_no": int(assignment["round_no"]),
                        "reviewer_ids": [row["reviewer_id"] for row in roster],
                    },
                    timestamp=timestamp,
                )
        self._sync_after_mutation()
        selected = set(item_ids)
        return [
            value
            for value in self.reviewer_queue(collection_id, reviewer_id)
            if value[0].item_id in selected
        ]

    def submit_reviews(
        self,
        collection_id: str,
        reviewer_id: str,
        submissions: Sequence[dict[str, Any]],
        *,
        decision: str,
        removal_reason: str | None = None,
        follow_up_category: str | None = None,
        note: str | None = None,
    ) -> list[tuple[ReviewItem, dict[str, Any]]]:
        """Submit independent decisions and resolve agreement atomically."""
        if self.get_collection(collection_id).review_policy == ALL_REVIEW_POLICY:
            return self._submit_all_reviewer_reviews(
                collection_id,
                reviewer_id,
                submissions,
                decision=decision,
                removal_reason=removal_reason,
                follow_up_category=follow_up_category,
                note=note,
            )
        if not submissions:
            raise ValueError("At least one review assignment is required")
        item_ids = [str(value.get("item_id", "")) for value in submissions]
        if any(not item_id for item_id in item_ids) or len(set(item_ids)) != len(
            item_ids
        ):
            raise ValueError("Review item identifiers must be non-empty and unique")
        if decision not in {"include", "remove", "uncertain"}:
            raise ValueError("Decision must be include, remove, or uncertain")
        normalized_reason = (removal_reason or "").strip()
        if decision == "remove" and not normalized_reason:
            raise ValueError("A removal reason is required")
        normalized_category = (follow_up_category or "").strip() or None
        normalized_note = (note or "").strip() or None
        timestamp = _now()

        def finalize(
            connection: sqlite3.Connection,
            *,
            item_id: str,
            final_decision: str,
            resolution: str,
            reason: str | None,
            deciding_assignment_id: int | None,
            reviewer_ids: list[str],
        ) -> None:
            existing = connection.execute(
                """
                SELECT 1 FROM gr_review_outcomes
                WHERE collection_id = ? AND item_id = ? AND round_no = 1
                """,
                (collection_id, item_id),
            ).fetchone()
            if existing is not None:
                raise ReviewRepositoryError(f"Review is already finalized: {item_id}")
            connection.execute(
                """
                INSERT INTO gr_review_outcomes (
                    collection_id, item_id, round_no, final_decision,
                    resolution, decided_by_assignment_id, removal_reason,
                    finalized_at
                ) VALUES (?, ?, 1, ?, ?, ?, ?, ?)
                """,
                (
                    collection_id,
                    item_id,
                    final_decision,
                    resolution,
                    deciding_assignment_id,
                    reason,
                    timestamp,
                ),
            )
            current = connection.execute(
                """
                SELECT * FROM gr_items
                WHERE collection_id = ? AND item_id = ?
                """,
                (collection_id, item_id),
            ).fetchone()
            if current is None:
                raise ItemNotFoundError(
                    f"Review item not found: {collection_id}/{item_id}"
                )
            properties = json.loads(current["properties_json"])
            properties.pop("review_follow_up", None)
            properties.pop("review_follow_up_note", None)
            self._update_item(
                connection,
                collection_id,
                item_id,
                expected_version=int(current["version"]),
                action=f"review_{resolution}",
                changes={
                    "decision": final_decision,
                    "review_state": "reviewed",
                    "removal_reason": reason,
                    "properties_json": json.dumps(properties, sort_keys=True),
                },
                payload={
                    "resolution": resolution,
                    "reviewer_ids": reviewer_ids,
                    "deciding_assignment_id": deciding_assignment_id,
                },
                timestamp=timestamp,
            )

        with self._connection(write=True) as connection:
            collection = connection.execute(
                "SELECT * FROM gr_collections WHERE collection_id = ?",
                (collection_id,),
            ).fetchone()
            if collection is None:
                raise ItemNotFoundError(f"Collection not found: {collection_id}")
            if collection["review_policy"] != MANAGED_REVIEW_POLICY:
                raise ValueError("This collection does not use managed review")
            reviewer = connection.execute(
                """
                SELECT * FROM gr_reviewers
                WHERE reviewer_id = ? AND active = 1
                """,
                (reviewer_id,),
            ).fetchone()
            if reviewer is None:
                raise ItemNotFoundError(f"Reviewer not found: {reviewer_id}")
            for submission in submissions:
                item_id = str(submission["item_id"])
                expected_assignment_version = int(
                    submission.get("assignment_version", 0)
                )
                assignment = connection.execute(
                    """
                    SELECT * FROM gr_review_assignments
                    WHERE collection_id = ? AND item_id = ?
                      AND round_no = 1 AND reviewer_id = ?
                    """,
                    (collection_id, item_id, reviewer_id),
                ).fetchone()
                if assignment is None:
                    raise ItemNotFoundError(
                        f"Review assignment not found: {item_id}/{reviewer_id}"
                    )
                actual_assignment_version = int(assignment["assignment_version"])
                if actual_assignment_version != expected_assignment_version:
                    raise VersionConflictError(
                        expected_assignment_version,
                        actual_assignment_version,
                    )
                if assignment["state"] != "assigned":
                    raise ReviewRepositoryError(
                        f"Review assignment is not open: {item_id}"
                    )
                if assignment["role"] == "adjudicator" and decision == "uncertain":
                    raise ValueError("Adjudication requires include or remove")
                current = connection.execute(
                    """
                    SELECT version FROM gr_items
                    WHERE collection_id = ? AND item_id = ?
                    """,
                    (collection_id, item_id),
                ).fetchone()
                if current is None:
                    raise ItemNotFoundError(
                        f"Review item not found: {collection_id}/{item_id}"
                    )
                if int(current["version"]) != int(assignment["base_item_version"]):
                    raise ReviewRepositoryError(
                        f"Candidate geometry changed after assignment: {item_id}"
                    )
                cursor = connection.execute(
                    """
                    UPDATE gr_review_assignments
                    SET state = 'submitted', decision = ?, removal_reason = ?,
                        follow_up_category = ?, note = ?, submitted_at = ?,
                        assignment_version = assignment_version + 1
                    WHERE assignment_id = ? AND assignment_version = ?
                      AND state = 'assigned'
                    """,
                    (
                        decision,
                        normalized_reason or None,
                        normalized_category,
                        normalized_note,
                        timestamp,
                        int(assignment["assignment_id"]),
                        expected_assignment_version,
                    ),
                )
                if cursor.rowcount != 1:
                    raise VersionConflictError(
                        expected_assignment_version,
                        actual_assignment_version + 1,
                    )
                connection.execute(
                    """
                    INSERT INTO gr_audit_events (
                        collection_id, item_id, action, version,
                        payload_json, created_at, actor_reviewer_id,
                        assignment_id
                    ) VALUES (?, ?, ?, NULL, ?, ?, ?, ?)
                    """,
                    (
                        collection_id,
                        item_id,
                        (
                            "adjudication_submitted"
                            if assignment["role"] == "adjudicator"
                            else "primary_review_submitted"
                        ),
                        json.dumps(
                            {
                                "decision": decision,
                                "removal_reason": normalized_reason or None,
                                "follow_up_category": normalized_category,
                                "note": normalized_note,
                            },
                            sort_keys=True,
                        ),
                        timestamp,
                        reviewer_id,
                        int(assignment["assignment_id"]),
                    ),
                )
                if assignment["role"] == "adjudicator":
                    finalize(
                        connection,
                        item_id=item_id,
                        final_decision=decision,
                        resolution="adjudication",
                        reason=normalized_reason or None,
                        deciding_assignment_id=int(assignment["assignment_id"]),
                        reviewer_ids=[reviewer_id],
                    )
                    continue
                primaries = connection.execute(
                    """
                    SELECT * FROM gr_review_assignments
                    WHERE collection_id = ? AND item_id = ? AND round_no = 1
                      AND role = 'primary'
                    ORDER BY slot
                    """,
                    (collection_id, item_id),
                ).fetchall()
                if len(primaries) != 2 or any(
                    value["state"] != "submitted" for value in primaries
                ):
                    continue
                primary_decisions = {value["decision"] for value in primaries}
                if len(primary_decisions) == 1 and decision != "uncertain":
                    final_decision = str(primaries[0]["decision"])
                    reasons = list(
                        dict.fromkeys(
                            str(value["removal_reason"])
                            for value in primaries
                            if value["removal_reason"]
                        )
                    )
                    finalize(
                        connection,
                        item_id=item_id,
                        final_decision=final_decision,
                        resolution="agreement",
                        reason=" | ".join(reasons) or None,
                        deciding_assignment_id=None,
                        reviewer_ids=[value["reviewer_id"] for value in primaries],
                    )
                else:
                    adjudicator = connection.execute(
                        """
                        SELECT assignment_id FROM gr_review_assignments
                        WHERE collection_id = ? AND item_id = ? AND round_no = 1
                          AND role = 'adjudicator' AND state = 'blocked'
                        """,
                        (collection_id, item_id),
                    ).fetchone()
                    if adjudicator is None:
                        raise ReviewRepositoryError(
                            f"Adjudicator assignment is unavailable: {item_id}"
                        )
                    connection.execute(
                        """
                        UPDATE gr_review_assignments
                        SET state = 'assigned', assigned_at = ?,
                            assignment_version = assignment_version + 1
                        WHERE assignment_id = ? AND state = 'blocked'
                        """,
                        (timestamp, int(adjudicator["assignment_id"])),
                    )
                    connection.execute(
                        """
                        INSERT INTO gr_audit_events (
                            collection_id, item_id, action, version,
                            payload_json, created_at
                        ) VALUES (?, ?, 'review_disagreement', NULL, ?, ?)
                        """,
                        (
                            collection_id,
                            item_id,
                            json.dumps(
                                {
                                    "primary_assignment_ids": [
                                        int(value["assignment_id"])
                                        for value in primaries
                                    ],
                                    "adjudicator_assignment_id": int(
                                        adjudicator["assignment_id"]
                                    ),
                                },
                                sort_keys=True,
                            ),
                            timestamp,
                        ),
                    )
        self._sync_after_mutation()
        selected = set(item_ids)
        return [
            value
            for value in self.reviewer_queue(collection_id, reviewer_id)
            if value[0].item_id in selected
        ]

    def insert_items(
        self,
        collection_id: str,
        rows: Sequence[dict[str, Any]],
        *,
        action: str,
    ) -> list[ReviewItem]:
        """Insert items, initial versions, and audit events atomically."""
        self.get_collection(collection_id)
        timestamp = _now()
        with self._connection(write=True) as connection:
            try:
                for row in rows:
                    values = (
                        collection_id,
                        row["item_id"],
                        row["geometry_wkb"],
                        json.dumps(row["properties"], sort_keys=True),
                        row.get("source_id"),
                        row["decision"],
                        row["review_state"],
                        row["sort_key"],
                        timestamp,
                        timestamp,
                    )
                    connection.execute(
                        """
                        INSERT INTO gr_items (
                            collection_id, item_id, geometry_wkb, properties_json,
                            source_id, decision, review_state, removal_reason,
                            version, sort_key, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, NULL, 1, ?, ?, ?)
                        """,
                        values,
                    )
                    connection.execute(
                        """
                        INSERT INTO gr_item_versions (
                            collection_id, item_id, version, action, geometry_wkb,
                            properties_json, source_id, decision, review_state,
                            removal_reason, created_at
                        ) VALUES (?, ?, 1, ?, ?, ?, ?, ?, ?, NULL, ?)
                        """,
                        (
                            collection_id,
                            row["item_id"],
                            action,
                            row["geometry_wkb"],
                            json.dumps(row["properties"], sort_keys=True),
                            row.get("source_id"),
                            row["decision"],
                            row["review_state"],
                            timestamp,
                        ),
                    )
                    connection.execute(
                        """
                        INSERT INTO gr_audit_events (
                            collection_id, item_id, action, version,
                            payload_json, created_at
                        ) VALUES (?, ?, ?, 1, ?, ?)
                        """,
                        (
                            collection_id,
                            row["item_id"],
                            action,
                            json.dumps(
                                {
                                    "source_id": row.get("source_id"),
                                    "after": {
                                        "decision": row["decision"],
                                        "review_state": row["review_state"],
                                        "removal_reason": None,
                                        "version": 1,
                                    },
                                },
                                sort_keys=True,
                            ),
                            timestamp,
                        ),
                    )
            except sqlite3.IntegrityError as error:
                raise ReviewRepositoryError(
                    "An item identifier already exists in this collection"
                ) from error
        self._sync_after_mutation()
        return [self.get_item(collection_id, row["item_id"]) for row in rows]

    def get_item(self, collection_id: str, item_id: str) -> ReviewItem:
        """Return a review item or raise ``ItemNotFoundError``."""
        with self._connection() as connection:
            row = connection.execute(
                """
                SELECT i.*,
                       EXISTS (
                           SELECT 1 FROM gr_item_versions AS edited
                           WHERE edited.collection_id = i.collection_id
                             AND edited.item_id = i.item_id
                              AND edited.action IN (
                                  'geometry_edited',
                                  'geometry_proposal_materialized'
                              )
                       ) AS geometry_edited,
                       EXISTS (
                           SELECT 1 FROM gr_item_versions AS manual
                           WHERE manual.collection_id = i.collection_id
                             AND manual.item_id = i.item_id
                              AND manual.action IN (
                                  'manual_created',
                                  'new_proposal_materialized'
                              )
                       ) AS manually_created,
                        (
                            SELECT latest.action FROM gr_item_versions AS latest
                           WHERE latest.collection_id = i.collection_id
                             AND latest.item_id = i.item_id
                            ORDER BY latest.version DESC LIMIT 1
                        ) AS last_action,
                        (
                            SELECT latest.payload_json
                            FROM gr_audit_events AS latest
                            WHERE latest.collection_id = i.collection_id
                              AND latest.item_id = i.item_id
                              AND latest.version = i.version
                            ORDER BY latest.event_id DESC LIMIT 1
                        ) AS last_payload_json
                FROM gr_items AS i
                WHERE i.collection_id = ? AND i.item_id = ?
                """,
                (collection_id, item_id),
            ).fetchone()
        if row is None:
            raise ItemNotFoundError(
                f"Review item not found: {collection_id}/{item_id}"
            )
        return self._item(row)

    def list_items(
        self,
        collection_id: str,
        *,
        decision: str | None = None,
        review_state: str | None = None,
    ) -> list[ReviewItem]:
        """List items in spatial navigation order with optional filters."""
        self.get_collection(collection_id)
        clauses = ["i.collection_id = ?"]
        parameters: list[Any] = [collection_id]
        if decision is not None:
            clauses.append("i.decision = ?")
            parameters.append(decision)
        if review_state is not None:
            clauses.append("i.review_state = ?")
            parameters.append(review_state)
        query = (
            "SELECT i.*, "
            "EXISTS ("
            "SELECT 1 FROM gr_item_versions AS edited "
            "WHERE edited.collection_id = i.collection_id "
            "AND edited.item_id = i.item_id "
            "AND edited.action IN ('geometry_edited', "
            "'geometry_proposal_materialized')"
            ") AS geometry_edited, "
            "EXISTS ("
            "SELECT 1 FROM gr_item_versions AS manual "
            "WHERE manual.collection_id = i.collection_id "
            "AND manual.item_id = i.item_id "
            "AND manual.action IN ('manual_created', "
            "'new_proposal_materialized')"
            ") AS manually_created, "
            "(SELECT latest.action FROM gr_item_versions AS latest "
            "WHERE latest.collection_id = i.collection_id "
            "AND latest.item_id = i.item_id "
            "ORDER BY latest.version DESC LIMIT 1) AS last_action, "
            "(SELECT latest.payload_json FROM gr_audit_events AS latest "
            "WHERE latest.collection_id = i.collection_id "
            "AND latest.item_id = i.item_id "
            "AND latest.version = i.version "
            "ORDER BY latest.event_id DESC LIMIT 1) AS last_payload_json "
            "FROM gr_items AS i WHERE "
            + " AND ".join(clauses)
            + " ORDER BY i.sort_key, i.item_id"
        )
        with self._connection() as connection:
            rows = connection.execute(query, parameters).fetchall()
        return [self._item(row) for row in rows]

    def update_item(
        self,
        collection_id: str,
        item_id: str,
        *,
        expected_version: int,
        action: str,
        changes: dict[str, Any],
        payload: dict[str, Any] | None = None,
    ) -> ReviewItem:
        """Apply a compare-and-swap update with a complete immutable version."""
        return self.update_items(
            collection_id,
            [
                {
                    "item_id": item_id,
                    "expected_version": expected_version,
                    "action": action,
                    "changes": changes,
                    "payload": payload,
                }
            ],
        )[0]

    def update_items(
        self,
        collection_id: str,
        updates: Sequence[dict[str, Any]],
    ) -> list[ReviewItem]:
        """Apply audited compare-and-swap updates in one transaction."""
        if not updates:
            raise ValueError("At least one item update is required")
        item_ids = [str(update.get("item_id", "")) for update in updates]
        if any(not item_id for item_id in item_ids):
            raise ValueError("Every item update requires an item identifier")
        if len(set(item_ids)) != len(item_ids):
            raise ValueError("Item identifiers in one update must be unique")

        timestamp = _now()
        with self._connection(write=True) as connection:
            for update in updates:
                self._update_item(
                    connection,
                    collection_id,
                    str(update["item_id"]),
                    expected_version=int(update["expected_version"]),
                    action=str(update["action"]),
                    changes=dict(update["changes"]),
                    payload=update.get("payload"),
                    timestamp=timestamp,
                )
        self._sync_after_mutation()
        updated_by_id = {
            item.item_id: item for item in self.list_items(collection_id)
        }
        return [updated_by_id[item_id] for item_id in item_ids]

    @staticmethod
    def _update_item(
        connection: sqlite3.Connection,
        collection_id: str,
        item_id: str,
        *,
        expected_version: int,
        action: str,
        changes: dict[str, Any],
        payload: dict[str, Any] | None,
        timestamp: str,
        actor_reviewer_id: str | None = None,
    ) -> None:
        allowed = {
            "geometry_wkb",
            "properties_json",
            "source_id",
            "decision",
            "review_state",
            "removal_reason",
            "sort_key",
        }
        unknown = set(changes) - allowed
        if unknown or not changes:
            raise ValueError(f"Invalid item update fields: {sorted(unknown)}")
        current = connection.execute(
            """
            SELECT * FROM gr_items
            WHERE collection_id = ? AND item_id = ?
            """,
            (collection_id, item_id),
        ).fetchone()
        if current is None:
            raise ItemNotFoundError(
                f"Review item not found: {collection_id}/{item_id}"
            )
        actual_version = int(current["version"])
        if actual_version != expected_version:
            raise VersionConflictError(expected_version, actual_version)
        assignments = [f"{field} = ?" for field in changes]
        cursor = connection.execute(
            f"""
            UPDATE gr_items
            SET {', '.join(assignments)}, version = version + 1,
                updated_at = ?
            WHERE collection_id = ? AND item_id = ? AND version = ?
            """,
            [
                *changes.values(),
                timestamp,
                collection_id,
                item_id,
                expected_version,
            ],
        )
        if cursor.rowcount != 1:
            latest = connection.execute(
                """
                SELECT version FROM gr_items
                WHERE collection_id = ? AND item_id = ?
                """,
                (collection_id, item_id),
            ).fetchone()
            raise VersionConflictError(
                expected_version,
                int(latest["version"]) if latest is not None else -1,
            )
        new_version = expected_version + 1
        before = {
            "decision": current["decision"],
            "review_state": current["review_state"],
            "removal_reason": current["removal_reason"],
            "version": actual_version,
        }
        after = {
            "decision": changes.get("decision", current["decision"]),
            "review_state": changes.get(
                "review_state", current["review_state"]
            ),
            "removal_reason": changes.get(
                "removal_reason", current["removal_reason"]
            ),
            "version": new_version,
        }
        version_values = {
            "geometry_wkb": changes.get(
                "geometry_wkb", current["geometry_wkb"]
            ),
            "properties_json": changes.get(
                "properties_json", current["properties_json"]
            ),
            "source_id": changes.get("source_id", current["source_id"]),
            "decision": after["decision"],
            "review_state": after["review_state"],
            "removal_reason": after["removal_reason"],
        }
        connection.execute(
            """
            INSERT INTO gr_item_versions (
                collection_id, item_id, version, action, geometry_wkb,
                properties_json, source_id, decision, review_state,
                removal_reason, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                collection_id,
                item_id,
                new_version,
                action,
                version_values["geometry_wkb"],
                version_values["properties_json"],
                version_values["source_id"],
                version_values["decision"],
                version_values["review_state"],
                version_values["removal_reason"],
                timestamp,
            ),
        )
        event_payload = {
            **(payload or {}),
            "before": before,
            "after": after,
            "geometry_changed": "geometry_wkb" in changes,
        }
        connection.execute(
            """
            INSERT INTO gr_audit_events (
                collection_id, item_id, action, version,
                payload_json, created_at, actor_reviewer_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                collection_id,
                item_id,
                action,
                new_version,
                json.dumps(event_payload, sort_keys=True),
                timestamp,
                actor_reviewer_id,
            ),
        )

    def list_versions(
        self,
        collection_id: str,
        *,
        item_id: str | None = None,
    ) -> list[ReviewVersion]:
        """List immutable item versions in creation order."""
        self.get_collection(collection_id)
        query = "SELECT * FROM gr_item_versions WHERE collection_id = ?"
        parameters: list[Any] = [collection_id]
        if item_id is not None:
            query += " AND item_id = ?"
            parameters.append(item_id)
        query += " ORDER BY item_id, version"
        with self._connection() as connection:
            rows = connection.execute(query, parameters).fetchall()
        return [self._version(row) for row in rows]

    def list_audit_events(
        self,
        collection_id: str,
        *,
        item_id: str | None = None,
    ) -> list[AuditEvent]:
        """List immutable audit events in creation order."""
        self.get_collection(collection_id)
        query = "SELECT * FROM gr_audit_events WHERE collection_id = ?"
        parameters: list[Any] = [collection_id]
        if item_id is not None:
            query += " AND item_id = ?"
            parameters.append(item_id)
        query += " ORDER BY event_id"
        with self._connection() as connection:
            rows = connection.execute(query, parameters).fetchall()
        return [
            AuditEvent(
                event_id=int(row["event_id"]),
                collection_id=row["collection_id"],
                item_id=row["item_id"],
                action=row["action"],
                version=(
                    int(row["version"])
                    if row["version"] is not None
                    else None
                ),
                payload=json.loads(row["payload_json"]),
                created_at=row["created_at"],
                actor_reviewer_id=(
                    row["actor_reviewer_id"]
                    if "actor_reviewer_id" in set(row.keys())
                    else None
                ),
                assignment_id=(
                    int(row["assignment_id"])
                    if "assignment_id" in set(row.keys())
                    and row["assignment_id"] is not None
                    else None
                ),
            )
            for row in rows
        ]

    def _sync_after_mutation(self) -> None:
        if self.defer_layer_sync:
            self._review_layers_dirty = True
            return
        self._sync_review_layers()

    def flush_review_layers(self) -> None:
        """Synchronize deferred GIS mirror layers with canonical review tables."""
        if self._review_layers_dirty:
            self._sync_review_layers()

    def _sync_review_layers(self) -> None:
        """Mirror current and historical state as normal GeoPackage layers."""
        collections = self.list_collections()
        if not collections:
            return
        working_crs = collections[0].working_crs
        if any(item.working_crs != working_crs for item in collections):
            raise ReviewRepositoryError(
                "Review collections in one GeoPackage must share a working CRS"
            )
        current_items = [
            item
            for collection in collections
            for item in self.list_items(collection.collection_id)
        ]
        versions = [
            item
            for collection in collections
            for item in self.list_versions(collection.collection_id)
        ]
        self._write_feature_layer(
            "review_items",
            current_items,
            working_crs,
            historical=False,
        )
        self._write_feature_layer(
            "review_history",
            versions,
            working_crs,
            historical=True,
        )
        self._review_layers_dirty = False

    def _write_feature_layer(
        self,
        layer: str,
        records: Sequence[ReviewItem] | Sequence[ReviewVersion],
        crs: str,
        *,
        historical: bool,
    ) -> None:
        layers = fiona.listlayers(self.path)
        if layer in layers:
            fiona.remove(self.path, layer=layer, driver="GPKG")
        properties: dict[str, str] = {
            "collection_id": "str",
            "item_id": "str",
            "source_id": "str",
            "decision": "str",
            "state": "str",
            "reason": "str",
            "version": "int",
            "properties": "str",
            "created_at": "str",
        }
        if historical:
            properties["action"] = "str"
        else:
            properties["updated_at"] = "str"

        def feature_record(
            record: ReviewItem | ReviewVersion,
        ) -> dict[str, Any]:
            values: dict[str, Any] = {
                "collection_id": record.collection_id,
                "item_id": record.item_id,
                "source_id": record.source_id or "",
                "decision": record.decision,
                "state": record.review_state,
                "reason": record.removal_reason or "",
                "version": record.version,
                "properties": json.dumps(
                    record.properties,
                    sort_keys=True,
                    ensure_ascii=False,
                ),
                "created_at": record.created_at,
            }
            if historical:
                values["action"] = record.action
            else:
                values["updated_at"] = record.updated_at
            return {
                "geometry": mapping(record.geometry),
                "properties": values,
            }

        with fiona.open(
            self.path,
            mode="w",
            driver="GPKG",
            layer=layer,
            crs=crs,
            schema={"geometry": "Unknown", "properties": properties},
        ) as destination:
            destination.writerecords(feature_record(record) for record in records)
