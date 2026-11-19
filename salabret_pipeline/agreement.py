"""Cross-model geometric agreement and box conversion utilities."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import replace
from itertools import combinations

import numpy as np
from affine import Affine
from shapely.geometry import Polygon, box
from shapely.geometry.base import BaseGeometry

from .grading import proposal_decision
from .types import Consensus, Detection


def detection_touches_chip_edge(
    detection: Detection,
    edge_margin_px: float = 2.0,
) -> bool:
    """Return whether a detection may be clipped by its source chip edge."""
    x1, y1, x2, y2 = detection.bbox_px
    return (
        x1 <= edge_margin_px
        or y1 <= edge_margin_px
        or x2 >= detection.image_width - edge_margin_px
        or y2 >= detection.image_height - edge_margin_px
    )


def pixel_box_to_polygon(
    bbox_px: tuple[float, float, float, float], transform: Affine
) -> Polygon:
    """Convert an axis-aligned pixel box to a projected polygon."""
    x1, y1, x2, y2 = bbox_px
    corners = [
        transform * (x1, y1),
        transform * (x2, y1),
        transform * (x2, y2),
        transform * (x1, y2),
    ]
    return Polygon(corners)


def geometry_to_pixel_box(
    geometry: Polygon,
    transform: Affine,
    image_width: int,
    image_height: int,
) -> tuple[float, float, float, float]:
    """Convert projected geometry bounds into a clipped image pixel box."""
    minx, miny, maxx, maxy = geometry.bounds
    inverse = ~transform
    pixels = np.asarray(
        [
            inverse * (minx, miny),
            inverse * (minx, maxy),
            inverse * (maxx, miny),
            inverse * (maxx, maxy),
        ],
        dtype=float,
    )
    return (
        max(0.0, float(pixels[:, 0].min())),
        max(0.0, float(pixels[:, 1].min())),
        min(float(image_width), float(pixels[:, 0].max())),
        min(float(image_height), float(pixels[:, 1].max())),
    )


def overlap_metrics(first: Polygon, second: Polygon) -> tuple[float, float]:
    """Return intersection-over-union and intersection-over-minimum-area."""
    intersection = first.intersection(second).area
    if intersection <= 0:
        return 0.0, 0.0
    union = first.union(second).area
    minimum = min(first.area, second.area)
    iou = intersection / union if union > 0 else 0.0
    iom = intersection / minimum if minimum > 0 else 0.0
    return iou, iom


def non_maximum_suppression(
    detections: list[Detection],
    iou_threshold: float = 0.5,
    edge_margin_px: float = 2.0,
) -> list[Detection]:
    """Suppress duplicates, preferring complete views over edge-clipped ones."""
    kept: list[Detection] = []
    ordered = sorted(
        detections,
        key=lambda item: (
            detection_touches_chip_edge(item, edge_margin_px),
            -item.score,
            item.detection_id,
        ),
    )
    for detection in ordered:
        if any(
            overlap_metrics(detection.geometry, existing.geometry)[0] > iou_threshold
            for existing in kept
        ):
            continue
        kept.append(detection)
    return kept


def _detections_agree(
    first: Detection,
    second: Detection,
    *,
    iou_threshold: float,
    strong_iou_threshold: float,
    iom_threshold: float,
    max_centroid_distance_m: float,
) -> tuple[bool, float, float]:
    iou, iom = overlap_metrics(first.geometry, second.geometry)
    distance = first.geometry.centroid.distance(second.geometry.centroid)
    agrees = iou >= strong_iou_threshold or (
        distance <= max_centroid_distance_m
        and (iou >= iou_threshold or iom >= iom_threshold)
    )
    return agrees, iou, iom


def cluster_detections(
    detections: list[Detection],
    *,
    min_models: int = 2,
    iou_threshold: float = 0.30,
    strong_iou_threshold: float = 0.45,
    iom_threshold: float = 0.50,
    max_centroid_distance_m: float = 8.0,
    padding_fraction: float = 0.05,
    prompt_strategy: str = "median",
    edge_margin_px: float = 2.0,
) -> list[Consensus]:
    """Cluster spatially agreeing detections, never matching a model to itself."""
    grouped: dict[str, list[Detection]] = defaultdict(list)
    for detection in detections:
        grouped[detection.sample_id].append(detection)

    consensuses: list[Consensus] = []
    for sample_id, group in sorted(grouped.items()):
        parents = list(range(len(group)))

        def root(index: int) -> int:
            while parents[index] != index:
                parents[index] = parents[parents[index]]
                index = parents[index]
            return index

        def union(first: int, second: int) -> None:
            first_root = root(first)
            second_root = root(second)
            if first_root != second_root:
                parents[second_root] = first_root

        for first_index, second_index in combinations(range(len(group)), 2):
            first = group[first_index]
            second = group[second_index]
            if first.model == second.model:
                continue
            agrees, _, _ = _detections_agree(
                first,
                second,
                iou_threshold=iou_threshold,
                strong_iou_threshold=strong_iou_threshold,
                iom_threshold=iom_threshold,
                max_centroid_distance_m=max_centroid_distance_m,
            )
            if agrees:
                union(first_index, second_index)

        components: dict[int, list[Detection]] = defaultdict(list)
        for index, detection in enumerate(group):
            components[root(index)].append(detection)

        ordered_components = sorted(
            components.values(),
            key=lambda component: min(item.detection_id for item in component),
        )
        for component_index, component in enumerate(ordered_components, start=1):
            if prompt_strategy == "smallest_interior_detection":
                interior = [
                    item
                    for item in component
                    if not detection_touches_chip_edge(item, edge_margin_px)
                ]
                reference = min(
                    interior or component,
                    key=lambda item: (
                        item.geometry.area,
                        -item.score,
                        item.detection_id,
                    ),
                )
                consensus_geometry = reference.geometry
            elif prompt_strategy == "median":
                map_bounds = np.median(
                    np.asarray(
                        [item.geometry.bounds for item in component],
                        dtype=float,
                    ),
                    axis=0,
                )
                consensus_geometry = box(*map_bounds)

                def reference_order(item: Detection) -> tuple[float, float, str]:
                    chip_geometry = pixel_box_to_polygon(
                        (0.0, 0.0, item.image_width, item.image_height),
                        item.transform,
                    )
                    coverage = (
                        chip_geometry.intersection(consensus_geometry).area
                        / consensus_geometry.area
                        if consensus_geometry.area > 0
                        else 0.0
                    )
                    return -coverage, -item.score, item.detection_id

                reference = min(component, key=reference_order)
            else:
                raise ValueError(
                    f"Unsupported SAM prompt strategy: {prompt_strategy}"
                )
            pixel_box = geometry_to_pixel_box(
                consensus_geometry,
                reference.transform,
                reference.image_width,
                reference.image_height,
            )
            width = max(1.0, pixel_box[2] - pixel_box[0])
            height = max(1.0, pixel_box[3] - pixel_box[1])
            pad_x = width * padding_fraction
            pad_y = height * padding_fraction
            bbox_px = (
                max(0.0, float(pixel_box[0] - pad_x)),
                max(0.0, float(pixel_box[1] - pad_y)),
                min(float(reference.image_width), float(pixel_box[2] + pad_x)),
                min(float(reference.image_height), float(pixel_box[3] + pad_y)),
            )

            pair_metrics = [
                overlap_metrics(first.geometry, second.geometry)
                for first, second in combinations(component, 2)
                if first.model != second.model
            ]
            mean_iou = (
                float(np.mean([value[0] for value in pair_metrics]))
                if pair_metrics
                else 0.0
            )
            max_iom = max((value[1] for value in pair_metrics), default=0.0)
            models = tuple(sorted({item.model for item in component}))
            consensus_id = (
                f"{sample_id}-{reference.chip_id}-c{component_index:03d}"
            )
            consensuses.append(
                Consensus(
                    consensus_id=consensus_id,
                    sample_id=sample_id,
                    chip_id=reference.chip_id,
                    building_id=reference.building_id,
                    detection_ids=tuple(sorted(item.detection_id for item in component)),
                    models=models,
                    bbox_px=bbox_px,
                    geometry=consensus_geometry,
                    mean_iou=mean_iou,
                    max_iom=max_iom,
                    is_consensus=len(models) >= min_models,
                    prompt_strategy=prompt_strategy,
                    prompt_detection_id=reference.detection_id,
                    prompt_touches_chip_edge=detection_touches_chip_edge(
                        reference,
                        edge_margin_px,
                    ),
                )
            )

    return consensuses


def cluster_proposals(
    detections: list[Detection],
    *,
    proposal_models: tuple[str, ...],
    support_models: tuple[str, ...] | None = None,
    support_labels: tuple[str, ...] | None = None,
    min_models: int = 2,
    iou_threshold: float = 0.30,
    strong_iou_threshold: float = 0.45,
    iom_threshold: float = 0.50,
    max_centroid_distance_m: float = 8.0,
    padding_fraction: float = 0.05,
    edge_margin_px: float = 2.0,
    clear_proposal_score: float | None = None,
) -> list[Consensus]:
    """Match support detections directly to each domain-specific proposal."""
    if not proposal_models:
        raise ValueError("At least one proposal model is required")
    proposal_model_set = set(proposal_models)
    support_model_set = set(support_models) if support_models is not None else None
    support_label_set = set(support_labels) if support_labels is not None else None
    grouped: dict[str, list[Detection]] = defaultdict(list)
    for detection in detections:
        grouped[detection.sample_id].append(detection)

    consensuses: list[Consensus] = []
    for sample_id, group in sorted(grouped.items()):
        proposals = sorted(
            (item for item in group if item.model in proposal_model_set),
            key=lambda item: item.detection_id,
        )
        validations_by_source: dict[str, list[Detection]] = defaultdict(list)
        for item in group:
            source_id = item.appearance.get("validation_source_detection_id")
            if source_id is not None:
                validations_by_source[str(source_id)].append(item)
        validation_by_source = {}
        for source_id, values in validations_by_source.items():
            values.sort(key=lambda item: (item.model, item.detection_id))
            validation_by_source[source_id] = next(
                (
                    item
                    for item in values
                    if item.appearance.get("validation_accepted") is True
                ),
                values[0],
            )
        for proposal_index, proposal in enumerate(proposals, start=1):
            supports = [
                item
                for item in group
                if item.detection_id != proposal.detection_id
                and (
                    (
                        item.model in proposal_model_set
                        and item.model != proposal.model
                    )
                    or (
                        item.model not in proposal_model_set
                        and item.appearance.get(
                            "validation_source_detection_id"
                        )
                        is not None
                        and item.appearance.get("validation_accepted") is True
                        and (
                            support_model_set is None
                            or item.model in support_model_set
                        )
                        and (
                            support_label_set is None
                            or item.label in support_label_set
                        )
                    )
                )
            ]
            matched_supports: list[Detection] = []
            pair_metrics: list[tuple[float, float]] = []
            for support in supports:
                validation_source = support.appearance.get(
                    "validation_source_detection_id"
                )
                if (
                    validation_source is not None
                    and str(validation_source) != proposal.detection_id
                ):
                    continue
                agrees, iou, iom = _detections_agree(
                    proposal,
                    support,
                    iou_threshold=iou_threshold,
                    strong_iou_threshold=strong_iou_threshold,
                    iom_threshold=iom_threshold,
                    max_centroid_distance_m=max_centroid_distance_m,
                )
                if agrees:
                    matched_supports.append(support)
                    pair_metrics.append((iou, iom))

            component = [proposal, *matched_supports]
            pixel_box = geometry_to_pixel_box(
                proposal.geometry,
                proposal.transform,
                proposal.image_width,
                proposal.image_height,
            )
            width = max(1.0, pixel_box[2] - pixel_box[0])
            height = max(1.0, pixel_box[3] - pixel_box[1])
            pad_x = width * padding_fraction
            pad_y = height * padding_fraction
            bbox_px = (
                max(0.0, float(pixel_box[0] - pad_x)),
                max(0.0, float(pixel_box[1] - pad_y)),
                min(float(proposal.image_width), float(pixel_box[2] + pad_x)),
                min(float(proposal.image_height), float(pixel_box[3] + pad_y)),
            )
            models = tuple(sorted({item.model for item in component}))
            cross_model_consensus = len(models) >= min_models
            resolved_clear_score = proposal.appearance.get(
                "clear_proposal_score", clear_proposal_score
            )
            if resolved_clear_score is None:
                policy_accepted = False
            else:
                validation = validation_by_source.get(proposal.detection_id)
                policy_accepted, _, _ = proposal_decision(
                    proposal.score,
                    validation.appearance if validation is not None else None,
                    clear_proposal_score=float(resolved_clear_score),
                    nms_kept=bool(proposal.appearance.get("nms_kept", True)),
                )
            automatic_accepted = cross_model_consensus or policy_accepted
            consensuses.append(
                Consensus(
                    consensus_id=(
                        f"{sample_id}-{proposal.chip_id}-p{proposal_index:03d}"
                    ),
                    sample_id=sample_id,
                    chip_id=proposal.chip_id,
                    building_id=proposal.building_id,
                    detection_ids=tuple(
                        sorted(item.detection_id for item in component)
                    ),
                    models=models,
                    bbox_px=bbox_px,
                    geometry=proposal.geometry,
                    mean_iou=(
                        float(np.mean([value[0] for value in pair_metrics]))
                        if pair_metrics
                        else 0.0
                    ),
                    max_iom=max((value[1] for value in pair_metrics), default=0.0),
                    is_consensus=cross_model_consensus,
                    automatic_accepted=automatic_accepted,
                    prompt_strategy="proposal_detection",
                    prompt_detection_id=proposal.detection_id,
                    prompt_touches_chip_edge=detection_touches_chip_edge(
                        proposal,
                        edge_margin_px,
                    ),
                )
            )
    return consensuses


def rank_consensuses(
    consensuses: list[Consensus],
    seed_points: dict[str, BaseGeometry],
) -> list[Consensus]:
    """Apply an explicitly enabled seed-distance priority to consensuses."""
    by_sample: dict[str, list[Consensus]] = defaultdict(list)
    distances: dict[str, float] = {}
    for item in consensuses:
        point = seed_points.get(item.sample_id)
        if point is None:
            continue
        distances[item.consensus_id] = float(item.geometry.centroid.distance(point))
        if item.accepted_for_segmentation:
            by_sample[item.sample_id].append(item)

    ranks: dict[str, int] = {}
    for sample_items in by_sample.values():
        ordered = sorted(
            sample_items,
            key=lambda item: (distances[item.consensus_id], item.consensus_id),
        )
        ranks.update(
            {item.consensus_id: rank for rank, item in enumerate(ordered, start=1)}
        )

    ranked: list[Consensus] = []
    for item in consensuses:
        if item.consensus_id not in distances:
            ranked.append(item)
            continue
        ranked.append(
            replace(
                item,
                seed_centroid_distance_m=distances[item.consensus_id],
                result_rank=ranks.get(item.consensus_id),
                is_primary=ranks.get(item.consensus_id) == 1,
            )
        )
    return ranked
