"""Join complementary masks where overlapping chips cut the same object."""

from __future__ import annotations

import hashlib
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from shapely import STRtree
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from salabret_masks import DeduplicatedMask, LineageEntry

from .types import Detection, PreparedSample


@dataclass(frozen=True)
class _SeamMask:
    sample: str
    chip: str
    model: str
    segmenter: str
    label: str
    crop: BaseGeometry
    geometry: BaseGeometry

    @property
    def origin(self) -> tuple[str, str, str, str]:
        """Identify one class and model within an inference window."""
        return self.sample, self.model, self.segmenter, self.label


def _seam_iou(
    first: _SeamMask, second: _SeamMask, margin: float, pixel_area: float,
) -> float:
    if first.origin != second.origin or first.chip == second.chip:
        return 0.0
    shared = first.crop.intersection(second.crop)
    if shared.area < pixel_area:
        return 0.0
    for axis in (0, 1):
        low, high = sorted(
            (first, second), key=lambda item: item.crop.bounds[axis],
        )
        low_crop, high_crop = low.crop.bounds, high.crop.bounds
        low_shape, high_shape = low.geometry.bounds, high.geometry.bounds
        if (
            low_crop[axis] >= high_crop[axis]
            or low_crop[axis + 2] >= high_crop[axis + 2]
            or abs(low_shape[axis + 2] - low_crop[axis + 2]) > margin
            or abs(high_shape[axis] - high_crop[axis]) > margin
            or low_shape[axis] >= high_crop[axis] - margin
            or high_shape[axis + 2] <= low_crop[axis + 2] + margin
        ):
            continue
        left = low.geometry.intersection(shared)
        right = high.geometry.intersection(shared)
        overlap = left.intersection(right).area
        if overlap >= pixel_area:
            return overlap / (left.area + right.area - overlap)
    return 0.0


def _clipped_duplicate_iou(
    fragment: _SeamMask, full: _SeamMask, margin: float,
) -> float:
    """Compare a small edge detection against the other contour clipped to its chip."""
    if fragment.origin != full.origin or fragment.chip == full.chip:
        return 0.0
    crop, part, other = fragment.crop.bounds, fragment.geometry.bounds, full.geometry.bounds
    if not any(
        abs(part[index] - edge) <= margin
        and (edge - other[index] if index < 2 else other[index] - edge) > margin
        for index, edge in enumerate(crop)
    ):
        return 0.0
    visible = full.geometry.intersection(fragment.crop)
    overlap = visible.intersection(fragment.geometry).area
    if overlap < fragment.geometry.area * 0.9:
        return 0.0
    return overlap / (visible.area + fragment.geometry.area - overlap)


def _candidate_masks(
    masks: list[DeduplicatedMask],
    crops: Mapping[tuple[str, str], BaseGeometry],
    labels: Mapping[str, str],
) -> list[tuple[DeduplicatedMask, _SeamMask]]:
    candidates = []
    for mask in masks:
        values = mask.representative.properties
        sample, chip = values.get("sample_id"), values.get("chip_id")
        model, segmenter = values.get("proposal_model"), values.get("segmenter")
        crop = crops.get((sample, chip))
        label = labels.get(values.get("consensus_id"))
        if crop is None or not model or label is None or mask.geometry.geom_type != "Polygon":
            continue
        candidates.append((
            mask, _SeamMask(sample, chip, model, segmenter, label, crop, mask.geometry),
        ))
    return candidates


def _combine(
    parts: list[DeduplicatedMask],
    main: DeduplicatedMask,
    geometry: BaseGeometry,
    links: list[dict[str, Any]],
) -> DeduplicatedMask:
    parts.sort(key=lambda item: item.mask_id)
    members = tuple(sorted(mask_id for part in parts for mask_id in part.member_ids))
    digest = hashlib.sha256("\0".join(members).encode()).hexdigest()[:16]
    primary = replace(
        main.representative,
        geometry=geometry,
        properties={
            **main.properties,
            "chip_seam_links": [
                link for part in parts for link in part.properties.get("chip_seam_links", [])
            ] + links,
        },
    )
    return DeduplicatedMask(
        f"chip-seam-{digest}", primary, members,
        tuple(entry for part in parts for entry in part.lineage),
        tuple(link for part in parts for link in part.duplicate_links),
    )


def _chip_refs(mask: DeduplicatedMask) -> set[tuple[str, str]]:
    return {
        (entry.properties["sample_id"], entry.properties["chip_id"])
        for entry in mask.lineage
        if entry.properties.get("sample_id") and entry.properties.get("chip_id")
    }


def stitch_chip_seams(
    masks: list[DeduplicatedMask],
    samples: Sequence[PreparedSample],
    labels_by_consensus: Mapping[str, str],
    *,
    edge_margin: float,
    pixel_area: float,
    minimum_overlap_iou: float,
    minimum_visible_iou: float = 0.75,
    detections: Sequence[Detection] = (),
) -> list[DeduplicatedMask]:
    """Reconcile chip seams and recover unambiguous suppressed native continuations."""
    crops = {
        (sample.sample_id, chip.chip_id): chip.geometry
        for sample in samples for chip in sample.chips
    }
    candidates = _candidate_masks(masks, crops, labels_by_consensus)
    stitched = _join_complements(
        masks, candidates, edge_margin, pixel_area, minimum_overlap_iou,
    )
    reconciled = _absorb_clipped_duplicates(
        stitched, _candidate_masks(stitched, crops, labels_by_consensus),
        edge_margin, minimum_visible_iou,
    )
    if not detections:
        return reconciled
    extended = _extend_suppressed_contours(
        _candidate_masks(reconciled, crops, labels_by_consensus), crops, detections,
        edge_margin, pixel_area, minimum_overlap_iou,
    )
    return [extended.get(mask.mask_id, mask) for mask in reconciled]


def _extend_suppressed_contours(
    candidates: list[tuple[DeduplicatedMask, _SeamMask]],
    crops: Mapping[tuple[str, str], BaseGeometry],
    detections: Sequence[Detection],
    margin: float,
    pixel_area: float,
    minimum_overlap_iou: float,
) -> dict[str, DeduplicatedMask]:
    # A contour joined across chips no longer describes what one chip saw.
    anchors = [
        (mask, seam) for mask, seam in candidates
        if not mask.properties.get("chip_seam_links")
    ]
    tree = STRtree([seam.geometry for _, seam in anchors])
    matches: dict[int, list[tuple[Detection, BaseGeometry, float]]] = defaultdict(list)
    alternatives: Counter[str] = Counter()
    for detection in detections:
        geometry = detection.native_geometry
        if detection.appearance.get("nms_kept") is not False or geometry is None:
            continue
        crop = crops.get((detection.sample_id, detection.chip_id))
        if crop is None or geometry.geom_type != "Polygon" or not geometry.is_valid:
            continue
        fragment = _SeamMask(
            detection.sample_id, detection.chip_id, detection.model,
            f"{detection.model}_native", detection.label, crop, geometry,
        )
        for index in tree.query(geometry, predicate="intersects"):
            mask, anchor = anchors[index]
            if (fragment.sample, fragment.chip) in _chip_refs(mask):
                continue
            score = _seam_iou(anchor, fragment, margin, pixel_area)
            if score >= minimum_overlap_iou:
                matches[int(index)].append((detection, geometry, score))
                alternatives[detection.detection_id] += 1

    extended = {}
    for index, continuations in matches.items():
        if len(continuations) != 1:
            continue
        detection, geometry, score = continuations[0]
        if alternatives[detection.detection_id] != 1:
            continue
        mask, anchor = anchors[index]
        link = {
            "method": "suppressed_native_continuation",
            "mask_ids": [mask.representative.record_id],
            "chip_ids": [anchor.chip, detection.chip_id],
            "proposal_detection_id": detection.detection_id,
            "shared_chip_iou": round(score, 6),
        }
        source = LineageEntry(
            record_id=detection.detection_id,
            source="project-native-proposal",
            source_feature_id=detection.detection_id,
            seed_id=detection.sample_id,
            properties={"sample_id": detection.sample_id, "chip_id": detection.chip_id},
        )
        extended[mask.mask_id] = replace(
            mask,
            representative=replace(
                mask.representative,
                geometry=mask.geometry.union(geometry),
                properties={**mask.properties, "chip_seam_links": [link]},
            ),
            lineage=(*mask.lineage, source),
        )
    return extended


def _join_complements(
    masks: list[DeduplicatedMask],
    candidates: list[tuple[DeduplicatedMask, _SeamMask]],
    edge_margin: float,
    pixel_area: float,
    minimum_overlap_iou: float,
) -> list[DeduplicatedMask]:
    tree = STRtree([item.geometry for _, item in candidates])
    matches = []
    alternatives: Counter[tuple[int, str]] = Counter()
    for first, (_, left) in enumerate(candidates):
        for second in tree.query(left.geometry, predicate="intersects"):
            if second <= first:
                continue
            score = _seam_iou(left, candidates[second][1], edge_margin, pixel_area)
            if score >= minimum_overlap_iou:
                matches.append((score, first, int(second)))
                alternatives[first, candidates[second][1].chip] += 1
                alternatives[int(second), left.chip] += 1

    groups = {index: {index} for index in range(len(candidates))}
    group_for = list(groups)
    links: dict[int, list[dict[str, Any]]] = {index: [] for index in groups}
    # A bridge must not merge two contours that the same chip saw separately.
    chips = {index: _chip_refs(mask) for index, (mask, _) in enumerate(candidates)}
    for score, first, second in sorted(
        matches,
        key=lambda match: (
            -match[0], candidates[match[1]][0].mask_id, candidates[match[2]][0].mask_id,
        ),
    ):
        # A chip can report more than one credible continuation. Leave that
        # case separate instead of forcing whichever pair scored a little more.
        if (
            alternatives[first, candidates[second][1].chip] > 1
            or alternatives[second, candidates[first][1].chip] > 1
        ):
            continue
        left, right = group_for[first], group_for[second]
        if left == right or chips[left] & chips[right]:
            continue
        for index in groups[right]:
            group_for[index] = left
        groups[left].update(groups.pop(right))
        chips[left].update(chips.pop(right))
        links[left].extend(links.pop(right))
        links[left].append({
            "method": "complementary",
            "mask_ids": [candidates[i][0].representative.record_id for i in (first, second)],
            "chip_ids": [candidates[i][1].chip for i in (first, second)],
            "shared_chip_iou": round(score, 6),
        })

    merged_ids: set[str] = set()
    result = []
    for index, indices in groups.items():
        if len(indices) < 2:
            continue
        parts = [candidates[i][0] for i in sorted(indices)]
        geometry = unary_union([part.geometry for part in parts])
        main = min(parts, key=lambda mask: (-mask.geometry.area, mask.mask_id))
        result.append(_combine(parts, main, geometry, links[index]))
        merged_ids.update(part.mask_id for part in parts)
    if not result:
        return masks
    result.extend(mask for mask in masks if mask.mask_id not in merged_ids)
    return sorted(result, key=lambda mask: (*mask.geometry.bounds, mask.mask_id))


def _absorb_clipped_duplicates(
    masks: list[DeduplicatedMask],
    candidates: list[tuple[DeduplicatedMask, _SeamMask]],
    margin: float,
    minimum_visible_iou: float,
) -> list[DeduplicatedMask]:
    candidates.sort(key=lambda pair: (-pair[0].geometry.area, pair[0].mask_id))
    tree = STRtree([item.geometry for _, item in candidates])
    chips = [_chip_refs(mask) for mask, _ in candidates]
    absorbed: set[int] = set()
    parts: dict[int, list[DeduplicatedMask]] = {}
    links: dict[int, list[dict[str, Any]]] = {}
    for index, (mask, fragment) in enumerate(candidates):
        if mask.properties.get("chip_seam_links"):
            continue  # A contour spanning several crops is not a single clipped fragment.
        matches = []
        for target in tree.query(fragment.geometry, predicate="intersects"):
            target = int(target)
            if target >= index or target in absorbed or chips[index] & chips[target]:
                continue
            main, full = candidates[target]
            score = _clipped_duplicate_iou(fragment, full, margin)
            if score >= minimum_visible_iou:
                matches.append((target, main, full, score))
        if len(matches) != 1:
            continue
        target, main, full, score = matches[0]
        absorbed.add(index)
        chips[target].update(chips[index])
        parts.setdefault(target, [main]).append(mask)
        links.setdefault(target, []).append({
            "method": "clipped_duplicate",
            "mask_ids": [mask.representative.record_id, main.representative.record_id],
            "chip_ids": [fragment.chip, full.chip],
            "visible_chip_iou": round(score, 6),
        })
    if not absorbed:
        return masks
    replaced = {candidates[index][0].mask_id for index in absorbed | parts.keys()}
    result = [mask for mask in masks if mask.mask_id not in replaced]
    for target, group in parts.items():
        main = candidates[target][0]
        result.append(_combine(group, main, main.geometry, links[target]))
    return sorted(result, key=lambda mask: (*mask.geometry.bounds, mask.mask_id))
