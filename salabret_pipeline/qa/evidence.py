"""Derive labels and confidence presentation from recorded model evidence."""

from __future__ import annotations

from collections import defaultdict
from typing import Any, Iterable
from shapely.geometry.base import BaseGeometry
from ..grading import CONSENSUS_GRADE_COLORS, proposal_decision, validation_grade
from ..model_catalog import model_definition
from ..types import Consensus, Detection, Segmentation

from .style import (
    DETECTION_COLOR,
    FIGURE_PRODUCT_LABELS,
    MAX_PANEL_CALLOUTS,
    MODEL_LABELS,
    MODEL_ORDER,
    VALIDATION_LABELS,
)


def _display_models(
    detections: list[Detection],
    model_names: Iterable[str] | None,
) -> tuple[str, ...]:
    """Return requested models, or detected models in a stable display order."""
    if model_names is not None:
        return tuple(dict.fromkeys(model_names))
    present = {item.model for item in detections}
    return tuple(
        [model for model in MODEL_ORDER if model in present]
        + sorted(present.difference(MODEL_ORDER))
    )


def _case_grid_dimensions(model_count: int) -> tuple[int, int]:
    """Return map columns and rows for model, agreement, and mask panels."""
    if model_count <= 2:
        return 2, 2
    map_columns = min(3, model_count + 2)
    map_rows = (model_count + 2 + map_columns - 1) // map_columns
    return map_columns, map_rows


def _priority_prefix(
    result_rank: int | None,
    seed_distance_m: float | None,
) -> str:
    """Format optional seed priority without presenting it as ground truth."""
    if result_rank is None:
        return ""
    distance = (
        f"{seed_distance_m:.1f} m"
        if seed_distance_m is not None
        else "unknown distance"
    )
    return f"P{result_rank} ({distance}) | "


def _detection_color(detection: Detection) -> str:
    """Distinguish automatic validation grades from raw proposals."""
    if "validation_accepted" in detection.appearance:
        return CONSENSUS_GRADE_COLORS[validation_grade(detection.appearance)]
    return DETECTION_COLOR


def _consensus_grade(
    consensus: Consensus,
    validation_by_source: dict[str, Detection],
    proposal_by_id: dict[str, Detection],
    clear_proposal_score: float,
) -> str:
    """Return the display grade linked to one proposal consensus."""
    proposal_id = consensus.prompt_detection_id or ""
    proposal = proposal_by_id.get(proposal_id)
    validation = validation_by_source.get(proposal_id)
    if proposal is not None:
        accepted, grade, _ = proposal_decision(
            proposal.score,
            validation.appearance if validation is not None else None,
            clear_proposal_score=float(
                proposal.appearance.get(
                    "clear_proposal_score", clear_proposal_score
                )
            ),
            nms_kept=bool(proposal.appearance.get("nms_kept", True)),
        )
        if not accepted and any(
            model != proposal.model
            and _is_specialized_model(model)
            for model in consensus.models
        ):
            return "green"
        return grade
    return "green" if consensus.is_consensus else "orange"


def _is_specialized_model(model_name: str) -> bool:
    """Return whether a catalogued model creates native proposals."""
    try:
        return model_definition(model_name).kind == "specialized"
    except ValueError:
        return False


def _validation_index(detections: Iterable[Detection]) -> dict[str, Detection]:
    """Choose deterministic aggregate evidence without losing an acceptance."""
    grouped: dict[str, list[Detection]] = defaultdict(list)
    for item in detections:
        source_id = item.appearance.get("validation_source_detection_id")
        if source_id is not None:
            grouped[str(source_id)].append(item)
    result = {}
    for source_id, values in grouped.items():
        values.sort(key=lambda item: (item.model, item.detection_id))
        result[source_id] = next(
            (
                item
                for item in values
                if item.appearance.get("validation_accepted") is True
            ),
            values[0],
        )
    return result


def _installation_count(masks: list[Segmentation]) -> int:
    """Count grouped installations while tolerating ungrouped fixtures."""
    return len({item.installation_id or item.mask_id for item in masks})


def _count_label(count: int, singular: str, plural: str) -> str:
    """Format a count with the correct Catalan noun form."""
    return f"{count} {singular if count == 1 else plural}"


def _imagery_label(imagery_config: dict[str, Any] | None) -> str:
    """Format configured orthophoto provenance for figures and case cards."""
    if not imagery_config:
        return "orthophoto source not specified"
    provider = str(imagery_config.get("provider", "unknown provider"))
    configured_product = str(imagery_config.get("product", "orthophoto"))
    product = FIGURE_PRODUCT_LABELS.get(configured_product, configured_product)
    year = imagery_config.get("year", "year unknown")
    return f"{provider} · {product} · {year}"


def _figure_imagery_label(imagery_config: dict[str, Any] | None) -> str:
    """Format orthophoto provenance in English for scientific figures."""
    if not imagery_config:
        return "orthophoto source not specified"
    provider = str(imagery_config.get("provider", "unknown provider"))
    configured_product = str(imagery_config.get("product", "orthophoto"))
    product = FIGURE_PRODUCT_LABELS.get(configured_product, configured_product)
    year = imagery_config.get("year", "year unknown")
    return f"{provider} {product} ({year})"


def _validation_callout_text(
    group_index: int,
    group: list[Detection],
    config: dict[str, Any] | None,
) -> str:
    """Summarize one contrastive group decision and its surrounding context."""
    reference = group[0]
    accepted = reference.appearance.get("validation_accepted") is True
    positive_score = float(
        reference.appearance.get("validation_positive_score", 0.0)
    )
    negative_score = float(
        reference.appearance.get("validation_negative_score", 0.0)
    )
    ratio = float(
        reference.appearance.get("validation_positive_negative_ratio", 0.0)
    )
    positive_label = reference.appearance.get("validation_positive_label")
    negative_label = reference.appearance.get("validation_negative_label")
    if not negative_label and not accepted:
        negative_label = reference.label
    confuser = VALIDATION_LABELS.get(
        str(negative_label),
        str(negative_label or "alternative"),
    )
    score_threshold = float((config or {}).get("score_threshold", 0.01))
    positive_display = (
        f"{positive_score:.2f}" if positive_label else f"<{score_threshold:.2f}"
    )
    negative_display = (
        f"{negative_score:.2f}" if negative_label else f"<{score_threshold:.2f}"
    )
    proposal_count = _count_label(len(group), "prop", "props")
    status = validation_grade(reference.appearance).upper()
    label = (
        f"G{group_index:02d} · {status} · {proposal_count}\n"
        f"target {positive_display} | {confuser} {negative_display} | r {ratio:.2f}"
    )
    if "validation_minimum_proposal_iom" not in reference.appearance:
        return label

    context_positive_score = float(
        reference.appearance.get("validation_context_positive_score", 0.0)
    )
    context_negative_score = float(
        reference.appearance.get("validation_context_negative_score", 0.0)
    )
    context_positive_label = reference.appearance.get(
        "validation_context_positive_label"
    )
    context_negative_label = reference.appearance.get(
        "validation_context_negative_label"
    )
    context_confuser = VALIDATION_LABELS.get(
        str(context_negative_label),
        str(context_negative_label or "alternative"),
    )
    context_positive_display = (
        f"{context_positive_score:.2f}"
        if context_positive_label
        else f"<{score_threshold:.2f}"
    )
    context_negative_display = (
        f"{context_negative_score:.2f}"
        if context_negative_label
        else f"<{score_threshold:.2f}"
    )
    return (
        label.replace("\ntarget ", "\non prop: target ")
        + f"\ncontext: target {context_positive_display} | "
        f"{context_confuser} {context_negative_display}"
    )


def _validation_rule_note(config: dict[str, Any] | None) -> str:
    """Format the configured validator decision rules above its model panel."""
    values = config or {}
    validator_model = str(values.get("model", "validator"))
    proposal_model = str(values.get("proposal_model", "proposal"))
    validator_label = MODEL_LABELS.get(
        validator_model,
        validator_model.replace("_", " ").title(),
    )
    proposal_label = MODEL_LABELS.get(
        proposal_model,
        proposal_model.replace("_", " ").title(),
    )
    clear_proposal = float(values.get("clear_proposal_score", 0.70))
    minimum_positive = float(values.get("minimum_positive_score", 0.02))
    minimum_ratio = float(
        values.get("minimum_positive_negative_ratio", 0.65)
    )
    minimum_iom = float(values.get("minimum_proposal_iom", 0.25))
    return (
        f"Policy: green when {validator_label} accepts on proposal "
        f"(IoM ≥ {minimum_iom:.2f}, "
        f"target ≥ {minimum_positive:.2f}, target/confuser ≥ {minimum_ratio:.2f}) | "
        f"red only when {proposal_label} < {clear_proposal:.2f} and "
        f"{validator_label} target < "
        f"{minimum_positive:.2f} | otherwise orange"
    )


def _validation_panel_config(
    model_name: str,
    detections: list[Detection],
    base_config: dict[str, Any] | None,
) -> dict[str, Any]:
    """Recover the resolved policy recorded by one validator model."""
    values = dict(base_config or {})
    values["model"] = model_name
    if not detections:
        return values
    appearance = detections[0].appearance
    values["proposal_model"] = appearance.get(
        "validation_source_model", values.get("proposal_model", "proposal")
    )
    if appearance.get("clear_proposal_score") is not None:
        values["clear_proposal_score"] = appearance["clear_proposal_score"]
    for target, source in (
        ("score_threshold", "validation_score_threshold"),
        ("minimum_positive_score", "validation_minimum_positive_score"),
        (
            "minimum_positive_negative_ratio",
            "validation_minimum_positive_negative_ratio",
        ),
        ("minimum_proposal_iom", "validation_minimum_proposal_iom"),
    ):
        if appearance.get(source) is not None:
            values[target] = appearance[source]
    return values


def _proposal_mask_entries(
    consensuses: list[Consensus],
    detections: list[Detection],
    masks: list[Segmentation],
    grades: dict[str, str],
) -> list[
    tuple[Consensus, BaseGeometry, str, float | None, Segmentation | None, str]
]:
    """Return reviewable native or fallback masks with automatic grades."""
    detection_by_id = {item.detection_id: item for item in detections}
    mask_by_consensus = {item.consensus_id: item for item in masks}
    entries = []
    for consensus in consensuses:
        proposal = detection_by_id.get(consensus.prompt_detection_id or "")
        mask = mask_by_consensus.get(consensus.consensus_id)
        if proposal is not None and proposal.native_geometry is not None:
            geometry = proposal.native_geometry
            source = "Native"
        elif mask is not None:
            geometry = mask.geometry
            source = "SAM2" if mask.segmenter == "sam2" else "Native"
        else:
            continue
        entries.append(
            (
                consensus,
                geometry,
                source,
                proposal.score if proposal is not None else None,
                mask,
                grades[consensus.consensus_id],
            )
        )
    return sorted(entries, key=lambda item: item[0].consensus_id)


def _proposal_mask_panel_title(
    entries: list[
        tuple[Consensus, BaseGeometry, str, float | None, Segmentation | None, str]
    ],
) -> str:
    """Build the review-mask title shared by the composition and card."""
    grade_counts = {
        grade: sum(item[5] == grade for item in entries)
        for grade in CONSENSUS_GRADE_COLORS
    }
    title = (
        f"{_count_label(len(entries), 'Proposal mask', 'Proposal masks')} for review | "
        f"{grade_counts['green']} green · {grade_counts['orange']} orange · "
        f"{grade_counts['red']} red"
    )
    if len(entries) > MAX_PANEL_CALLOUTS:
        title += f" | top {MAX_PANEL_CALLOUTS} labels"
    return title
