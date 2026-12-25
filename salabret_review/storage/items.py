"""Collections, versioned review items, audit history and GIS mirrors."""

from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from typing import Any, Iterator, Sequence
import fiona
from shapely import from_wkb
from shapely.geometry import mapping
from shapely.geometry.base import BaseGeometry
from ..models import AuditEvent, Collection, ReviewItem, ReviewVersion

from .base import ItemNotFoundError, ReviewRepositoryError, VersionConflictError, _now
from .base import ReviewDatabase


_CURRENT_GEOMETRY_EDITED = """
EXISTS (
    SELECT 1 FROM gr_item_versions AS initial
    WHERE initial.collection_id = i.collection_id AND initial.item_id = i.item_id
      AND initial.version = 1
      AND (initial.action = 'geometry_split_part' OR initial.geometry_wkb <> i.geometry_wkb)
)
"""


class ItemStore(ReviewDatabase):
    """Collections, versioned review items, audit history and GIS mirrors."""

    @staticmethod
    def _require_single_write(connection: sqlite3.Connection, collection_id: str) -> None:
        """Prevent an individual write racing with the start of a team review."""
        collection = connection.execute(
            "SELECT review_policy FROM gr_collections WHERE collection_id = ?",
            (collection_id,),
        ).fetchone()
        if collection is None:
            raise ItemNotFoundError(f"Collection not found: {collection_id}")
        if collection["review_policy"] != "single":
            raise ReviewRepositoryError("This collection uses independent review assignments")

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

    def insert_items(
        self,
        collection_id: str,
        rows: Sequence[dict[str, Any]],
        *,
        action: str,
    ) -> list[ReviewItem]:
        """Insert items, initial versions, and audit events atomically."""
        timestamp = _now()
        with self._connection(write=True) as connection:
            self._require_single_write(connection, collection_id)
            try:
                for row in rows:
                    self._insert_item(connection, collection_id, row, action, timestamp)
            except sqlite3.IntegrityError as error:
                raise ReviewRepositoryError(
                    "An item identifier already exists in this collection"
                ) from error
        self._sync_after_mutation()
        return [self.get_item(collection_id, row["item_id"]) for row in rows]

    @staticmethod
    def _insert_item(
        connection: sqlite3.Connection,
        collection_id: str,
        row: dict[str, Any],
        action: str,
        timestamp: str,
    ) -> None:
        identity = (collection_id, row["item_id"])
        snapshot = (
            row["geometry_wkb"], json.dumps(row["properties"], sort_keys=True),
            row.get("source_id"), row["decision"], row["review_state"], row.get("removal_reason"),
        )
        connection.execute(
            """
            INSERT INTO gr_items (
                collection_id, item_id, geometry_wkb, properties_json, source_id,
                decision, review_state, removal_reason, version, sort_key, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?)
            """,
            (*identity, *snapshot, row["sort_key"], timestamp, timestamp),
        )
        connection.execute(
            """
            INSERT INTO gr_item_versions (
                collection_id, item_id, version, action, geometry_wkb, properties_json,
                source_id, decision, review_state, removal_reason, created_at
            ) VALUES (?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (*identity, action, *snapshot, timestamp),
        )
        payload = {
            **row.get("payload", {}),
            "source_id": row.get("source_id"),
            "after": {
                "decision": row["decision"], "review_state": row["review_state"],
                "removal_reason": row.get("removal_reason"), "version": 1,
            },
        }
        connection.execute(
            """
            INSERT INTO gr_audit_events (
                collection_id, item_id, action, version, payload_json, created_at, actor_reviewer_id
            ) VALUES (?, ?, ?, 1, ?, ?, ?)
            """,
            (*identity, action, json.dumps(payload, sort_keys=True), timestamp, row.get("actor_reviewer_id")),
        )

    def get_item(self, collection_id: str, item_id: str) -> ReviewItem:
        """Return a review item or raise ``ItemNotFoundError``."""
        with self._connection() as connection:
            row = connection.execute(
                f"""
                SELECT i.*,
                       {_CURRENT_GEOMETRY_EDITED} AS geometry_edited,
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
            f"{_CURRENT_GEOMETRY_EDITED} AS geometry_edited, "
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
        *,
        split_parts: Sequence[dict[str, Any]] = (),
        expected_undo_target: Sequence[tuple[str, int]] | None = None,
    ) -> list[ReviewItem]:
        """Apply audited updates and any new split parts in one transaction."""
        if not updates:
            raise ValueError("At least one item update is required")
        item_ids = [str(update.get("item_id", "")) for update in updates]
        if any(not item_id for item_id in item_ids):
            raise ValueError("Every item update requires an item identifier")
        if len(set(item_ids)) != len(item_ids):
            raise ValueError("Item identifiers in one update must be unique")

        timestamp = _now()
        change_id = uuid.uuid4().hex
        with self._connection(write=True) as connection:
            self._require_single_write(connection, collection_id)
            if expected_undo_target is not None and (
                set(self._latest_undo_target(connection, collection_id))
                != set(expected_undo_target)
            ):
                raise ReviewRepositoryError("L’última decisió ha canviat. Torna a prémer Desfés.")
            for update in updates:
                self._update_item(
                    connection,
                    collection_id,
                    str(update["item_id"]),
                    expected_version=int(update["expected_version"]),
                    action=str(update["action"]),
                    changes=dict(update["changes"]),
                    payload={**(update.get("payload") or {}), "review_change_id": change_id},
                    timestamp=timestamp,
                )
            for part in split_parts:
                self._insert_item(connection, collection_id, part, "geometry_split_part", timestamp)
        item_ids.extend(part["item_id"] for part in split_parts)
        self._sync_after_mutation()
        updated_by_id = {
            item.item_id: item for item in self.list_items(collection_id)
        }
        return [updated_by_id[item_id] for item_id in item_ids]

    def latest_undo_target(self, collection_id: str) -> list[tuple[str, int]]:
        """Find the latest effective decision or edit and its current item versions."""
        with self._connection() as connection:
            return self._latest_undo_target(connection, collection_id)

    @staticmethod
    def _latest_undo_target(
        connection: sqlite3.Connection, collection_id: str,
    ) -> list[tuple[str, int]]:
        # Older batches share a timestamp; new batches carry an explicit audit ID.
        rows = connection.execute(
            """
            WITH RECURSIVE versions(item_id, current_version, effective_version) AS (
                SELECT item_id, version, version
                FROM gr_items WHERE collection_id = :collection AND version > 1
                UNION ALL
                SELECT v.item_id, v.current_version, json_extract(e.payload_json, '$.target_version')
                FROM versions AS v JOIN gr_audit_events AS e
                  ON e.collection_id = :collection AND e.item_id = v.item_id
                 AND e.version = v.effective_version AND e.action = 'undone'
                WHERE json_type(e.payload_json, '$.target_version') = 'integer'
                  AND json_extract(e.payload_json, '$.target_version') BETWEEN 2 AND v.effective_version - 1
            ), decisions AS (
                SELECT v.item_id, v.current_version, e.event_id, e.created_at,
                       json_extract(e.payload_json, '$.review_change_id') AS change_id
                FROM versions AS v JOIN gr_audit_events AS e
                  ON e.collection_id = :collection AND e.item_id = v.item_id
                 AND e.version = v.effective_version
                WHERE e.action IN ('accepted', 'removed', 'restored', 'flagged_for_follow_up',
                                   'geometry_edited', 'geometry_split')
            ), latest AS (
                SELECT * FROM decisions ORDER BY event_id DESC LIMIT 1
            )
            SELECT d.item_id, d.current_version
            FROM decisions AS d JOIN latest AS l
              ON d.change_id = l.change_id
              OR (d.change_id IS NULL AND l.change_id IS NULL AND d.created_at = l.created_at)
            ORDER BY d.event_id
            """,
            {"collection": collection_id},
        ).fetchall()
        return [(row["item_id"], row["current_version"]) for row in rows]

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

    def list_original_geometries(
        self, collection_id: str,
    ) -> list[tuple[str, BaseGeometry, list[str]]]:
        """Return imported contours once, with the IDs of their split descendants."""
        with self._connection() as connection:
            rows = connection.execute(
                """
                SELECT item_id, action,
                       CASE WHEN action = 'imported' THEN geometry_wkb END AS geometry,
                       CASE WHEN action = 'geometry_split_part'
                            THEN json_extract(properties_json, '$.split_from_item_id')
                       END AS parent
                FROM gr_item_versions
                WHERE collection_id = ? AND version = 1
                  AND action IN ('imported', 'geometry_split_part')
                ORDER BY item_id
                """,
                (collection_id,),
            ).fetchall()
        originals = {
            row["item_id"]: (from_wkb(row["geometry"]), [row["item_id"]])
            for row in rows if row["action"] == "imported"
        }
        parents = {row["item_id"]: row["parent"] for row in rows if row["parent"]}
        for item_id, parent in parents.items():
            visited = {item_id}
            while parent in parents and parent not in visited:
                visited.add(parent)
                parent = parents[parent]
            if parent in originals:
                originals[parent][1].append(item_id)
        return [
            (item_id, geometry, related)
            for item_id, (geometry, related) in originals.items()
        ]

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
        if not self.defer_layer_sync:
            self.flush_review_layers()

    @contextmanager
    def read_gis_layers(self) -> Iterator[None]:
        """Read GIS layers without racing the schema changes during synchronization."""
        with self._review_sync_lock:
            yield

    def _review_layer_revisions(self) -> tuple[int, int]:
        with self._connection() as connection:
            latest, synchronized = connection.execute(
                """
                SELECT COALESCE((SELECT MAX(event_id) FROM gr_audit_events), 0),
                       COALESCE((SELECT event_id FROM gr_review_layer_sync WHERE id = 1), -1)
                """
            ).fetchone()
        return latest, synchronized

    def flush_review_layers(self) -> None:
        """Synchronize deferred GIS mirror layers with canonical review tables."""
        with self._review_sync_lock:
            latest, synchronized = self._review_layer_revisions()
            if latest == synchronized:
                return
            self._sync_review_layers()
            with self._connection(write=True) as connection:
                connection.execute(
                    "INSERT OR REPLACE INTO gr_review_layer_sync (id, event_id) VALUES (1, ?)",
                    (latest,),
                )

    def save_status(self) -> dict[str, bool]:
        """Check committed audit history against the GIS mirrors and the SQLite WAL."""
        latest, synchronized = self._review_layer_revisions()
        try:
            wal_pending = self.path.with_name(f"{self.path.name}-wal").stat().st_size > 0
        except FileNotFoundError:
            wal_pending = False
        return {"layers_pending": latest != synchronized, "wal_pending": wal_pending}

    def synchronize_review(self) -> dict[str, bool]:
        """Flush the GIS mirrors and checkpoint any WAL without removing sidecars."""
        with self._review_sync_lock:
            self.flush_review_layers()
            with self._connection() as connection:
                connection.execute("PRAGMA synchronous = FULL")
                connection.execute("PRAGMA busy_timeout = 1000")
                blocked, _, _ = connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
            status = self.save_status()
            if blocked:
                status["wal_pending"] = True
            return status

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

    def record_geojson_export(self, collection_id: str, attribution: dict[str, Any]) -> None:
        """Add a collection-level receipt without changing a mask, version or review decision."""
        with self._connection(write=True) as db:
            db.execute('''INSERT INTO gr_audit_events (collection_id, action, payload_json, created_at)
                          VALUES (?, 'geojson_exported', ?, ?)''',
                       (collection_id, json.dumps(attribution, ensure_ascii=False), attribution['exported_at']))
