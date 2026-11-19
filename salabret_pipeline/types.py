"""Shared data structures for project preparation and inference."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from affine import Affine
from shapely.geometry import Point, Polygon
from shapely.geometry.base import BaseGeometry


@dataclass(frozen=True)
class Seed:
    """One source geometry used only as a search seed."""

    sample_id: str
    source_fid: int
    point: Point
    priority_reliability: float | None = None
    selection_stratum: str | int | float | bool | None = None


@dataclass(frozen=True)
class Building:
    """One candidate building returned by the ICGC API."""

    building_id: str
    geometry: BaseGeometry
    distance_m: float
    contains_seed: bool
    properties: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class Parcel:
    """One cadastral parcel selected as the analysis extent."""

    parcel_id: str
    geometry: BaseGeometry
    contains_seed: bool
    properties: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class SpatialContextFeature:
    """One neutral geometry loaded from a user-configured context source."""

    context_id: str
    geometry: BaseGeometry
    source_name: str
    spatial_predicate: str
    matching_seed_ids: tuple[str, ...]
    properties: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class Chip:
    """A georeferenced model input derived from a context orthophoto."""

    chip_id: str
    sample_id: str
    building_id: str
    path: Path
    geometry: Polygon
    transform: Affine
    width: int
    height: int
    model_name: str | None = None


@dataclass(frozen=True)
class PreparedSample:
    """All cached spatial inputs for one parcel, building, or seed case."""

    seed: Seed
    context_path: Path
    context_geometry: Polygon
    buildings: tuple[Building, ...]
    chips: tuple[Chip, ...]
    chips_by_model: dict[str, tuple[Chip, ...]] = field(default_factory=dict)
    parcel: Parcel | None = None
    seeds: tuple[Seed, ...] = ()
    analysis_id: str | None = None
    grouping_type: str = "seed"
    grouping_id: str | None = None
    parcels: tuple[Parcel, ...] = ()
    spatial_context: tuple[SpatialContextFeature, ...] = ()

    def __post_init__(self) -> None:
        if len(self.source_seeds) > 1 and self.analysis_id is None:
            raise ValueError(
                "Prepared samples with multiple seeds require an analysis_id"
            )
        if any(chip.sample_id != self.sample_id for chip in self.chips):
            raise ValueError(
                "Prepared sample chips must use the analysis sample_id"
            )
        for model_name, model_chips in self.chips_by_model.items():
            if any(chip.sample_id != self.sample_id for chip in model_chips):
                raise ValueError(
                    "Prepared model crops must use the analysis sample_id"
                )
            if any(chip.model_name != model_name for chip in model_chips):
                raise ValueError(
                    "Prepared model crops must identify their target model"
                )

    @property
    def sample_id(self) -> str:
        """Return the stable ID used by chips, models, and outputs."""
        return self.analysis_id or self.seed.sample_id

    @property
    def source_seeds(self) -> tuple[Seed, ...]:
        """Return every original seed represented by this analysis case."""
        return self.seeds or (self.seed,)

    @property
    def source_seed_ids(self) -> tuple[str, ...]:
        """Return the stable IDs of all original source seeds."""
        return tuple(seed.sample_id for seed in self.source_seeds)

    @property
    def context_parcels(self) -> tuple[Parcel, ...]:
        """Return every cadastral parcel retained as context."""
        return self.parcels or ((self.parcel,) if self.parcel is not None else ())


@dataclass(frozen=True)
class Detection:
    """One model detection in both pixel and projected coordinates."""

    detection_id: str
    sample_id: str
    chip_id: str
    building_id: str
    model: str
    label: str
    score: float
    bbox_px: tuple[float, float, float, float]
    geometry: Polygon
    image_width: int
    image_height: int
    building_overlap: float = 0.0
    transform: Affine = field(default_factory=Affine.identity)
    appearance: dict[str, object] = field(default_factory=dict)
    native_geometry: BaseGeometry | None = None
    native_mask: np.ndarray | None = field(default=None, repr=False, compare=False)


@dataclass(frozen=True)
class Consensus:
    """A connected group of spatially agreeing cross-model detections."""

    consensus_id: str
    sample_id: str
    chip_id: str
    building_id: str
    detection_ids: tuple[str, ...]
    models: tuple[str, ...]
    bbox_px: tuple[float, float, float, float]
    geometry: Polygon
    mean_iou: float
    max_iom: float
    is_consensus: bool
    automatic_accepted: bool | None = None
    seed_centroid_distance_m: float | None = None
    result_rank: int | None = None
    is_primary: bool = False
    prompt_strategy: str = "median"
    prompt_detection_id: str | None = None
    prompt_touches_chip_edge: bool = False

    @property
    def accepted_for_segmentation(self) -> bool:
        """Return the automatic policy decision with legacy fallback."""
        return (
            self.is_consensus
            if self.automatic_accepted is None
            else self.automatic_accepted
        )


@dataclass(frozen=True)
class Segmentation:
    """One SAM2 mask generated from a consensus box."""

    mask_id: str
    consensus_id: str
    sample_id: str
    chip_id: str
    building_id: str
    geometry: BaseGeometry
    area_m2: float
    prompt_area_m2: float = 0.0
    axis_aligned_rectangularity: float = 0.0
    rotated_rectangularity: float = 0.0
    boundary_complexity: float = 0.0
    mask_to_prompt_area_ratio: float = 0.0
    prompt_overlap_fraction: float = 0.0
    box_like_flag: bool = False
    raw_mask_path: Path | None = None
    seed_centroid_distance_m: float | None = None
    result_rank: int | None = None
    is_primary: bool = False
    installation_id: str | None = None
    segmenter: str = "sam2"
    proposal_model: str | None = None
