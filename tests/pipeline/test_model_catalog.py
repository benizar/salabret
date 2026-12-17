"""Tests for explicit project model capabilities and role assignment."""

import pytest
from pathlib import Path
import shutil
from typing import Any
import yaml

import salabret_pipeline.config as model_config
import salabret_pipeline.models as model_runners

from salabret_pipeline.model_catalog import (
    DEFAULT_NEGATIVE_LABELS,
    effective_model_settings,
    list_model_definitions,
    model_definition,
    list_model_manifests,
    model_manifest,
    normalize_crop_profiles,
    normalize_model_settings,
    normalize_model_roles,
    normalize_vocabulary,
    project_model_names,
)


def test_new_model_yaml_is_discovered_and_dispatched_without_name_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A new task can reuse an adapter through a YAML-only model registration."""
    root = model_config.PROJECT_ROOT
    shutil.copytree(root / "modules", tmp_path / "modules")
    shutil.copytree(root / "res/catalogs", tmp_path / "res/catalogs")
    config = model_config.load_model_config("solarseg")
    config["module"] = "bicycle-racks"
    config["model_name"] = "example/bicycle-rack-segmentation"
    config["project_model"]["label"] = "Bicycle racks"
    config["provenance"]["target_classes"] = ["bicycle rack"]
    path = tmp_path / "modules/bicycle-racks/config.yaml"
    path.parent.mkdir()
    path.write_text(yaml.safe_dump(config), encoding="utf-8")
    monkeypatch.setattr(model_config, "PROJECT_ROOT", tmp_path)
    assert "bicycle-racks" in project_model_names()
    definition = model_definition("bicycle-racks")
    assert definition.label == "Bicycle racks"
    assert definition.download["model_name"] == "example/bicycle-rack-segmentation"
    captured: dict[str, Any] = {}

    def fake_runner(
        settings: dict[str, Any], device: str, cache: Path,
    ) -> tuple[Any, Any]:
        captured.update(model=settings["model_name"], device=device, cache=cache)
        return lambda _image: [], lambda: None

    monkeypatch.setattr("salabret_pipeline.detectors.ultralytics._hf_ultralytics_segmentation_runner", fake_runner)
    model_runners._runner_for("bicycle-racks", config, "cpu", tmp_path / "weights")
    assert captured["model"] == config["model_name"]
    from salabret_web.projects import model_catalog_descriptors
    assert "bicycle-racks" in {item["name"] for item in model_catalog_descriptors()}
    # The loader observes edits while retaining a cache of parsed file revisions.
    config["project_model"]["label"] = "Updated bicycle rack checkpoint"
    path.write_text(yaml.safe_dump(config), encoding="utf-8")
    assert model_definition("bicycle-racks").label == "Updated bicycle rack checkpoint"
    config["adapter"] = "arbitrary.python.import"
    path.write_text(yaml.safe_dump(config), encoding="utf-8")
    with pytest.raises(ValueError, match="unsupported inference adapter"):
        model_definition("bicycle-racks")


def test_registry_separates_planned_candidates_and_known_adapters() -> None:
    """SAM3 metadata is inspectable without pretending inference is integrated."""
    records = {item["name"]: item for item in list_model_manifests()}
    assert records["sam3"]["status"] == "planned"
    assert records["sam3"]["download"]["gated"] is True
    assert "sam3" not in project_model_names()
    with pytest.raises(ValueError, match="executable project detector"):
        model_definition("sam3")
    assert model_manifest("solarseg")["provenance"]["publisher"] == "finloop"


def test_model_config_cannot_escape_its_directory() -> None:
    """Model identifiers must not become arbitrary filesystem reads."""
    with pytest.raises(ValueError, match="Invalid model identifier"):
        model_config.load_model_config("../config")


def test_default_confusers_include_parking_lots() -> None:
    """Marked parking areas must remain explicit aerial-image confusers."""
    assert "parking lot" in DEFAULT_NEGATIVE_LABELS


def test_catalog_separates_native_proposals_from_zero_shot_validators() -> None:
    """The workbench must not present every detector as an equivalent model."""
    definitions = {item.name: item for item in list_model_definitions()}

    assert project_model_names() == set(definitions)
    assert definitions["solarseg"].native_masks is True
    assert definitions["solarseg"].kind == "specialized"
    assert definitions["solarseg"].roles == ("proposal",)
    assert definitions["solarseg"].supports_vocabulary is False
    assert definitions["solarseg"].input_preprocessing == {
        "mode": "square_resize",
        "size_parameter": "image_size_px",
    }
    assert definitions["agademer"].roles == ("proposal",)
    assert definitions["agademer"].native_masks is False
    assert definitions["deeppvmapper"].roles == ("proposal",)
    assert definitions["deeppvmapper"].native_masks is True
    assert definitions["deeppvmapper"].expected_chip_size_m == 80
    assert definitions["solarseg"].crop_profile == {
        "strategy": "regular_grid",
        "size_m": 80.0,
        "overlap_m": 32.0,
    }
    assert definitions["agademer"].crop_profile["size_m"] == 192
    assert definitions["owlv2"].input_preprocessing["size_px"] == 960
    for name in ("groundingdino", "owlv2", "yoloworld", "omdet"):
        assert definitions[name].kind == "zero_shot"
        assert definitions[name].text_conditioned is True
        assert definitions[name].supports_vocabulary is True
        assert definitions[name].roles == ("validator", "evidence")
        assert definitions[name].configurable_parameters
        assert definitions[name].crop_profile["strategy"] == "proposal_centered"


def test_crop_profiles_apply_sparse_model_specific_overrides() -> None:
    """A project can calibrate one model without creating a shared crop."""
    profiles = normalize_crop_profiles(
        {"crop_profiles": {"solarseg": {"overlap_m": 24}}},
        ["solarseg", "groundingdino"],
    )

    assert profiles["solarseg"]["size_m"] == 80
    assert profiles["solarseg"]["overlap_m"] == 24
    assert profiles["groundingdino"]["minimum_size_m"] == 96


def test_normalize_model_roles_supports_legacy_project_configuration() -> None:
    """Existing proposal-validation config maps to explicit model roles."""
    roles = normalize_model_roles(
        {
            "models": ["solarseg", "groundingdino"],
            "proposal_validation": {
                "enabled": True,
                "proposal_model": "solarseg",
                "model": "owlv2",
            },
        }
    )

    assert roles == {
        "proposal": ["solarseg"],
        "validator": ["owlv2"],
        "evidence": ["groundingdino"],
    }


def test_model_role_rejects_an_incompatible_assignment() -> None:
    """A zero-shot box detector cannot silently become a mask proposal model."""
    with pytest.raises(ValueError, match="proposal role"):
        normalize_model_roles(
            {
                "models": ["groundingdino"],
                "model_roles": {
                    "proposal": ["groundingdino"],
                    "validator": [],
                    "evidence": [],
                },
            }
        )

    assert "validator" in model_definition("owlv2").roles


def test_effective_model_settings_inherit_and_override_vocabulary() -> None:
    """A sparse model vocabulary inherits omitted sides from the project."""
    pipeline = {
        "vocabulary": {
            "positive_labels": ["solar rows"],
            "negative_labels": ["roof shadow"],
        },
        "model_settings": {
            "owlv2": {
                "score_threshold": 0.2,
                "vocabulary": {"positive_labels": ["PV module grid"]},
            }
        },
    }

    settings = effective_model_settings(pipeline, "owlv2")

    assert settings["vocabulary"] == {
        "positive_labels": ["PV module grid"],
        "negative_labels": ["roof shadow"],
    }
    assert settings["vocabulary_source"] == "model"
    assert settings["parameters"]["score_threshold"] == 0.2


@pytest.mark.parametrize(
    ("pipeline", "message"),
    [
        (
            {"vocabulary": {"positive_labels": [1], "negative_labels": ["roof"]}},
            "must contain strings",
        ),
        (
            {"model_settings": {"owlv2": {"score_threshold": float("nan")}}},
            "must be finite",
        ),
        (
            {"model_settings": {"solarseg": {"vocabulary": {"positive_labels": ["PV"]}}}},
            "does not support vocabulary",
        ),
    ],
)
def test_model_configuration_rejects_invalid_values(
    pipeline: dict[str, object],
    message: str,
) -> None:
    """Vocabulary and parameter contracts reject ambiguous persisted values."""
    with pytest.raises(ValueError, match=message):
        if "vocabulary" in pipeline:
            normalize_vocabulary(pipeline)
        else:
            normalize_model_settings(pipeline)


def test_groundingdino_rejects_inverted_input_edges() -> None:
    """Adaptive resize cannot use a shortest edge above its maximum edge."""
    with pytest.raises(ValueError, match="shortest input edge"):
        effective_model_settings(
            {
                "model_settings": {
                    "groundingdino": {
                        "shortest_edge_px": 1024,
                        "longest_edge_px": 768,
                    }
                }
            },
            "groundingdino",
        )
