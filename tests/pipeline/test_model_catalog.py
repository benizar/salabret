"""Tests for explicit project model capabilities and role assignment."""

import pytest

from salabret_pipeline.model_catalog import (
    DEFAULT_NEGATIVE_LABELS,
    effective_model_settings,
    list_model_definitions,
    model_definition,
    normalize_crop_profiles,
    normalize_model_settings,
    normalize_model_roles,
    normalize_vocabulary,
    project_model_names,
)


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
