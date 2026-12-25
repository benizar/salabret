"""Discover project detector capabilities from model module configuration."""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from typing import Any

from .config import load_model_config, load_task_defaults, model_config_paths
from .model_adapters import DETECTOR_ADAPTERS, SEGMENTER_ADAPTERS


_MODEL_ROLES = {"proposal", "validator", "evidence"}
_LEGACY_VOCABULARY = load_task_defaults()["legacy_vocabulary"]
DEFAULT_POSITIVE_LABELS = tuple(_LEGACY_VOCABULARY["positive_labels"])
DEFAULT_NEGATIVE_LABELS = tuple(_LEGACY_VOCABULARY["negative_labels"])


def model_manifest(name: str) -> dict[str, Any]:
    """Describe origin, artifacts, resources and implementation status of a model."""
    return _model_manifest(name, load_model_config(name))


def _model_manifest(name: str, config: Mapping[str, Any]) -> dict[str, Any]:
    catalog = config.get("catalog")
    if not isinstance(catalog, Mapping):
        raise ValueError(f"Model {name} is missing catalog metadata")
    status = catalog.get("status")
    if status not in {"ready", "planned"}:
        raise ValueError(f"Model {name} has invalid implementation status")
    kind = catalog.get("type")
    if status == "ready" and not config.get("adapter"):
        raise ValueError(f"Model {name} is missing an inference adapter")
    if status == "ready":
        supported = (
            DETECTOR_ADAPTERS if kind == "detector"
            else SEGMENTER_ADAPTERS if kind == "segmenter" else ()
        )
        if config["adapter"] not in supported:
            raise ValueError(f"Model {name} declares an unsupported inference adapter")
    for field in ("provenance", "download", "resources"):
        if not isinstance(config.get(field), Mapping):
            raise ValueError(f"Model {name} requires {field} metadata")
    provenance = config["provenance"]
    if not provenance.get("publisher") or not provenance.get("model_card"):
        raise ValueError(f"Model {name} requires a publisher and model card")
    if not config.get("model_name") or not config["download"].get("provider"):
        raise ValueError(f"Model {name} requires a downloadable artifact")
    if config["download"]["provider"] not in {
        "huggingface_hub", "transformers_pretrained", "ultralytics_asset",
    }:
        raise ValueError(f"Model {name} has an unsupported download provider")
    if (status == "ready" and config["download"]["provider"] == "huggingface_hub"
            and not config.get("weights_file")):
        raise ValueError(f"Model {name} requires a weights filename")
    return {
        "name": name, "status": status,
        "type": kind,
        "order": int(catalog.get("order", 100)),
        "label": config.get("project_model", {}).get(
            "label", catalog.get("label", name),
        ),
        "adapter": config.get("adapter"),
        "model_name": config["model_name"],
        "model_revision": config.get("model_revision"),
        "weights_file": config.get("weights_file"),
        **({"weights_sha256": config["weights_sha256"]} if config.get("weights_sha256") else {}),
        "provenance": dict(provenance),
        "download": dict(config["download"]),
        "resources": dict(config["resources"]),
        "blocking_reason": catalog.get("blocking_reason"),
    }


def list_model_manifests() -> tuple[dict[str, Any], ...]:
    """Discover ready models and planned candidates, omitting legacy modules."""
    records = [
        model_manifest(path.parent.name)
        for path in model_config_paths()
        if "catalog" in load_model_config(path.parent.name)
    ]
    return tuple(sorted(records, key=lambda item: (item["order"], item["name"])))


@dataclass(frozen=True)
class ModelDefinition:
    """One executable detector and its supported pipeline roles."""

    name: str
    label: str
    family: str
    roles: tuple[str, ...]
    native_masks: bool
    text_conditioned: bool
    kind: str
    supports_vocabulary: bool
    crop_profile: dict[str, object]
    input_preprocessing: dict[str, object]
    expected_chip_size_m: float | None
    configurable_parameters: dict[str, dict[str, object]]
    defaults: dict[str, object]
    summary: str
    adapter: str
    provenance: dict[str, Any]
    download: dict[str, Any]
    resources: dict[str, Any]

    def as_dict(self) -> dict[str, object]:
        """Return a JSON-safe model descriptor for control-plane clients."""
        return asdict(self)


def _validate_input_parameters(
    definition: ModelDefinition,
    parameters: Mapping[str, object],
) -> None:
    preprocessing = definition.input_preprocessing
    mode = preprocessing["mode"]
    if mode == "fixed_square_resize":
        return
    if mode == "square_resize":
        parameter_name = str(preprocessing["size_parameter"])
        if int(parameters[parameter_name]) <= 0:
            raise ValueError(f"Model {definition.name} input size must be positive")
        return
    shortest = int(parameters[str(preprocessing["shortest_edge_parameter"])])
    longest = int(parameters[str(preprocessing["longest_edge_parameter"])])
    if shortest <= 0 or longest <= 0:
        raise ValueError(f"Model {definition.name} input edges must be positive")
    if shortest > longest:
        raise ValueError(
            f"Model {definition.name} shortest input edge cannot exceed its longest edge"
        )


def _crop_profile(
    name: str,
    kind: str,
    value: Mapping[str, object],
) -> dict[str, object]:
    profile = dict(value)
    strategy = str(profile.get("strategy", ""))
    expected_strategy = (
        "regular_grid" if kind == "specialized" else "proposal_centered"
    )
    if strategy != expected_strategy:
        raise ValueError(
            f"Model {name} crop strategy must be {expected_strategy}"
        )
    numeric_keys = (
        ("size_m", "overlap_m")
        if strategy == "regular_grid"
        else ("padding_m", "minimum_size_m", "maximum_size_m")
    )
    for key in numeric_keys:
        raw = profile.get(key)
        if isinstance(raw, bool):
            raise ValueError(f"Model {name} crop {key} must be finite")
        try:
            number = float(raw)
        except (TypeError, ValueError) as error:
            raise ValueError(f"Model {name} crop {key} must be finite") from error
        if not math.isfinite(number):
            raise ValueError(f"Model {name} crop {key} must be finite")
        profile[key] = number
    if strategy == "regular_grid":
        size = float(profile["size_m"])
        overlap = float(profile["overlap_m"])
        if size <= 0 or overlap < 0 or overlap >= size:
            raise ValueError(
                f"Model {name} crop overlap must be in [0, size)"
            )
    else:
        padding = float(profile["padding_m"])
        minimum = float(profile["minimum_size_m"])
        maximum = float(profile["maximum_size_m"])
        if padding < 0 or minimum <= 0 or maximum < minimum:
            raise ValueError(
                f"Model {name} proposal crop dimensions are invalid"
            )
    return profile


def model_definition(name: str) -> ModelDefinition:
    """Load and validate one registered project detector definition."""
    try:
        config = load_model_config(name)
    except FileNotFoundError as error:
        raise ValueError(f"Unsupported project detector: {name}") from error
    return _model_definition(name, config, _model_manifest(name, config))


def _model_definition(
    name: str, config: Mapping[str, Any], manifest: Mapping[str, Any],
) -> ModelDefinition:
    if manifest["type"] != "detector" or manifest["status"] != "ready":
        raise ValueError(f"Model {name} is not an executable project detector")
    contract = config.get("project_model")
    if not isinstance(contract, dict):
        raise ValueError(f"Model {name} is missing project_model metadata")
    raw_roles = contract.get("roles", [])
    if not isinstance(raw_roles, list) or not raw_roles:
        raise ValueError(f"Model {name} must declare at least one project role")
    roles = tuple(str(value) for value in raw_roles)
    invalid_roles = sorted(set(roles) - _MODEL_ROLES)
    if invalid_roles:
        raise ValueError(
            f"Model {name} declares unsupported roles: {', '.join(invalid_roles)}"
        )
    kind = str(
        contract.get("kind")
        or ("zero_shot" if contract.get("text_conditioned") else "specialized")
    )
    if kind not in {"specialized", "zero_shot"}:
        raise ValueError(f"Model {name} declares unsupported kind: {kind}")
    raw_crop_profile = contract.get("crop_profile")
    if not isinstance(raw_crop_profile, Mapping):
        raise ValueError(f"Model {name} is missing crop_profile metadata")
    raw_parameters = contract.get("configurable_parameters", {})
    if not isinstance(raw_parameters, Mapping):
        raise ValueError(f"Model {name} configurable_parameters must be a mapping")
    parameters: dict[str, dict[str, object]] = {}
    defaults: dict[str, object] = {}
    for parameter_name, raw_schema in raw_parameters.items():
        if not isinstance(raw_schema, Mapping):
            raise ValueError(
                f"Model {name} parameter {parameter_name} must be a mapping"
            )
        schema = dict(raw_schema)
        if schema.get("type") not in {"number", "integer", "boolean"}:
            raise ValueError(
                f"Model {name} parameter {parameter_name} has an invalid type"
            )
        if "default" not in schema:
            raise ValueError(
                f"Model {name} parameter {parameter_name} requires a default"
            )
        parameters[str(parameter_name)] = schema
        defaults[str(parameter_name)] = schema["default"]
    raw_preprocessing = contract.get("input_preprocessing", {})
    if not isinstance(raw_preprocessing, Mapping):
        raise ValueError(f"Model {name} input_preprocessing must be a mapping")
    preprocessing = dict(raw_preprocessing)
    if preprocessing.get("mode") not in {
        "square_resize",
        "fixed_square_resize",
        "short_long_resize",
    }:
        raise ValueError(f"Model {name} declares invalid input preprocessing")
    mode = preprocessing["mode"]
    if mode == "square_resize":
        parameter_name = preprocessing.get("size_parameter")
        if parameter_name not in parameters:
            raise ValueError(
                f"Model {name} input preprocessing references an unknown size parameter"
            )
    elif mode == "fixed_square_resize":
        size_px = preprocessing.get("size_px")
        if isinstance(size_px, bool) or not isinstance(size_px, int) or size_px <= 0:
            raise ValueError(f"Model {name} fixed input size must be a positive integer")
    else:
        for edge_name in ("shortest_edge_parameter", "longest_edge_parameter"):
            if preprocessing.get(edge_name) not in parameters:
                raise ValueError(
                    f"Model {name} input preprocessing references an unknown edge parameter"
                )
    definition = ModelDefinition(
        name=name,
        label=str(contract.get("label") or name),
        family=str(contract.get("family") or "unspecified"),
        roles=roles,
        native_masks=bool(contract.get("native_masks", False)),
        text_conditioned=bool(contract.get("text_conditioned", False)),
        kind=kind,
        supports_vocabulary=bool(
            contract.get("supports_vocabulary", kind == "zero_shot")
        ),
        crop_profile=_crop_profile(name, kind, raw_crop_profile),
        input_preprocessing=preprocessing,
        expected_chip_size_m=(
            float(contract["expected_chip_size_m"])
            if contract.get("expected_chip_size_m") is not None
            else None
        ),
        configurable_parameters=parameters,
        defaults=defaults,
        summary=str(contract.get("summary") or config.get("description") or ""),
        adapter=str(manifest["adapter"]),
        provenance=manifest["provenance"],
        download={
            **manifest["download"], "model_name": manifest["model_name"],
            "revision": manifest["model_revision"],
            "filename": manifest["weights_file"],
        },
        resources=manifest["resources"],
    )
    if (
        definition.expected_chip_size_m is not None
        and definition.expected_chip_size_m <= 0
    ):
        raise ValueError(f"Model {name} expected chip size must be positive")
    _validate_input_parameters(definition, definition.defaults)
    return definition


def validate_model_record(name: str, config: Mapping[str, Any]) -> None:
    """Validate a proposed registry entry before making it visible to discovery."""
    manifest = _model_manifest(name, config)
    if manifest["type"] not in {"detector", "segmenter", "concept_segmenter"}:
        raise ValueError(f"Model {name} has invalid catalog type")
    if not isinstance(manifest["label"], str) or not manifest["label"].strip():
        raise ValueError(f"Model {name} needs a non-empty label")
    if manifest["type"] == "detector" and manifest["status"] == "ready":
        _model_definition(name, config, manifest)


def list_model_definitions() -> tuple[ModelDefinition, ...]:
    """Return every registered project detector in stable display order."""
    return tuple(
        model_definition(item["name"])
        for item in list_model_manifests()
        if item["type"] == "detector" and item["status"] == "ready"
    )


def project_model_names() -> frozenset[str]:
    """Return model names accepted by project and web run configuration."""
    return frozenset(item.name for item in list_model_definitions())


def normalize_crop_profiles(
    pipeline: Mapping[str, Any],
    model_names: tuple[str, ...] | list[str],
) -> dict[str, dict[str, object]]:
    """Resolve model-owned crop defaults plus sparse project overrides."""
    raw_profiles = pipeline.get("crop_profiles", {})
    if not isinstance(raw_profiles, Mapping):
        raise ValueError("pipeline.crop_profiles must be a mapping")
    unsupported = sorted(set(raw_profiles) - project_model_names())
    if unsupported:
        raise ValueError(f"Unsupported crop profiles: {', '.join(unsupported)}")
    profiles: dict[str, dict[str, object]] = {}
    for model_name in dict.fromkeys(model_names):
        definition = model_definition(model_name)
        raw_override = raw_profiles.get(model_name, {})
        if not isinstance(raw_override, Mapping):
            raise ValueError(f"Crop profile for {model_name} must be a mapping")
        unknown = sorted(
            set(raw_override).difference(definition.crop_profile)
        )
        if unknown:
            raise ValueError(
                f"Unsupported crop settings for {model_name}: {', '.join(unknown)}"
            )
        profiles[model_name] = _crop_profile(
            model_name,
            definition.kind,
            {**definition.crop_profile, **dict(raw_override)},
        )
    return profiles


def _label_list(
    value: object, *, name: str, allow_empty: bool = False,
) -> list[str]:
    if not isinstance(value, list) or (not value and not allow_empty):
        raise ValueError(f"{name} must contain at least one label")
    if any(not isinstance(item, str) for item in value):
        raise ValueError(f"{name} must contain strings")
    labels = [item.strip() for item in value]
    if any(not item for item in labels):
        raise ValueError(f"{name} must contain non-empty strings")
    return list(dict.fromkeys(labels))


def normalize_vocabulary(pipeline: Mapping[str, Any]) -> dict[str, list[str]]:
    """Return the project-wide zero-shot vocabulary with legacy fallbacks."""
    raw = pipeline.get("vocabulary")
    if not isinstance(raw, Mapping):
        validation = pipeline.get("proposal_validation", {})
        validation = dict(validation) if isinstance(validation, Mapping) else {}
        raw = {
            "positive_labels": validation.get(
                "positive_labels", list(DEFAULT_POSITIVE_LABELS)
            ),
            "negative_labels": validation.get(
                "negative_labels", list(DEFAULT_NEGATIVE_LABELS)
            ),
        }
    positive = _label_list(
        raw.get("positive_labels"),
        name="Vocabulary positive_labels",
        allow_empty=True,
    )
    negative = _label_list(
        raw.get("negative_labels"),
        name="Vocabulary negative_labels",
        allow_empty=True,
    )
    if set(positive).intersection(negative):
        raise ValueError("Vocabulary labels cannot be both positive and negative")
    return {"positive_labels": positive, "negative_labels": negative}


def _parameter_value(
    model_name: str,
    parameter_name: str,
    value: object,
    schema: Mapping[str, object],
) -> object:
    parameter_type = schema["type"]
    try:
        if parameter_type == "boolean":
            if not isinstance(value, bool):
                raise TypeError
            normalized: object = value
        elif parameter_type == "integer":
            if isinstance(value, bool):
                raise TypeError
            normalized = int(value)
            if float(value) != normalized:
                raise TypeError
        else:
            if isinstance(value, bool):
                raise TypeError
            normalized = float(value)
    except (TypeError, ValueError) as error:
        raise ValueError(
            f"Model {model_name} parameter {parameter_name} must be {parameter_type}"
        ) from error
    if parameter_type != "boolean":
        numeric = float(normalized)
        if not math.isfinite(numeric):
            raise ValueError(
                f"Model {model_name} parameter {parameter_name} must be finite"
            )
        if schema.get("minimum") is not None and numeric < float(schema["minimum"]):
            raise ValueError(
                f"Model {model_name} parameter {parameter_name} is below its minimum"
            )
        if schema.get("maximum") is not None and numeric > float(schema["maximum"]):
            raise ValueError(
                f"Model {model_name} parameter {parameter_name} exceeds its maximum"
            )
    return normalized


def normalize_model_settings(
    pipeline: Mapping[str, Any],
) -> dict[str, dict[str, Any]]:
    """Validate sparse project overrides for registered detector models."""
    raw_settings = pipeline.get("model_settings", {})
    if not isinstance(raw_settings, Mapping):
        raise ValueError("pipeline.model_settings must be a mapping")
    unsupported = sorted(set(raw_settings) - project_model_names())
    if unsupported:
        raise ValueError(f"Unsupported model settings: {', '.join(unsupported)}")
    normalized: dict[str, dict[str, Any]] = {}
    for model_name, raw_value in raw_settings.items():
        if not isinstance(raw_value, Mapping):
            raise ValueError(f"Model settings for {model_name} must be a mapping")
        definition = model_definition(str(model_name))
        raw_model = dict(raw_value)
        unknown = sorted(
            set(raw_model) - set(definition.configurable_parameters) - {"vocabulary"}
        )
        if unknown:
            raise ValueError(
                f"Unsupported settings for {model_name}: {', '.join(unknown)}"
            )
        model_settings: dict[str, Any] = {}
        for parameter_name, schema in definition.configurable_parameters.items():
            if parameter_name in raw_model:
                model_settings[parameter_name] = _parameter_value(
                    str(model_name),
                    parameter_name,
                    raw_model[parameter_name],
                    schema,
                )
        if "vocabulary" in raw_model:
            if not definition.supports_vocabulary:
                raise ValueError(f"Model {model_name} does not support vocabulary")
            raw_vocabulary = raw_model["vocabulary"]
            if not isinstance(raw_vocabulary, Mapping):
                raise ValueError(f"Model {model_name} vocabulary must be a mapping")
            vocabulary: dict[str, list[str]] = {}
            for key in ("positive_labels", "negative_labels"):
                if key in raw_vocabulary:
                    vocabulary[key] = _label_list(
                        raw_vocabulary[key],
                        name=f"Model {model_name} vocabulary {key}",
                        allow_empty=key == "negative_labels",
                    )
            model_settings["vocabulary"] = vocabulary
        _validate_input_parameters(
            definition,
            {
                **definition.defaults,
                **{
                    key: value
                    for key, value in model_settings.items()
                    if key != "vocabulary"
                },
            },
        )
        normalized[str(model_name)] = model_settings
    return normalized


def effective_model_settings(
    pipeline: Mapping[str, Any],
    model_name: str,
) -> dict[str, Any]:
    """Resolve module defaults, project parameters, and inherited vocabulary."""
    definition = model_definition(model_name)
    stored = normalize_model_settings(pipeline).get(model_name, {})
    parameters = {
        **definition.defaults,
        **{key: value for key, value in stored.items() if key != "vocabulary"},
    }
    _validate_input_parameters(definition, parameters)
    result: dict[str, Any] = {"parameters": parameters}
    if definition.supports_vocabulary:
        global_vocabulary = normalize_vocabulary(pipeline)
        override = stored.get("vocabulary", {})
        vocabulary = {
            key: list(override.get(key, global_vocabulary[key]))
            for key in ("positive_labels", "negative_labels")
        }
        if set(vocabulary["positive_labels"]).intersection(
            vocabulary["negative_labels"]
        ):
            raise ValueError(
                f"Model {model_name} vocabulary labels cannot overlap"
            )
        result["vocabulary"] = vocabulary
        result["vocabulary_source"] = "model" if override else "project"
    return result


def normalize_model_roles(pipeline: Mapping[str, Any]) -> dict[str, list[str]]:
    """Return explicit proposal, validator, and evidence assignments."""
    raw_roles = pipeline.get("model_roles", {})
    configured = dict(raw_roles) if isinstance(raw_roles, Mapping) else {}
    models = [str(value) for value in pipeline.get("models", [])]
    validation = pipeline.get("proposal_validation", {})
    validation = dict(validation) if isinstance(validation, Mapping) else {}

    proposal = configured.get("proposal")
    if not isinstance(proposal, list):
        proposal_name = validation.get("proposal_model")
        proposal = [str(proposal_name)] if proposal_name else [
            name for name in models if "proposal" in model_definition(name).roles
        ]
    validator = configured.get("validator")
    if not isinstance(validator, list):
        validator_name = validation.get("model") if validation.get("enabled") else None
        validator = [str(validator_name)] if validator_name else []
    evidence = configured.get("evidence")
    if not isinstance(evidence, list):
        proposal_set = set(proposal)
        evidence = [name for name in models if name not in proposal_set]

    normalized = {
        "proposal": list(dict.fromkeys(str(value) for value in proposal)),
        "validator": list(dict.fromkeys(str(value) for value in validator)),
        "evidence": list(dict.fromkeys(str(value) for value in evidence)),
    }
    for role, names in normalized.items():
        for name in names:
            if role not in model_definition(name).roles:
                raise ValueError(f"Model {name} does not support the {role} role")
    if len(normalized["validator"]) > 1:
        raise ValueError("Only one automatic validator is currently supported")
    return normalized
