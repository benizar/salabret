"""Score distributions, recorded decisions and inter-model consensus."""

from __future__ import annotations

from typing import Any
import math
import sqlite3

from .values import _finite_number, _json_mapping, _json_safe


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
