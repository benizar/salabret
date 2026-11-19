"""Read-only statistics for portable review GeoPackages."""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path
from typing import Any

from salabret_pipeline.project import run_operators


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
_PROJECTION_SEED_COUNTS = (100, 1_000, 10_000, 25_000)


def _json_value(value: object) -> Any:
    try:
        return json.loads(str(value))
    except (TypeError, ValueError, json.JSONDecodeError):
        return None


def _json_mapping(value: object) -> dict[str, Any]:
    parsed = _json_value(value)
    return parsed if isinstance(parsed, dict) else {}


def _json_safe(value: Any) -> Any:
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    return None


def _optional_text(value: Any) -> str | None:
    if value is None or value == "":
        return None
    return str(value)


def _fingerprint(value: object) -> str | None:
    safe_value = _json_safe(value)
    if safe_value in (None, [], {}):
        return None
    encoded = json.dumps(
        safe_value,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _area(properties: dict[str, Any]) -> float | None:
    value = properties.get("area_m2")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    area = float(value)
    return area if math.isfinite(area) and area >= 0 else None


def _sum_area(values: list[float]) -> float | None:
    if not values:
        return None
    try:
        total = math.fsum(values)
    except OverflowError:
        return None
    return total if math.isfinite(total) else None


def _finite_number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _nonnegative_integer(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _duration_projection(metadata: dict[str, Any]) -> dict[str, Any]:
    """Build an auditable linear projection from one completed run."""
    run = metadata.get("run", {})
    source = metadata.get("source", {})
    parcels = metadata.get("parcels", {})
    if not isinstance(run, dict):
        run = {}
    if not isinstance(source, dict):
        source = {}
    if not isinstance(parcels, dict):
        parcels = {}

    duration_s = _finite_number(run.get("duration_s"))
    seed_count = _nonnegative_integer(source.get("selected_seed_count"))
    analysis_unit_count = _nonnegative_integer(
        source.get("analysis_unit_count")
    )
    prepare_only = run.get("prepare_only")
    if not isinstance(prepare_only, bool):
        prepare_only = None
    request_interval_s = _finite_number(parcels.get("request_interval_s"))
    if request_interval_s is not None and request_interval_s < 0:
        request_interval_s = None
    raw_cache = parcels.get("cache", {})
    parcel_cache = {
        key: count
        for key in (
            "network_requests",
            "exact_cache_hits",
            "spatial_reuse_hits",
            "validated_responses",
        )
        if (count := _nonnegative_integer(
            raw_cache.get(key) if isinstance(raw_cache, dict) else None
        ))
        is not None
    }
    basis = {
        "duration_s": duration_s,
        "selected_seed_count": seed_count,
        "analysis_unit_count": analysis_unit_count,
        "prepare_only": prepare_only,
        "parcel_source": _optional_text(parcels.get("source")),
        "parcel_request_interval_s": request_interval_s,
        "parcel_cache": parcel_cache,
    }
    reason = None
    if _optional_text(run.get("completed_at")) is None:
        reason = "run_not_completed"
    elif duration_s is None or duration_s <= 0:
        reason = "duration_unavailable"
    elif seed_count is None or seed_count <= 0:
        reason = "seed_count_unavailable"

    seconds_per_seed = None
    presets: list[dict[str, int]] = []
    if reason is None and duration_s is not None and seed_count is not None:
        seconds_per_seed = duration_s / seed_count
        presets = [
            {
                "seed_count": target,
                "estimated_duration_s": round(target * seconds_per_seed),
            }
            for target in _PROJECTION_SEED_COUNTS
        ]
    return {
        "available": reason is None,
        "unavailable_reason": reason,
        "method": "linear_wall_time_per_selected_seed",
        "formula": "T(n) = n * D / N",
        "basis": basis,
        "seconds_per_seed": seconds_per_seed,
        "presets": presets,
    }


def _percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    position = (len(ordered) - 1) * fraction
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[lower]
    weight = position - lower
    return ordered[lower] * (1 - weight) + ordered[upper] * weight


def _distribution(values: list[float]) -> dict[str, float | int] | None:
    if not values:
        return None
    return {
        "count": len(values),
        "min": round(min(values), 6),
        "p25": round(_percentile(values, 0.25), 6),
        "median": round(_percentile(values, 0.5), 6),
        "p75": round(_percentile(values, 0.75), 6),
        "max": round(max(values), 6),
        "mean": round(math.fsum(values) / len(values), 6),
    }


def _evidence_scores(
    connection: sqlite3.Connection,
    tables: set[str],
) -> dict[str, dict[tuple[str, str, str], float]]:
    if not {"consensus", "detections"}.issubset(tables):
        return {}
    consensus_columns = {
        str(row[1]) for row in connection.execute("PRAGMA table_info(consensus)")
    }
    detection_columns = {
        str(row[1]) for row in connection.execute("PRAGMA table_info(detections)")
    }
    if not {"consensus_id", "detection_ids"}.issubset(consensus_columns):
        return {}
    if not {"detection_id", "model", "score"}.issubset(detection_columns):
        return {}
    positive_column = (
        "appearance_validation_positive_score"
        if "appearance_validation_positive_score" in detection_columns
        else None
    )
    selected_columns = "detection_id, model, score"
    if positive_column is not None:
        selected_columns += f", {positive_column}"
    detections: dict[str, tuple[str, float, str]] = {}
    for row in connection.execute(f"SELECT {selected_columns} FROM detections"):
        positive_score = (
            _finite_number(row[positive_column])
            if positive_column is not None
            else None
        )
        score = (
            positive_score
            if positive_score is not None
            else _finite_number(row["score"])
        )
        if score is None:
            continue
        model = str(row["model"])
        metric = "validation_positive_score" if positive_score is not None else "score"
        detections[str(row["detection_id"])] = (model, score, metric)
    scores_by_consensus: dict[str, dict[tuple[str, str, str], float]] = {}
    for row in connection.execute(
        "SELECT consensus_id, detection_ids FROM consensus"
    ):
        scores: dict[tuple[str, str, str], float] = {}
        for detection_id in str(row["detection_ids"] or "").split(","):
            detection = detections.get(detection_id.strip())
            if detection is None:
                continue
            model, score, metric = detection
            key = (model, metric, "linked_detections")
            scores[key] = max(scores.get(key, -math.inf), score)
        scores_by_consensus[str(row["consensus_id"])] = scores
    return scores_by_consensus


def _is_follow_up_action(action: object) -> bool:
    normalized = str(action or "").strip().lower().replace("-", "_")
    return normalized == "followup" or "follow_up" in normalized


def _has_follow_up(properties: dict[str, Any]) -> bool:
    for key in ("review_follow_up", "follow_up", "needs_follow_up"):
        value = properties.get(key)
        if isinstance(value, str):
            value = value.strip().lower()
        if value not in (None, False, "", "none", "false"):
            return True
    return False


def _decision(row: sqlite3.Row) -> str:
    if str(row["review_state"]) == "pending":
        return "pending"
    if str(row["decision"]) == "remove":
        return "removed"
    return "accepted"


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


def _performance(metadata: dict[str, Any]) -> dict[str, Any]:
    raw_models = metadata.get("models", {})
    models: dict[str, Any] = {}
    if isinstance(raw_models, dict):
        ordered_models = sorted(
            raw_models.items(), key=lambda item: str(item[0])
        )
        for name, raw_model in ordered_models:
            if not isinstance(raw_model, dict):
                continue
            models[str(name)] = {
                str(key): _json_safe(value)
                for key, value in raw_model.items()
                if key
                in {
                    "status",
                    "device",
                    "time_s",
                    "model_name",
                    "model_revision",
                    "parameters",
                }
                or str(key).endswith("_count")
            }
    segmenter = metadata.get("segmenter", {})
    return {
        "models": models,
        "segmenter": _json_safe(segmenter) if isinstance(segmenter, dict) else {},
    }


def _model_consensus_statistics(
    connection: sqlite3.Connection,
    tables: set[str],
    review_rows: list[sqlite3.Row],
    metadata: dict[str, Any],
) -> dict[str, Any] | None:
    """Describe inter-model agreement without treating it as ground truth."""

    if "consensus" not in tables:
        return None
    required = {
        "models",
        "model_count",
        "mean_iou",
        "max_iom",
        "accepted",
        "cross_model_consensus",
    }
    columns = {
        str(row["name"])
        for row in connection.execute("PRAGMA table_info(consensus)").fetchall()
    }
    if not required.issubset(columns):
        return None

    consensus_rows = connection.execute(
        """
        SELECT models, model_count, mean_iou, max_iom, accepted,
               cross_model_consensus
        FROM consensus
        ORDER BY models, model_count
        """
    ).fetchall()
    support_counts: dict[int, dict[str, int]] = {}
    combinations: dict[tuple[str, ...], dict[str, Any]] = {}
    mean_iou_values: list[float] = []
    max_iom_values: list[float] = []
    accepted_count = 0
    cross_model_count = 0
    single_model_accepted = 0

    for row in consensus_rows:
        models = tuple(
            sorted(
                value.strip()
                for value in str(row["models"] or "").split(",")
                if value.strip()
            )
        )
        model_count = int(row["model_count"] or len(models))
        accepted = str(row["accepted"]).strip().lower() in {
            "1",
            "true",
            "yes",
        }
        cross_model = str(row["cross_model_consensus"]).strip().lower() in {
            "1",
            "true",
            "yes",
        }
        accepted_count += int(accepted)
        cross_model_count += int(cross_model)
        single_model_accepted += int(accepted and not cross_model)

        support = support_counts.setdefault(
            model_count,
            {"candidates": 0, "accepted": 0, "cross_model": 0},
        )
        support["candidates"] += 1
        support["accepted"] += int(accepted)
        support["cross_model"] += int(cross_model)

        combination = combinations.setdefault(
            models,
            {
                "models": list(models),
                "model_count": model_count,
                "candidates": 0,
                "accepted": 0,
                "mean_iou_values": [],
                "max_iom_values": [],
            },
        )
        combination["candidates"] += 1
        combination["accepted"] += int(accepted)
        if cross_model:
            mean_iou = _finite_number(row["mean_iou"])
            max_iom = _finite_number(row["max_iom"])
            if mean_iou is not None:
                mean_iou_values.append(mean_iou)
                combination["mean_iou_values"].append(mean_iou)
            if max_iom is not None:
                max_iom_values.append(max_iom)
                combination["max_iom_values"].append(max_iom)

    combination_values = []
    for combination in combinations.values():
        candidates = int(combination["candidates"])
        accepted = int(combination["accepted"])
        combination_values.append(
            {
                "models": combination["models"],
                "model_count": combination["model_count"],
                "candidates": candidates,
                "accepted": accepted,
                "accepted_percent": (
                    round(100.0 * accepted / candidates, 1) if candidates else 0.0
                ),
                "mean_iou": _distribution(combination["mean_iou_values"]),
                "max_iom": _distribution(combination["max_iom_values"]),
            }
        )
    combination_values.sort(
        key=lambda value: (-value["candidates"], value["models"])
    )

    review_support: dict[int, dict[str, int]] = {}
    for row in review_rows:
        properties = _json_mapping(row["properties_json"])
        raw_models = properties.get("prompt_models", [])
        if isinstance(raw_models, str):
            proposal_models = {
                value.strip() for value in raw_models.split(",") if value.strip()
            }
        elif isinstance(raw_models, list):
            proposal_models = {
                str(value).strip() for value in raw_models if str(value).strip()
            }
        else:
            proposal_models = set()
        model_count = len(proposal_models)
        values = review_support.setdefault(
            model_count,
            {"total": 0, "accepted": 0, "removed": 0, "pending": 0},
        )
        values["total"] += 1
        values[_decision(row)] += 1

    agreement = metadata.get("agreement", {})
    model_roles = metadata.get("model_roles", {})
    candidate_count = len(consensus_rows)
    return {
        "candidate_count": candidate_count,
        "accepted_count": accepted_count,
        "accepted_percent": (
            round(100.0 * accepted_count / candidate_count, 1)
            if candidate_count
            else 0.0
        ),
        "cross_model_count": cross_model_count,
        "cross_model_percent": (
            round(100.0 * cross_model_count / candidate_count, 1)
            if candidate_count
            else 0.0
        ),
        "single_model_accepted": single_model_accepted,
        "mean_iou": _distribution(mean_iou_values),
        "max_iom": _distribution(max_iom_values),
        "by_model_count": [
            {"model_count": count, **support_counts[count]}
            for count in sorted(support_counts)
        ],
        "combinations": combination_values,
        "review_items_by_proposal_model_count": [
            {"model_count": count, **review_support[count]}
            for count in sorted(review_support)
        ],
        "model_roles": _json_safe(model_roles) if isinstance(model_roles, dict) else {},
        "agreement": {
            key: _json_safe(agreement.get(key))
            for key in (
                "strategy",
                "min_models",
                "iou_threshold",
                "strong_iou_threshold",
                "iom_threshold",
                "max_centroid_distance_m",
            )
            if agreement.get(key) is not None
        } if isinstance(agreement, dict) else {},
    }


def _review_workflow_statistics(
    connection: sqlite3.Connection,
) -> dict[str, Any] | None:
    """Aggregate managed-review progress when the workspace supports it."""

    required_columns = {
        "gr_collections": {"collection_id", "name", "purpose", "review_policy"},
        "gr_reviewers": {"reviewer_id", "display_name", "active"},
        "gr_review_assignments": {
            "collection_id",
            "item_id",
            "round_no",
            "reviewer_id",
            "role",
            "state",
        },
        "gr_review_outcomes": {
            "collection_id",
            "item_id",
            "round_no",
            "final_decision",
            "resolution",
        },
    }
    for table_name, columns in required_columns.items():
        table = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            (table_name,),
        ).fetchone()
        if table is None:
            return None
        available = {
            str(row["name"])
            for row in connection.execute(
                f'PRAGMA table_info("{table_name}")'
            ).fetchall()
        }
        if not columns.issubset(available):
            return None

    collection_rows = connection.execute(
        """
        SELECT c.collection_id, c.name, c.review_policy,
               COUNT(i.item_id) AS item_count
        FROM gr_collections AS c
        LEFT JOIN gr_items AS i ON i.collection_id = c.collection_id
        WHERE c.purpose = 'mask_output' AND c.review_policy != 'single'
        GROUP BY c.collection_id, c.name, c.review_policy
        ORDER BY c.name, c.collection_id
        """
    ).fetchall()
    if not collection_rows:
        return None

    collections: dict[str, dict[str, Any]] = {
        str(row["collection_id"]): {
            "collection_id": str(row["collection_id"]),
            "name": str(row["name"]),
            "policy": str(row["review_policy"]),
            "item_count": int(row["item_count"]),
            "finalized_items": 0,
            "finalization_percent": 0.0,
            "assignments": 0,
            "submitted": 0,
            "open": 0,
            "awaiting_adjudication": 0,
            "disagreements": 0,
            "states": {},
            "rounds": [],
            "proposals": {
                "total": 0,
                "edit": 0,
                "new": 0,
                "submitted": 0,
                "accepted": 0,
                "rejected": 0,
                "superseded": 0,
                "materialized": 0,
            },
        }
        for row in collection_rows
    }

    reviewer_rows = connection.execute(
        """
        SELECT reviewer_id, display_name, active
        FROM gr_reviewers
        ORDER BY display_name, reviewer_id
        """
    ).fetchall()
    reviewers: dict[str, dict[str, Any]] = {
        str(row["reviewer_id"]): {
            "reviewer_id": str(row["reviewer_id"]),
            "display_name": str(row["display_name"]),
            "active": bool(row["active"]),
            "assignments": 0,
            "submitted": 0,
            "open": 0,
            "roles": {},
            "decisions": {},
            "proposals": {
                "total": 0,
                "edit": 0,
                "new": 0,
                "submitted": 0,
                "accepted": 0,
                "rejected": 0,
                "superseded": 0,
                "materialized": 0,
            },
        }
        for row in reviewer_rows
    }

    assignments = {
        "total": 0,
        "submitted": 0,
        "open": 0,
        "blocked": 0,
        "cancelled": 0,
        "completion_percent": 0.0,
        "roles": {},
        "states": {},
        "decisions": {},
    }
    assignment_rows = connection.execute(
        """
        SELECT a.collection_id, a.reviewer_id, a.role, a.state, a.decision,
               COUNT(*) AS assignment_count
        FROM gr_review_assignments AS a
        JOIN gr_collections AS c ON c.collection_id = a.collection_id
        WHERE c.purpose = 'mask_output' AND c.review_policy != 'single'
        GROUP BY a.collection_id, a.reviewer_id, a.role, a.state, a.decision
        ORDER BY a.collection_id, a.reviewer_id, a.role, a.state, a.decision
        """
    ).fetchall()
    for row in assignment_rows:
        collection_id = str(row["collection_id"])
        reviewer_id = str(row["reviewer_id"])
        role = str(row["role"])
        state = str(row["state"])
        decision = str(row["decision"]) if row["decision"] is not None else None
        count = int(row["assignment_count"])

        assignments["total"] += count
        assignments["states"][state] = assignments["states"].get(state, 0) + count
        role_counts = assignments["roles"].setdefault(
            role, {"total": 0, "states": {}}
        )
        role_counts["total"] += count
        role_counts["states"][state] = (
            role_counts["states"].get(state, 0) + count
        )
        if state == "submitted":
            assignments["submitted"] += count
            if decision is not None:
                assignments["decisions"][decision] = (
                    assignments["decisions"].get(decision, 0) + count
                )
        elif state == "assigned":
            assignments["open"] += count
        elif state == "blocked":
            assignments["blocked"] += count
        elif state == "cancelled":
            assignments["cancelled"] += count

        collection = collections[collection_id]
        collection["assignments"] += count
        if state == "submitted":
            collection["submitted"] += count
        elif state == "assigned":
            collection["open"] += count
            if role == "adjudicator":
                collection["awaiting_adjudication"] += count

        reviewer = reviewers.get(reviewer_id)
        if reviewer is None:
            reviewer = {
                "reviewer_id": reviewer_id,
                "display_name": reviewer_id,
                "active": False,
                "assignments": 0,
                "submitted": 0,
                "open": 0,
                "roles": {},
                "decisions": {},
                "proposals": {
                    "total": 0,
                    "edit": 0,
                    "new": 0,
                    "submitted": 0,
                    "accepted": 0,
                    "rejected": 0,
                    "superseded": 0,
                    "materialized": 0,
                },
            }
            reviewers[reviewer_id] = reviewer
        reviewer["assignments"] += count
        if state == "submitted":
            reviewer["submitted"] += count
            if decision is not None:
                reviewer["decisions"][decision] = (
                    reviewer["decisions"].get(decision, 0) + count
                )
        elif state == "assigned":
            reviewer["open"] += count
        reviewer_role = reviewer["roles"].setdefault(
            role, {"total": 0, "states": {}}
        )
        reviewer_role["total"] += count
        reviewer_role["states"][state] = (
            reviewer_role["states"].get(state, 0) + count
        )

    actionable = assignments["submitted"] + assignments["open"]
    assignments["completion_percent"] = (
        round(100.0 * assignments["submitted"] / actionable, 1)
        if actionable
        else 0.0
    )
    assignments["roles"] = {
        key: assignments["roles"][key] for key in sorted(assignments["roles"])
    }
    assignments["states"] = {
        key: assignments["states"][key] for key in sorted(assignments["states"])
    }
    assignments["decisions"] = {
        key: assignments["decisions"][key]
        for key in sorted(assignments["decisions"])
    }
    round_rows = connection.execute(
        """
        SELECT a.collection_id, a.round_no,
               COUNT(*) AS assignment_count,
               COUNT(DISTINCT a.item_id) AS item_count,
               SUM(CASE WHEN a.state = 'submitted' THEN 1 ELSE 0 END) AS submitted,
               SUM(CASE WHEN a.state = 'assigned' THEN 1 ELSE 0 END) AS open
        FROM gr_review_assignments AS a
        JOIN gr_collections AS c ON c.collection_id = a.collection_id
        WHERE c.purpose = 'mask_output' AND c.review_policy != 'single'
        GROUP BY a.collection_id, a.round_no
        ORDER BY a.collection_id, a.round_no
        """
    ).fetchall()
    rounds = [
        {
            "collection_id": str(row["collection_id"]),
            "round_no": int(row["round_no"]),
            "kind": "initial" if int(row["round_no"]) == 1 else "revalidation",
            "item_count": int(row["item_count"]),
            "assignments": int(row["assignment_count"]),
            "submitted": int(row["submitted"] or 0),
            "open": int(row["open"] or 0),
        }
        for row in round_rows
    ]
    round_outcomes = {
        (str(row["collection_id"]), int(row["round_no"])): int(row["value"])
        for row in connection.execute(
            """
            SELECT o.collection_id, o.round_no, COUNT(*) AS value
            FROM gr_review_outcomes AS o
            JOIN gr_collections AS c ON c.collection_id = o.collection_id
            WHERE c.purpose = 'mask_output' AND c.review_policy != 'single'
            GROUP BY o.collection_id, o.round_no
            """
        ).fetchall()
    }
    for round_state in rounds:
        round_state["outcomes"] = round_outcomes.get(
            (round_state["collection_id"], round_state["round_no"]),
            0,
        )
        collections[round_state["collection_id"]]["rounds"].append(round_state)

    outcomes = {
        "total": 0,
        "resolutions": {},
        "decisions": {},
    }
    outcome_rows = connection.execute(
        """
        SELECT o.collection_id, o.resolution, o.final_decision,
               COUNT(*) AS outcome_count
        FROM gr_review_outcomes AS o
        JOIN gr_collections AS c ON c.collection_id = o.collection_id
        WHERE c.purpose = 'mask_output' AND c.review_policy != 'single'
        GROUP BY o.collection_id, o.resolution, o.final_decision
        ORDER BY o.collection_id, o.resolution, o.final_decision
        """
    ).fetchall()
    for row in outcome_rows:
        collection = collections[str(row["collection_id"])]
        resolution = str(row["resolution"])
        decision = str(row["final_decision"])
        count = int(row["outcome_count"])
        outcomes["total"] += count
        outcomes["resolutions"][resolution] = (
            outcomes["resolutions"].get(resolution, 0) + count
        )
        outcomes["decisions"][decision] = (
            outcomes["decisions"].get(decision, 0) + count
        )
        if resolution == "adjudication":
            collection["disagreements"] += count

    item_outcomes = {
        (str(row["collection_id"]), str(row["item_id"])): str(row["resolution"])
        for row in connection.execute(
            """
            WITH latest_round AS (
                SELECT collection_id, item_id, MAX(round_no) AS round_no
                FROM gr_review_assignments
                GROUP BY collection_id, item_id
            )
            SELECT o.collection_id, o.item_id, o.resolution
            FROM gr_review_outcomes AS o
            JOIN gr_collections AS c ON c.collection_id = o.collection_id
            JOIN latest_round AS latest
              ON latest.collection_id = o.collection_id
             AND latest.item_id = o.item_id
             AND latest.round_no = o.round_no
            WHERE c.purpose = 'mask_output' AND c.review_policy != 'single'
            ORDER BY o.collection_id, o.item_id
            """
        ).fetchall()
    }
    for collection_id, _item_id in item_outcomes:
        collections[collection_id]["finalized_items"] += 1
    item_states: dict[str, int] = {}
    item_progress_rows = connection.execute(
        """
        WITH latest_round AS (
            SELECT collection_id, item_id, MAX(round_no) AS round_no
            FROM gr_review_assignments
            GROUP BY collection_id, item_id
        )
        SELECT i.collection_id, i.item_id, c.review_policy,
               latest.round_no,
               SUM(CASE WHEN a.role = 'primary' THEN 1 ELSE 0 END)
                   AS primary_total,
               SUM(CASE WHEN a.role = 'primary' AND a.state = 'submitted'
                        THEN 1 ELSE 0 END) AS primary_submitted,
               SUM(CASE WHEN a.role = 'adjudicator' AND a.state = 'assigned'
                        THEN 1 ELSE 0 END) AS adjudication_open
        FROM gr_items AS i
        JOIN gr_collections AS c ON c.collection_id = i.collection_id
        LEFT JOIN latest_round AS latest
               ON latest.collection_id = i.collection_id
              AND latest.item_id = i.item_id
        LEFT JOIN gr_review_assignments AS a
               ON a.collection_id = i.collection_id AND a.item_id = i.item_id
              AND a.round_no = latest.round_no
        WHERE c.purpose = 'mask_output' AND c.review_policy != 'single'
        GROUP BY i.collection_id, i.item_id, c.review_policy, latest.round_no
        ORDER BY i.collection_id, i.item_id
        """
    ).fetchall()
    for row in item_progress_rows:
        collection_id = str(row["collection_id"])
        item_id = str(row["item_id"])
        resolution = item_outcomes.get((collection_id, item_id))
        primary_total = int(row["primary_total"] or 0)
        primary_submitted = int(row["primary_submitted"] or 0)
        if resolution is not None:
            state = f"finalized_{resolution}"
        elif int(row["adjudication_open"] or 0):
            state = "awaiting_adjudication"
        elif primary_submitted == 0:
            state = "awaiting_review"
        elif primary_submitted < primary_total:
            state = "waiting_for_peer"
        elif str(row["review_policy"]) == "all_reviewers_independent":
            state = "disagreement"
        else:
            state = "awaiting_resolution"
        item_states[state] = item_states.get(state, 0) + 1
        collection_states = collections[collection_id]["states"]
        collection_states[state] = collection_states.get(state, 0) + 1
        if state == "disagreement":
            collections[collection_id]["disagreements"] += 1

    proposal_statistics = {
        "total": 0,
        "edit": 0,
        "new": 0,
        "submitted": 0,
        "accepted": 0,
        "rejected": 0,
        "superseded": 0,
        "materialized": 0,
    }
    proposal_table = connection.execute(
        """
        SELECT 1 FROM sqlite_master
        WHERE type = 'table' AND name = 'gr_geometry_proposals'
        """
    ).fetchone()
    proposal_items: list[dict[str, Any]] = []
    if proposal_table is not None:
        proposal_rows = connection.execute(
            """
            SELECT p.collection_id, p.reviewer_id, p.kind, p.state,
                   SUM(CASE WHEN p.materialized_item_id IS NOT NULL
                            THEN 1 ELSE 0 END) AS materialized,
                   COUNT(*) AS proposal_count
            FROM gr_geometry_proposals AS p
            JOIN gr_collections AS c ON c.collection_id = p.collection_id
            WHERE c.purpose = 'mask_output' AND c.review_policy != 'single'
            GROUP BY p.collection_id, p.reviewer_id, p.kind, p.state
            ORDER BY p.collection_id, p.reviewer_id, p.kind, p.state
            """
        ).fetchall()
        for row in proposal_rows:
            collection_id = str(row["collection_id"])
            reviewer_id = str(row["reviewer_id"])
            kind = str(row["kind"])
            state = str(row["state"])
            count = int(row["proposal_count"])
            materialized = int(row["materialized"] or 0)
            proposal_statistics["total"] += count
            proposal_statistics[kind] += count
            proposal_statistics[state] += count
            proposal_statistics["materialized"] += materialized
            collection_proposals = collections[collection_id]["proposals"]
            collection_proposals["total"] += count
            collection_proposals[kind] += count
            collection_proposals[state] += count
            collection_proposals["materialized"] += materialized
            reviewer = reviewers.get(reviewer_id)
            if reviewer is None:
                continue
            reviewer_proposals = reviewer["proposals"]
            reviewer_proposals["total"] += count
            reviewer_proposals[kind] += count
            reviewer_proposals[state] += count
            reviewer_proposals["materialized"] += materialized
        proposal_items = [
            {
                "proposal_id": str(row["proposal_id"]),
                "collection_id": str(row["collection_id"]),
                "reviewer_id": str(row["reviewer_id"]),
                "reviewer_name": str(row["reviewer_name"]),
                "kind": str(row["kind"]),
                "source_item_id": (
                    str(row["source_item_id"])
                    if row["source_item_id"] is not None
                    else None
                ),
                "state": str(row["state"]),
                "materialized_item_id": (
                    str(row["materialized_item_id"])
                    if row["materialized_item_id"] is not None
                    else None
                ),
                "materialized_item_version": (
                    int(row["materialized_item_version"])
                    if row["materialized_item_version"] is not None
                    else None
                ),
                "created_at": str(row["created_at"]),
                "resolved_at": (
                    str(row["resolved_at"])
                    if row["resolved_at"] is not None
                    else None
                ),
            }
            for row in connection.execute(
                """
                SELECT p.proposal_id, p.collection_id, p.reviewer_id,
                       r.display_name AS reviewer_name, p.kind,
                       p.source_item_id, p.state, p.materialized_item_id,
                       p.materialized_item_version, p.created_at, p.resolved_at
                FROM gr_geometry_proposals AS p
                JOIN gr_reviewers AS r ON r.reviewer_id = p.reviewer_id
                JOIN gr_collections AS c ON c.collection_id = p.collection_id
                WHERE c.purpose = 'mask_output' AND c.review_policy != 'single'
                ORDER BY p.created_at, p.proposal_id
                """
            ).fetchall()
        ]

    for collection in collections.values():
        item_count = collection["item_count"]
        collection["finalization_percent"] = (
            round(100.0 * collection["finalized_items"] / item_count, 1)
            if item_count
            else 0.0
        )
        collection["disagreements"] += collection["awaiting_adjudication"]
        collection["states"] = {
            key: collection["states"][key]
            for key in sorted(collection["states"])
        }

    reviewer_values = []
    for reviewer in reviewers.values():
        reviewer["roles"] = {
            key: reviewer["roles"][key] for key in sorted(reviewer["roles"])
        }
        reviewer["decisions"] = {
            key: reviewer["decisions"][key]
            for key in sorted(reviewer["decisions"])
        }
        reviewer_values.append(reviewer)
    reviewer_values.sort(
        key=lambda value: (value["display_name"].casefold(), value["reviewer_id"])
    )

    outcomes["resolutions"] = {
        key: outcomes["resolutions"][key]
        for key in sorted(outcomes["resolutions"])
    }
    outcomes["decisions"] = {
        key: outcomes["decisions"][key] for key in sorted(outcomes["decisions"])
    }
    managed_items = sum(value["item_count"] for value in collections.values())
    finalized_items = sum(
        value["finalized_items"] for value in collections.values()
    )
    return {
        "collection_count": len(collections),
        "reviewer_count": len(reviewer_values),
        "assigned_reviewer_count": sum(
            reviewer["assignments"] > 0 for reviewer in reviewer_values
        ),
        "item_count": managed_items,
        "finalized_items": finalized_items,
        "finalization_percent": (
            round(100.0 * finalized_items / managed_items, 1)
            if managed_items
            else 0.0
        ),
        "awaiting_adjudication": sum(
            value["awaiting_adjudication"] for value in collections.values()
        ),
        "disagreements": sum(
            value["disagreements"] for value in collections.values()
        ),
        "item_states": {
            key: item_states[key] for key in sorted(item_states)
        },
        "assignments": assignments,
        "outcomes": outcomes,
        "rounds": rounds,
        "proposals": proposal_statistics,
        "proposal_items": proposal_items,
        "collections": list(collections.values()),
        "reviewers": reviewer_values,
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
    for table, required in _REQUIRED_COLUMNS.items():
        columns = {
            str(row[1])
            for row in connection.execute(f"PRAGMA table_info({table})")
        }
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
                     AND edited.action = 'geometry_edited'
               ) AS edited,
               EXISTS (
                   SELECT 1 FROM gr_item_versions AS manual
                   WHERE manual.collection_id = i.collection_id
                     AND manual.item_id = i.item_id
                     AND manual.action = 'manual_created'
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

        area = _area(properties)
        if area is not None:
            known_area_count += 1
            provenance_areas[provenance].append(area)
            if not is_removed:
                active_areas.append(area)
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
    imagery_metadata = metadata.get("imagery", {})
    samples_metadata = metadata.get("samples", [])
    samples = samples_metadata if isinstance(samples_metadata, list) else []
    source_selection_fingerprint = _fingerprint(
        {
            "layer": source_metadata.get("layer"),
            "source_crs": source_metadata.get("source_crs"),
            "target_crs": source_metadata.get("target_crs"),
            "filters": source_metadata.get("filters"),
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
