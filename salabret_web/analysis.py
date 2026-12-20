"""Aggregate read-only statistics from a portable review GeoPackage."""

from __future__ import annotations

from collections import Counter
from contextlib import closing
from pathlib import Path
from typing import Any
import math
import sqlite3

from salabret_pipeline.project import run_operators

from .statistics.evidence import (
    _decision,
    _distribution,
    _evidence_scores,
    _has_follow_up,
    _is_follow_up_action,
    _model_consensus_statistics,
)
from .statistics.model_review import (
    model_review_group,
    model_review_outcome,
    model_review_statistics,
    recorded_duplicate_policy,
)
from .statistics.performance import _duration_projection, _performance
from .statistics.rounds import _review_workflow_statistics
from .statistics.values import (
    _area,
    _fingerprint,
    _finite_number,
    _json_mapping,
    _json_safe,
    _json_value,
    _optional_text,
    _sum_area,
)


_REQUIRED_COLUMNS = {
    "gr_collections": {"collection_id", "purpose"},
    "gr_items": {
        "collection_id",
        "item_id",
        "properties_json",
        "decision",
        "review_state",
        "removal_reason",
        "version",
    },
    "gr_item_versions": {
        "collection_id",
        "item_id",
        "version",
        "action",
    },
    "gr_audit_events": {
        "event_id",
        "collection_id",
        "item_id",
        "action",
        "version",
        "created_at",
    },
}


_GRADES = ("green", "orange", "red", "none")


_DECISIONS = ("accepted", "removed", "pending")


_PROVENANCE = ("original", "edited", "manual")


def _read_metadata(
    connection: sqlite3.Connection,
    tables: set[str],
) -> dict[str, Any]:
    if "run_metadata" not in tables:
        return {}
    columns = {
        str(row[1])
        for row in connection.execute("PRAGMA table_info(run_metadata)")
    }
    if not {"section", "value_json"}.issubset(columns):
        return {}
    return {
        str(row["section"]): _json_value(row["value_json"])
        for row in connection.execute(
            "SELECT section, value_json FROM run_metadata"
        )
    }


def _statistics(connection: sqlite3.Connection) -> dict[str, Any]:
    tables = {
        str(row[0])
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        )
    }
    missing_tables = set(_REQUIRED_COLUMNS) - tables
    if missing_tables:
        missing = ", ".join(sorted(missing_tables))
        raise ValueError(f"Invalid review GeoPackage: missing tables: {missing}")
    table_columns = {}
    for table, required in _REQUIRED_COLUMNS.items():
        columns = {
            str(row[1])
            for row in connection.execute(f"PRAGMA table_info({table})")
        }
        table_columns[table] = columns
        missing_columns = required - columns
        if missing_columns:
            missing = ", ".join(sorted(missing_columns))
            raise ValueError(
                f"Invalid review GeoPackage: {table} is missing columns: {missing}"
            )

    mask_collection_count = int(
        connection.execute(
            "SELECT COUNT(*) FROM gr_collections WHERE purpose = 'mask_output'"
        ).fetchone()[0]
    )
    if mask_collection_count == 0:
        raise ValueError("Review GeoPackage has no mask_output collection")

    rows = connection.execute(
        """
        SELECT i.collection_id, i.item_id, i.properties_json, i.decision,
               i.review_state, i.removal_reason, i.version,
               EXISTS (
                   SELECT 1 FROM gr_item_versions AS edited
                   WHERE edited.collection_id = i.collection_id
                     AND edited.item_id = i.item_id
                      AND edited.action IN ('geometry_edited', 'geometry_proposal_materialized')
               ) AS edited,
               EXISTS (
                   SELECT 1 FROM gr_item_versions AS manual
                   WHERE manual.collection_id = i.collection_id
                     AND manual.item_id = i.item_id
                      AND manual.action IN ('manual_created', 'new_proposal_materialized')
               ) AS manual,
               (
                   SELECT audit.action FROM gr_audit_events AS audit
                   WHERE audit.collection_id = i.collection_id
                     AND audit.item_id = i.item_id
                   ORDER BY audit.event_id DESC LIMIT 1
               ) AS latest_audit_action,
               (
                   SELECT current.action FROM gr_item_versions AS current
                   WHERE current.collection_id = i.collection_id
                     AND current.item_id = i.item_id
                     AND current.version = i.version
                   LIMIT 1
               ) AS current_version_action
        FROM gr_items AS i
        JOIN gr_collections AS collection
          ON collection.collection_id = i.collection_id
        WHERE collection.purpose = 'mask_output'
        """
    ).fetchall()

    grade_counts = {grade: 0 for grade in _GRADES}
    decision_matrix = {
        grade: {decision: 0 for decision in _DECISIONS} for grade in _GRADES
    }
    removal_reasons: Counter[str] = Counter()
    active_areas: list[float] = []
    accepted_areas: list[float] = []
    reviewed_areas: list[float] = []
    known_area_count = 0
    pending = 0
    accepted = 0
    removed = 0
    follow_up = 0
    edited = 0
    manual = 0
    provenance_counts = {name: 0 for name in _PROVENANCE}
    provenance_matrix = {
        name: {decision: 0 for decision in _DECISIONS} for name in _PROVENANCE
    }
    provenance_areas: dict[str, list[float]] = {
        name: [] for name in _PROVENANCE
    }
    evidence_scores = _evidence_scores(connection, tables)
    confidence_values: dict[tuple[str, str, str], dict[str, Any]] = {}
    model_counts: dict[tuple[str, str], Counter[str]] = {}
    accepted_edits: dict[tuple[str, str], tuple[str, str]] = {}

    for row in rows:
        properties = _json_mapping(row["properties_json"])
        raw_grade = str(
            properties.get("automatic_consensus_grade", "")
        ).strip().lower()
        grade = raw_grade if raw_grade in _GRADES[:-1] else "none"
        grade_counts[grade] += 1
        human_decision = _decision(row)
        decision_matrix[grade][human_decision] += 1

        is_pending = str(row["review_state"]) == "pending"
        is_removed = str(row["decision"]) == "remove"
        if is_pending:
            pending += 1
        elif is_removed:
            removed += 1
        else:
            accepted += 1

        if is_pending and not is_removed and (
            _has_follow_up(properties)
            or _is_follow_up_action(row["latest_audit_action"])
            or _is_follow_up_action(row["current_version_action"])
        ):
            follow_up += 1
        edited += int(bool(row["edited"]))
        manual += int(bool(row["manual"]))
        provenance = "original"
        if bool(row["manual"]):
            provenance = "manual"
        elif bool(row["edited"]):
            provenance = "edited"
        provenance_counts[provenance] += 1
        provenance_matrix[provenance][human_decision] += 1
        group = model_review_group(properties, provenance)
        outcome = model_review_outcome(human_decision, provenance, row["removal_reason"])
        model_counts.setdefault(group, Counter())[outcome] += 1
        if outcome == "accepted_edited":
            accepted_edits[row["collection_id"], row["item_id"]] = group

        area = _area(properties)
        if area is not None:
            known_area_count += 1
            provenance_areas[provenance].append(area)
            if not is_removed:
                active_areas.append(area)
                if not is_pending:
                    accepted_areas.append(area)
            if not is_pending:
                reviewed_areas.append(area)

        if is_removed and row["removal_reason"] is not None:
            for reason in str(row["removal_reason"]).split(";"):
                normalized = reason.strip()
                if normalized:
                    removal_reasons[normalized] += 1

        item_scores: dict[tuple[str, str, str], float] = {}
        consensus_ids = properties.get("consensus_ids", [])
        if isinstance(consensus_ids, list):
            for consensus_id in consensus_ids:
                for key, score in evidence_scores.get(str(consensus_id), {}).items():
                    item_scores[key] = max(item_scores.get(key, -math.inf), score)
        raw_model_scores = properties.get("model_scores", {})
        if isinstance(raw_model_scores, dict):
            for model, raw_score in raw_model_scores.items():
                score = _finite_number(raw_score)
                if score is not None:
                    item_scores[(str(model), "score", "item_properties")] = score
        for series_key, score in item_scores.items():
            values = confidence_values.setdefault(
                series_key,
                {
                    "overall": [],
                    "by_human_decision": {
                        decision: [] for decision in _DECISIONS
                    },
                    "by_provenance": {name: [] for name in _PROVENANCE},
                },
            )
            values["overall"].append(score)
            values["by_human_decision"][human_decision].append(score)
            values["by_provenance"][provenance].append(score)

    audit_rows = connection.execute(
        """
        SELECT audit.action, audit.created_at
        FROM gr_audit_events AS audit
        JOIN gr_collections AS collection
          ON collection.collection_id = audit.collection_id
        WHERE collection.purpose = 'mask_output'
        ORDER BY audit.event_id
        """
    ).fetchall()
    action_counts = Counter(str(row["action"]) for row in audit_rows)
    metadata = _read_metadata(connection, tables)
    project_metadata = metadata.get("project", {})
    run_metadata = metadata.get("run", {})
    try:
        operators = list(run_operators(run_metadata))
    except ValueError:
        operators = []
    total = len(rows)
    confidence_distributions = [
        {
            "model": series_key[0],
            "metric": series_key[1],
            "source": series_key[2],
            "aggregation": (
                "maximum score across detections linked through consensus"
                if series_key[2] == "linked_detections"
                else "score stored directly on the review item"
            ),
            "coverage": {
                "with_score": len(values["overall"]),
                "without_score": total - len(values["overall"]),
            },
            "overall": _distribution(values["overall"]),
            "by_human_decision": {
                name: _distribution(group)
                for name, group in values["by_human_decision"].items()
            },
            "by_provenance": {
                name: _distribution(group)
                for name, group in values["by_provenance"].items()
            },
        }
        for series_key, values in sorted(confidence_values.items())
    ]

    source_metadata = metadata.get("source", {})
    region = {'region': source_metadata['region']} if source_metadata.get('region') else {}
    imagery_metadata = metadata.get("imagery", {})
    samples_metadata = metadata.get("samples", [])
    samples = samples_metadata if isinstance(samples_metadata, list) else []
    source_selection_fingerprint = _fingerprint(
        {
            "layer": source_metadata.get("layer"),
            "source_crs": source_metadata.get("source_crs"),
            "target_crs": source_metadata.get("target_crs"),
            "filters": source_metadata.get("filters"),
            **region,
            "selection_strategy": source_metadata.get("selection_strategy"),
            "selection_count": source_metadata.get("selection_count"),
            "random_seed": source_metadata.get("random_seed"),
            "stratify_by": source_metadata.get("stratify_by"),
            "samples": [
                {
                    key: sample.get(key)
                    for key in (
                        "sample_id",
                        "source_fids",
                        "source_seed_ids",
                        "points",
                    )
                }
                for sample in samples
                if isinstance(sample, dict)
            ],
        }
    ) if samples else None
    imagery_configuration_fingerprint = _fingerprint(
        {
            "config": imagery_metadata,
            "samples": [
                {
                    "sample_id": sample.get("sample_id"),
                    "imagery": sample.get("imagery"),
                }
                for sample in samples
                if isinstance(sample, dict)
            ],
        }
    ) if imagery_metadata and samples else None

    return {
        "summary": {
            "total": total,
            "pending": pending,
            "accepted": accepted,
            "removed": removed,
            "follow_up": follow_up,
            "edited": edited,
            "manual": manual,
            "reviewed_percent": (
                round(100.0 * (accepted + removed) / total, 2) if total else 0.0
            ),
            "active_area_m2": _sum_area(active_areas),
            "accepted_area_m2": _sum_area(accepted_areas),
            "accepted_area_known_count": len(accepted_areas),
            "reviewed_area_m2": _sum_area(reviewed_areas),
            "area_known_count": known_area_count,
            "area_missing_count": total - known_area_count,
        },
        "automatic_grades": {
            "counts": grade_counts,
            "decision_matrix": decision_matrix,
        },
        "provenance": {
            "counts": provenance_counts,
            "decision_matrix": provenance_matrix,
            "area_m2": {
                name: _sum_area(values)
                for name, values in provenance_areas.items()
            },
        },
        "confidence_distributions": {"series": confidence_distributions},
        "duplicate_policy": recorded_duplicate_policy(metadata.get("consolidation")),
        "model_review": model_review_statistics(
            connection, table_columns, model_counts, accepted_edits,
        ),
        "removal_reasons": dict(sorted(removal_reasons.items())),
        "audit": {
            "event_count": len(audit_rows),
            "first_event_at": (
                _optional_text(audit_rows[0]["created_at"]) if audit_rows else None
            ),
            "last_event_at": (
                _optional_text(audit_rows[-1]["created_at"]) if audit_rows else None
            ),
            "action_counts": dict(sorted(action_counts.items())),
        },
        "run": {
            "project_slug": _optional_text(project_metadata.get("slug")),
            "project_name": _optional_text(project_metadata.get("name")),
            "run_id": _optional_text(run_metadata.get("run_id")),
            "run_kind": _optional_text(run_metadata.get("run_kind")),
            "created_at": _optional_text(run_metadata.get("created_at")),
            "started_at": _optional_text(run_metadata.get("started_at")),
            "completed_at": _optional_text(run_metadata.get("completed_at")),
            "duration_s": _finite_number(run_metadata.get("duration_s")),
            "prepare_only": (
                run_metadata.get("prepare_only")
                if isinstance(run_metadata.get("prepare_only"), bool)
                else None
            ),
            "operators": operators,
            "device_requested": _optional_text(
                run_metadata.get("device_requested")
            ),
            "git_revision": _optional_text(run_metadata.get("git_revision")),
            "models_requested": _json_safe(
                run_metadata.get("models_requested", [])
            ),
        },
        "experiment": {
            **region,
            "source_sha256": _optional_text(source_metadata.get("sha256")),
            "source_selection_sha256": source_selection_fingerprint,
            "source_layer": _optional_text(source_metadata.get("layer")),
            "source_crs": _optional_text(source_metadata.get("source_crs")),
            "selection_strategy": _optional_text(
                source_metadata.get("selection_strategy")
            ),
            "selection_count": _json_safe(
                source_metadata.get("selection_count")
            ),
            "selected_seed_count": _json_safe(
                source_metadata.get("selected_seed_count")
            ),
            "analysis_unit_count": _json_safe(
                source_metadata.get("analysis_unit_count")
            ),
            "random_seed": _json_safe(source_metadata.get("random_seed")),
            "imagery_source": _optional_text(imagery_metadata.get("source")),
            "imagery_provider": _optional_text(imagery_metadata.get("provider")),
            "imagery_product": _optional_text(imagery_metadata.get("product")),
            "imagery_year": _json_safe(imagery_metadata.get("year")),
            "imagery_configuration_sha256": imagery_configuration_fingerprint,
        },
        "outputs": {
            key: _json_safe(value)
            for key, value in metadata.get("outputs", {}).items()
            if key in {"counts", "crs"}
        },
        "hardware": _json_safe(metadata.get("hardware", {})),
        "performance": _performance(metadata),
        "duration_projection": _duration_projection(metadata),
        "model_consensus": _model_consensus_statistics(
            connection,
            tables,
            rows,
            metadata,
        ),
        "review_workflow": _review_workflow_statistics(connection),
    }


def workspace_statistics(path: Path) -> dict[str, Any]:
    """Return JSON-safe review and run statistics without mutating the package."""
    workspace = Path(path).resolve()
    if workspace.suffix.lower() != ".gpkg" or not workspace.is_file():
        raise ValueError(f"Invalid review GeoPackage: {workspace}")
    try:
        uri = f"{workspace.as_uri()}?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as connection:
            connection.row_factory = sqlite3.Row
            connection.execute("BEGIN")
            return _statistics(connection)
    except sqlite3.DatabaseError as error:
        raise ValueError(f"Invalid review GeoPackage: {workspace}") from error

__all__ = [
    "workspace_statistics",
]
