"""Tests for configuration."""

import sys
from pathlib import Path

import pytest
import yaml

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from salabret_pipeline.config import (  # noqa: E402
    validate_consolidation,
    validate_imagery_provenance,
    validate_proposal_validation,
    validate_seed_priority,
    validate_segmentation,
)


def test_consolidation_duplicate_scope_is_explicit() -> None:
    """Model comparisons opt in while existing projects stay globally scoped."""
    assert validate_consolidation({}) == {
        "duplicates": {"scope": "global"}
    }
    assert validate_consolidation(
        {"duplicates": {"scope": "proposal_model", "iou_threshold": 0.5}}
    ) == {
        "duplicates": {"scope": "proposal_model", "iou_threshold": 0.5}
    }
    with pytest.raises(ValueError, match="duplicate scope"):
        validate_consolidation({"duplicates": {"scope": "same_model"}})
    with pytest.raises(ValueError, match="must be a mapping"):
        validate_consolidation({"duplicates": []})
    with pytest.raises(ValueError, match="must be a mapping"):
        validate_consolidation([])  # type: ignore[arg-type]


def test_segmentation_candidate_policy_is_explicit() -> None:
    """Segmentation accepts only the two supported candidate policies."""
    quality = {
        "minimum_prompt_overlap": 0.75,
        "maximum_mask_to_prompt_area_ratio": 1.25,
    }
    roi_retry = {
        "enabled": True,
        "edge_margin_px": 1.0,
        "minimum_fragment_coverage": 0.8,
    }
    assert validate_segmentation({}) == {
        "candidate_policy": "all",
        "quality": quality,
        "roi_retry": roi_retry,
    }
    assert validate_segmentation({"candidate_policy": "accepted_only"}) == {
        "candidate_policy": "accepted_only",
        "quality": quality,
        "roi_retry": roi_retry,
    }
    with pytest.raises(ValueError, match="candidate policy"):
        validate_segmentation({"candidate_policy": "accepted"})
    with pytest.raises(ValueError, match="quality must be a mapping"):
        validate_segmentation({"quality": []})
    with pytest.raises(ValueError, match="between 0 and 1"):
        validate_segmentation(
            {"quality": {"minimum_prompt_overlap": 1.1}}
        )
    with pytest.raises(ValueError, match="must be positive"):
        validate_segmentation(
            {"quality": {"maximum_mask_to_prompt_area_ratio": 0}}
        )


def test_roi_retry_configuration_is_validated() -> None:
    """Keep the one-pixel tolerance explicit and allow a plan to disable retry."""
    setting = {"enabled": False, "edge_margin_px": 0, "minimum_fragment_coverage": 0.9}
    assert validate_segmentation({"roi_retry": setting})["roi_retry"] == setting
    with pytest.raises(ValueError, match="boolean enabled"):
        validate_segmentation({"roi_retry": {"enabled": "false"}})
    with pytest.raises(ValueError, match="edge_margin_px"):
        validate_segmentation({"roi_retry": {"edge_margin_px": -1}})
    with pytest.raises(ValueError, match="minimum_fragment_coverage"):
        validate_segmentation({"roi_retry": {"minimum_fragment_coverage": 0}})


def test_config_exists():
    """Test that config.yaml exists."""
    config_path = PROJECT_ROOT / "config.yaml"
    assert config_path.exists(), f"Config not found: {config_path}"


def test_config_valid():
    """Test that config.yaml is valid YAML."""
    config_path = PROJECT_ROOT / "config.yaml"
    config = yaml.safe_load(open(config_path))
    assert isinstance(config, dict), "Config should be a dictionary"


def test_config_required_keys():
    """Test that required keys are present in config."""
    config_path = PROJECT_ROOT / "config.yaml"
    config = yaml.safe_load(open(config_path))
    required = ["project_name", "ortho_path", "output_path"]
    for key in required:
        assert key in config, f"Missing required key: {key}"


def test_modules_dir_exists():
    """Test that modules directory exists."""
    modules_dir = PROJECT_ROOT / "modules"
    assert modules_dir.exists(), f"Modules dir not found: {modules_dir}"


def test_langsam_module_exists():
    """Test that langsam module exists."""
    langsam_dir = PROJECT_ROOT / "modules" / "langsam"
    assert langsam_dir.exists(), f"LangSAM module not found: {langsam_dir}"
    assert (langsam_dir / "__init__.py").exists(), "LangSAM __init__.py not found"
    assert (langsam_dir / "langsam.py").exists(), "LangSAM langsam.py not found"
    assert (langsam_dir / "config.yaml").exists(), "LangSAM config.yaml not found"


def test_res_dir_exists():
    """Test that res directory exists with subdirectories."""
    res_dir = PROJECT_ROOT / "res"
    assert res_dir.exists(), f"Res dir not found: {res_dir}"
    assert (res_dir / "data").exists(), "Res/data not found"
    assert (res_dir / "qgis").exists(), "Res/qgis not found"


def test_sandbox_dir_exists():
    """Test that sandbox directory exists."""
    sandbox_dir = PROJECT_ROOT / "sandbox"
    assert sandbox_dir.exists(), f"Sandbox dir not found: {sandbox_dir}"
    assert (sandbox_dir / "data").exists(), "Sandbox/data not found"
    assert (sandbox_dir / "models").exists(), "Sandbox/models not found"


def test_dist_dir_exists():
    """Test that dist directory exists."""
    dist_dir = PROJECT_ROOT / "dist"
    assert dist_dir.exists(), f"Dist dir not found: {dist_dir}"
    assert (dist_dir / "masks").exists(), "Dist/masks not found"


def test_seed_priority_is_disabled_by_default() -> None:
    """A seed must not rank model results unless explicitly configured."""
    assert validate_seed_priority({}) == {
        "strategy": "none",
        "reliability_attribute": None,
        "minimum_reliability": 0.0,
    }


def test_seed_priority_rejects_an_invalid_reliability_threshold() -> None:
    """Reliability is normalized so ambiguous source values fail early."""
    with pytest.raises(ValueError, match="between 0 and 1"):
        validate_seed_priority({"minimum_reliability": 20})


def test_proposal_validation_normalizes_thresholds() -> None:
    """Grouped-crop validation settings should be typed before model loading."""
    config = validate_proposal_validation(
        {
            "enabled": True,
            "proposal_model": "solarseg",
            "model": "owlv2",
            "output_model": "owlv2_crop",
            "positive_labels": [" solar panel array "],
            "negative_labels": ["building shadow"],
            "score_threshold": "0.01",
            "minimum_positive_score": "0.02",
            "minimum_positive_negative_ratio": "0.65",
            "minimum_proposal_iom": "0.25",
            "clear_proposal_score": "0.70",
            "max_gap_m": 2,
            "crop_padding_px": 12,
        }
    )

    assert config["positive_labels"] == ["solar panel array"]
    assert config["minimum_positive_negative_ratio"] == 0.65
    assert config["minimum_proposal_iom"] == 0.25
    assert config["clear_proposal_score"] == 0.70


def test_proposal_validation_rejects_obsolete_high_confidence_thresholds() -> None:
    """The old OWLv2-dependent override cannot silently change policy."""
    with pytest.raises(ValueError, match="obsolete"):
        validate_proposal_validation(
            {
                "enabled": True,
                "proposal_model": "solarseg",
                "model": "owlv2",
                "output_model": "owlv2_crop",
                "positive_labels": ["solar panel array"],
                "negative_labels": ["building shadow"],
                "high_confidence_proposal_score": 0.90,
            }
        )


def test_proposal_validation_rejects_overlapping_labels() -> None:
    """One prompt cannot simultaneously vote for and against a proposal."""
    with pytest.raises(ValueError, match="both positive and negative"):
        validate_proposal_validation(
            {
                "enabled": True,
                "proposal_model": "solarseg",
                "model": "owlv2",
                "output_model": "owlv2_crop",
                "positive_labels": ["solar panel array"],
                "negative_labels": ["solar panel array"],
            }
        )


def test_proposal_validation_rejects_a_non_validator_model() -> None:
    """Native proposal models cannot be configured as text validators."""
    with pytest.raises(ValueError, match="validator role"):
        validate_proposal_validation(
            {
                "enabled": True,
                "proposal_model": "solarseg",
                "model": "solarseg",
                "output_model": "solarseg_crop",
                "positive_labels": ["solar panel array"],
                "negative_labels": ["building shadow"],
            }
        )


def test_imagery_provenance_requires_an_explicit_date_or_edition() -> None:
    """Case cards must not infer imagery provenance from a layer name."""
    assert validate_imagery_provenance(
        {
            "provider": " ICGC ",
            "product": "Ortofoto Territorial de Catalunya",
            "year": 2024,
        }
    )["provider"] == "ICGC"
    assert validate_imagery_provenance(
        {
            "provider": "External provider",
            "product": "Reference imagery",
            "year": "2023-2024 edition",
        }
    )["year"] == "2023-2024 edition"
    with pytest.raises(ValueError, match="date or edition"):
        validate_imagery_provenance(
            {
                "provider": "ICGC",
                "product": "Ortofoto Territorial de Catalunya",
                "year": "",
            }
        )
