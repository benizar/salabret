"""Recenter one extra crop on unmatched fragments at the outside of an ROI."""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

from shapely import STRtree
from shapely.geometry import Point, box, mapping

from .imagery import build_imagery_source, normalize_imagery_config
from .imagery.local import LocalImagerySource
from .prep.rasters import create_context_chips, fetch_context_ortho
from .prep.windows import aligned_context_bounds
from .preparation import resolve_imagery_paths
from .project import ProjectContext
from .types import PreparedSample, Seed, Segmentation

log = logging.getLogger(__name__)


@dataclass
class RoiRetry:
    """A derived search seed and its result, linked to the original fragments."""

    retry_id: str
    model: str
    point: Point
    point_method: str
    fragments: list[Segmentation]
    status: str = "queued"
    crop: PreparedSample | None = None
    imagery_receipt: dict[str, Any] = field(default_factory=dict)
    replacement: Segmentation | None = None
    replaced_mask_ids: list[str] = field(default_factory=list)
    fragment_coverage: float | None = None

    def properties(self) -> dict[str, Any]:
        """Return portable lineage for the derived seed and every outcome."""
        return {
            "retry_id": self.retry_id,
            "model": self.model,
            "point_method": self.point_method,
            "status": self.status,
            "source_mask_ids": [mask.mask_id for mask in self.fragments],
            "source_sample_ids": sorted({mask.sample_id for mask in self.fragments}),
            "source_chip_refs": sorted({
                f"{mask.sample_id}:{mask.chip_id}" for mask in self.fragments
            }),
            "retry_sample_id": self.crop.sample_id if self.crop else None,
            "replacement_mask_id": self.replacement.mask_id if self.replacement else None,
            "replaced_mask_ids": self.replaced_mask_ids,
            "fragment_coverage": self.fragment_coverage,
        }

    def seed_feature(self) -> dict[str, Any]:
        """Serialize the derived point, kept separate from source survey seeds."""
        return {
            "type": "Feature",
            "geometry": mapping(self.point),
            "properties": {
                **self.properties(),
                "sample_id": self.retry_id,
                "role": "roi_retry_search_seed",
            },
        }


def _coverage(fragment: Segmentation, candidate: Segmentation, area_ratio: float) -> float:
    area = fragment.geometry.area
    candidate_area = candidate.geometry.area
    if candidate.proposal_model != fragment.proposal_model or not (
        area <= candidate_area <= area * area_ratio
    ):
        return 0.0
    return fragment.geometry.intersection(candidate.geometry).area / area


def plan_roi_retries(
    samples: list[PreparedSample],
    masks: list[Segmentation],
    *,
    edge_margin: float,
    minimum_coverage: float,
    max_area_ratio: float,
) -> list[RoiRetry]:
    """Queue ROI-edge fragments without a same-model interior counterpart."""
    rois = {sample.sample_id: sample.context_geometry for sample in samples}
    chips = {
        (sample.sample_id, chip.chip_id): chip.geometry
        for sample in samples for chip in sample.chips
    }
    interior = []
    fragments = []
    for mask in masks:
        roi = rois.get(mask.sample_id)
        chip = chips.get((mask.sample_id, mask.chip_id))
        if not mask.proposal_model or roi is None or chip is None or mask.geometry.area <= 0:
            continue
        if mask.geometry.distance(roi.boundary) <= edge_margin:
            fragments.append(mask)
        elif mask.geometry.distance(chip.boundary) > edge_margin:
            interior.append(mask)

    tree = STRtree([mask.geometry for mask in interior])
    unresolved = sorted(
        (
            mask for mask in fragments
            if not any(
                _coverage(mask, interior[index], max_area_ratio) >= minimum_coverage
                for index in tree.query(mask.geometry, predicate="intersects")
            )
        ),
        key=lambda mask: (-mask.geometry.area, mask.mask_id),
    )
    tree = STRtree([mask.geometry for mask in unresolved])
    assigned: set[int] = set()
    queue = []
    for index, mask in enumerate(unresolved):
        if index in assigned:
            continue
        group = [mask]
        for other_index in sorted(tree.query(mask.geometry, predicate="intersects")):
            if other_index <= index or other_index in assigned:
                continue
            other = unresolved[other_index]
            if _coverage(other, mask, max_area_ratio) >= minimum_coverage:
                group.append(other)
                assigned.add(other_index)
        point = mask.geometry.centroid
        point_method = "centroid"
        if not mask.geometry.contains(point):
            point = mask.geometry.representative_point()
            point_method = "interior_point"
        digest = hashlib.sha256(mask.mask_id.encode()).hexdigest()[:16]
        queue.append(RoiRetry(f"roi-retry-{digest}", str(mask.proposal_model), point, point_method, group))
    return queue


def prepare_roi_retries(
    queue: list[RoiRetry],
    samples: list[PreparedSample],
    *,
    context: ProjectContext,
    imagery: dict[str, Any],
    crop_profiles: Mapping[str, dict[str, object]],
    cache: Path,
    edge_margin: float,
) -> None:
    """Read one centred chip per seed using the run's explicit imagery source."""
    by_id = {sample.sample_id: sample for sample in samples}
    imagery_config = resolve_imagery_paths(imagery, context)
    normalized = normalize_imagery_config(imagery_config)
    # A new crop at the physical edge of the imagery cannot demonstrate recovery.
    normalized["minimum_coverage"] = 1.0
    resolution = float(normalized["resolution_m"])
    source = None
    for retry in queue:
        profile: dict[str, Any] = dict(crop_profiles[retry.model])
        original = retry.fragments[0]
        parent = by_id[original.sample_id]
        bounds = aligned_context_bounds(retry.point, float(profile["size_m"]), resolution)
        roi = box(*bounds)
        if not roi.covers(original.geometry) or original.geometry.distance(roi.boundary) <= edge_margin:
            retry.status = "fragment_does_not_fit"
            continue
        seed = Seed(retry.retry_id, parent.seed.source_fid, retry.point)
        sample_dir = cache / retry.retry_id
        try:
            if source is None:
                selected_source = build_imagery_source(normalized, base_dir=context.root)
                if isinstance(selected_source, LocalImagerySource):
                    selected_source.begin_batch()
                source = selected_source
            path, receipt = fetch_context_ortho(
                seed, imagery_config, sample_dir,
                bounds=bounds, source=source, normalized_config=normalized,
                refresh_source=False,
            )
        except (OSError, RuntimeError) as error:
            log.warning("ROI retry %s could not read its new crop: %s", retry.retry_id, error)
            retry.status = "imagery_unavailable"
            continue
        chips = tuple(create_context_chips(
            seed, path, profile, sample_dir, sample_id=retry.retry_id, model_name=retry.model,
        ))
        retry.crop = PreparedSample(
            seed, path, roi, parent.buildings, chips, {retry.model: chips},
            seeds=parent.source_seeds, analysis_id=retry.retry_id, grouping_type="roi_retry",
            grouping_id=original.sample_id,
        )
        retry.imagery_receipt = {
        key: receipt[key] for key in ("sha256", "pixels_sha256_v1", "grid", "coverage")
            if key in receipt
        }
        retry.status = "prepared"


def resolve_roi_retry(
    retry: RoiRetry,
    candidates: list[Segmentation],
    original_rois: Mapping[str, PreparedSample],
    *,
    edge_margin: float,
    minimum_coverage: float,
    max_area_ratio: float,
    minimum_extension_area: float,
) -> None:
    """Promote only an interior same-model contour extending beyond the old ROI."""
    if retry.crop is None:
        return
    border = retry.crop.context_geometry.boundary

    def covering_fraction(fragment: Segmentation, candidate: Segmentation) -> float:
        source_roi = original_rois[fragment.sample_id].context_geometry
        if candidate.geometry.difference(source_roi).area < minimum_extension_area:
            return 0.0
        return _coverage(fragment, candidate, max_area_ratio)

    anchor = retry.fragments[0]
    matches = [
        (covering_fraction(anchor, item), item)
        for item in candidates
        if item.sample_id == retry.retry_id and item.geometry.distance(border) > edge_margin
    ]
    retry.fragment_coverage = max((value for value, _ in matches), default=0.0)
    if retry.fragment_coverage < minimum_coverage:
        retry.status = "no_replacement"
        return
    _, replacement = min(matches, key=lambda match: (-match[0], match[1].geometry.area, match[1].mask_id))
    retry.replacement = replacement
    retry.replaced_mask_ids = [
        fragment.mask_id for fragment in retry.fragments
        if covering_fraction(fragment, replacement) >= minimum_coverage
    ]
    retry.status = "recovered"
