"""Shared pipeline configuration validation helpers."""

from __future__ import annotations

import math
from collections.abc import Mapping
from copy import deepcopy
from functools import lru_cache
from pathlib import Path
import re
from typing import Any

import yaml


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def model_config_paths() -> tuple[Path, ...]:
    """Discover model YAML files without maintaining a model-name list."""
    return tuple(sorted((PROJECT_ROOT / "modules").glob("*/config.yaml")))


def model_config_path(model_name: str) -> Path:
    """Resolve the registry path of a valid model identifier."""
    if not re.fullmatch(r"[a-z0-9]+(?:[-_][a-z0-9]+)*", model_name):
        raise ValueError(f"Invalid model identifier: {model_name}")
    return PROJECT_ROOT / "modules" / model_name / "config.yaml"


def load_model_config(model_name: str) -> dict[str, Any]:
    """Load one model-specific YAML configuration."""
    path = model_config_path(model_name)
    if not path.exists():
        raise FileNotFoundError(f"Model configuration not found: {path}")
    state = path.stat()
    config = deepcopy(_read_model_yaml(path, state.st_mtime_ns, state.st_size))
    if not isinstance(config, dict):
        raise ValueError(f"Model configuration must be a mapping: {path}")
    if config.get("module") != model_name:
        raise ValueError(f"Model identifier does not match its directory: {path}")
    return config


@lru_cache(maxsize=128)
def _read_model_yaml(path: Path, mtime_ns: int, size: int) -> Any:
    """Cache YAML parsing by file revision while returning isolated copies."""
    with path.open(encoding="utf-8") as stream:
        return yaml.safe_load(stream) or {}


def load_task_defaults() -> dict[str, Any]:
    """Read explicit task presets and compatibility defaults from YAML."""
    path = PROJECT_ROOT / "res" / "catalogs" / "task-defaults.yaml"
    with path.open(encoding="utf-8") as stream:
        config = yaml.safe_load(stream)
    if not isinstance(config, dict) or config.get("schema_version") != 1:
        raise ValueError(f"Invalid task defaults: {path}")
    return config


def validate_seed_priority(config: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize optional seed-distance prioritization settings."""
    strategy = str(config.get("strategy", "none"))
    if strategy not in {"none", "seed_distance"}:
        raise ValueError(f"Unsupported seed priority strategy: {strategy}")

    attribute = config.get("reliability_attribute")
    if attribute is not None and (
        not isinstance(attribute, str) or not attribute.strip()
    ):
        raise ValueError("Seed reliability_attribute must be a non-empty string")

    minimum = float(config.get("minimum_reliability", 0.0))
    if not math.isfinite(minimum) or not 0.0 <= minimum <= 1.0:
        raise ValueError("Seed minimum_reliability must be between 0 and 1")
    return {
        "strategy": strategy,
        "reliability_attribute": attribute,
        "minimum_reliability": minimum,
    }


def validate_segmentation(config: dict[str, Any]) -> dict[str, Any]:
    """Validate which detector candidates may become segmentation masks."""
    candidate_policy = str(config.get("candidate_policy", "all"))
    if candidate_policy not in {"all", "accepted_only"}:
        raise ValueError(
            f"Unsupported segmentation candidate policy: {candidate_policy}"
        )
    quality = config.get("quality", {})
    if not isinstance(quality, Mapping):
        raise ValueError("Segmentation quality must be a mapping")
    minimum_prompt_overlap = float(
        quality.get("minimum_prompt_overlap", 0.75)
    )
    maximum_area_ratio = float(
        quality.get("maximum_mask_to_prompt_area_ratio", 1.25)
    )
    if (
        not math.isfinite(minimum_prompt_overlap)
        or not 0.0 <= minimum_prompt_overlap <= 1.0
    ):
        raise ValueError(
            "Segmentation minimum_prompt_overlap must be between 0 and 1"
        )
    if not math.isfinite(maximum_area_ratio) or maximum_area_ratio <= 0:
        raise ValueError(
            "Segmentation maximum_mask_to_prompt_area_ratio must be positive"
        )
    roi_retry = config.get("roi_retry", {})
    if not isinstance(roi_retry, Mapping) or type(roi_retry.get("enabled", True)) is not bool:
        raise ValueError("Segmentation roi_retry must be a mapping with a boolean enabled")
    edge_margin = float(roi_retry.get("edge_margin_px", 1))
    minimum_coverage = float(roi_retry.get("minimum_fragment_coverage", 0.8))
    if not math.isfinite(edge_margin) or edge_margin < 0:
        raise ValueError("ROI retry edge_margin_px must be non-negative")
    if not 0 < minimum_coverage <= 1:
        raise ValueError("ROI retry minimum_fragment_coverage must be in (0, 1]")
    return {
        **config,
        "candidate_policy": candidate_policy,
        "roi_retry": {
            "enabled": roi_retry.get("enabled", True),
            "edge_margin_px": edge_margin,
            "minimum_fragment_coverage": minimum_coverage,
        },
        "quality": {
            **quality,
            "minimum_prompt_overlap": minimum_prompt_overlap,
            "maximum_mask_to_prompt_area_ratio": maximum_area_ratio,
        },
    }


def validate_consolidation(config: Mapping[str, Any]) -> dict[str, Any]:
    """Validate duplicate scope while preserving consolidation thresholds."""
    if not isinstance(config, Mapping):
        raise ValueError("Consolidation must be a mapping")
    duplicates = config.get("duplicates", {})
    if not isinstance(duplicates, Mapping):
        raise ValueError("Consolidation duplicates must be a mapping")
    scope = str(duplicates.get("scope", "global"))
    if scope not in {"global", "proposal_model"}:
        raise ValueError(f"Unsupported duplicate scope: {scope}")
    return {
        **config,
        "duplicates": {**duplicates, "scope": scope},
    }


def validate_chip_seams(config: object) -> dict[str, bool | float]:
    """Validate matching of complementary and contained cuts across model chips."""
    if not isinstance(config, Mapping) or type(config.get("enabled", True)) is not bool:
        raise ValueError("Consolidation chip_seams requires a mapping with a boolean enabled")
    threshold = float(config.get("minimum_overlap_iou", 0.8))
    if not 0 < threshold <= 1:
        raise ValueError("Chip seam minimum_overlap_iou must be in (0, 1]")
    visible = float(config.get("minimum_visible_iou", 0.75))
    if not 0 < visible <= 1:
        raise ValueError("Chip seam minimum_visible_iou must be in (0, 1]")
    margin = float(config.get("edge_margin_px", 6.0))
    if not math.isfinite(margin) or margin < 0:
        raise ValueError("Chip seam edge_margin_px must be finite and non-negative")
    return {
        "enabled": config.get("enabled", True),
        "minimum_overlap_iou": threshold,
        "minimum_visible_iou": visible,
        "edge_margin_px": margin,
    }


def validate_proposal_validation(config: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize optional grouped-crop proposal validation."""
    normalized = dict(config)
    normalized["enabled"] = bool(config.get("enabled", False))
    if not normalized["enabled"]:
        return normalized

    for key in ("proposal_model", "model", "output_model"):
        value = config.get(key)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"Proposal validation {key} must be a non-empty string")
        normalized[key] = value.strip()

    role_requirements = {
        normalized["proposal_model"]: "proposal",
        normalized["model"]: "validator",
    }
    for model_name, required_role in role_requirements.items():
        model_config = load_model_config(model_name)
        contract = model_config.get("project_model", {})
        roles = contract.get("roles", []) if isinstance(contract, dict) else []
        if required_role not in roles:
            raise ValueError(
                f"Model {model_name} does not support the {required_role} role"
            )

    labels: dict[str, list[str]] = {}
    for key in ("positive_labels", "negative_labels"):
        values = config.get(key)
        if not isinstance(values, list) or not values or not all(
            isinstance(value, str) and value.strip() for value in values
        ):
            raise ValueError(
                f"Proposal validation {key} must contain non-empty strings"
            )
        labels[key] = [value.strip() for value in values]
        normalized[key] = labels[key]
    if set(labels["positive_labels"]).intersection(labels["negative_labels"]):
        raise ValueError("Proposal validation labels cannot be both positive and negative")

    bounded_values = {
        "score_threshold": float(config.get("score_threshold", 0.01)),
        "minimum_positive_score": float(
            config.get("minimum_positive_score", 0.02)
        ),
        "minimum_proposal_iom": float(config.get("minimum_proposal_iom", 0.25)),
        "clear_proposal_score": float(config.get("clear_proposal_score", 0.70)),
    }
    obsolete_keys = (
        "high_confidence_proposal_score",
        "high_confidence_minimum_positive_score",
    )
    if any(config.get(key) is not None for key in obsolete_keys):
        raise ValueError(
            "Proposal validation high-confidence thresholds are obsolete; "
            "use clear_proposal_score"
        )
    if any(
        not math.isfinite(value) or not 0.0 <= value <= 1.0
        for value in bounded_values.values()
    ):
        raise ValueError("Proposal validation score thresholds must be between 0 and 1")
    normalized.update(bounded_values)

    ratio = float(config.get("minimum_positive_negative_ratio", 1.0))
    gap = float(config.get("max_gap_m", 0.0))
    padding = int(config.get("crop_padding_px", 0))
    if not math.isfinite(ratio) or ratio < 0:
        raise ValueError("Proposal validation score ratio cannot be negative")
    if not math.isfinite(gap) or gap < 0:
        raise ValueError("Proposal validation max_gap_m cannot be negative")
    if padding < 0:
        raise ValueError("Proposal validation crop_padding_px cannot be negative")
    normalized.update(
        {
            "minimum_positive_negative_ratio": ratio,
            "max_gap_m": gap,
            "crop_padding_px": padding,
        }
    )
    return normalized


def validate_imagery_provenance(config: dict[str, Any]) -> dict[str, Any]:
    """Require explicit imagery provider, product, and date or edition."""
    normalized = dict(config)
    for key in ("provider", "product"):
        value = config.get(key)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"Project imagery {key} must be a non-empty string")
        normalized[key] = value.strip()
    year = config.get("year")
    if isinstance(year, bool):
        raise ValueError("Project imagery date or edition must be explicit")
    if isinstance(year, int):
        if not 1900 <= year <= 2100:
            raise ValueError("Project imagery year must be between 1900 and 2100")
        normalized["year"] = year
    elif isinstance(year, str) and year.strip() and len(year.strip()) <= 100:
        normalized["year"] = year.strip()
    else:
        raise ValueError("Project imagery date or edition must be explicit")
    return normalized


def project_path(value: str | Path) -> Path:
    """Resolve a configured path relative to the project root."""
    path = Path(value)
    return path if path.is_absolute() else PROJECT_ROOT / path


def project_relative_path(path: Path) -> str:
    """Return a portable project-relative path when possible."""
    try:
        return path.resolve().relative_to(PROJECT_ROOT.resolve()).as_posix()
    except ValueError:
        return str(path)
