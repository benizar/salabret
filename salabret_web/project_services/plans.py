"""Map editable model, selection and execution controls into plan configuration."""

from __future__ import annotations

from typing import Any, Mapping
from salabret_pipeline.model_catalog import (
    model_definition,
    normalize_model_settings,
    normalize_vocabulary,
    project_model_names,
)
from salabret_pipeline.region import SelectionRegion
from salabret_pipeline.project import normalize_operators, run_operators
from salabret_pipeline.filters import normalize_attribute_filters

from .fields import _integer, _lines, _text
from .sources import _configure_inputs


def _configure_models(config: dict[str, Any], payload: Mapping[str, Any]) -> None:
    raw_proposal_models = payload.get("proposal_models")
    if raw_proposal_models is None:
        proposal_model = _text(payload, "proposal_model", required=False)
        proposal_models = [proposal_model] if proposal_model else [
            str(name) for name in payload.get("models", [])
            if "proposal" in model_definition(str(name)).roles
        ]
    elif isinstance(raw_proposal_models, list):
        proposal_models = list(
            dict.fromkeys(
                str(value).strip()
                for value in raw_proposal_models
                if str(value).strip()
            )
        )
    else:
        raise ValueError("proposal_models must be a list")
    if not proposal_models:
        raise ValueError("At least one proposal model is required")
    for proposal_model in proposal_models:
        if "proposal" not in model_definition(proposal_model).roles:
            raise ValueError(f"Model {proposal_model} cannot generate proposals")
    raw_models = payload.get("models", proposal_models)
    if not isinstance(raw_models, list):
        raise ValueError("models must be a list")
    models = [str(value).strip() for value in raw_models if str(value).strip()]
    unsupported = sorted(set(models) - project_model_names())
    if unsupported:
        raise ValueError(f"Unsupported project models: {', '.join(unsupported)}")
    proposal_set = set(proposal_models)
    evidence_models = [name for name in models if name not in proposal_set]
    for model_name in evidence_models:
        if "evidence" not in model_definition(model_name).roles:
            raise ValueError(f"Model {model_name} cannot be used as evidence")
    config["pipeline"]["models"] = [*proposal_models, *evidence_models]
    current_vocabulary = config["pipeline"].get("vocabulary", {})
    positive_labels = list(current_vocabulary.get("positive_labels", []))
    negative_labels = list(current_vocabulary.get("negative_labels", []))
    raw_vocabulary = payload.get("vocabulary")
    if isinstance(raw_vocabulary, Mapping):
        vocabulary = {
            "positive_labels": _lines(
                raw_vocabulary,
                "positive_labels",
                positive_labels,
            ),
            "negative_labels": _lines(
                raw_vocabulary,
                "negative_labels",
                negative_labels,
            ),
        }
    else:
        vocabulary = {
            "positive_labels": _lines(
                payload,
                "validator_positive_labels",
                positive_labels,
            ),
            "negative_labels": _lines(
                payload,
                "validator_negative_labels",
                negative_labels,
            ),
        }
    raw_settings = payload.get("model_settings", {})
    if not isinstance(raw_settings, Mapping):
        raise ValueError("model_settings must be an object")
    model_settings: dict[str, Any] = {}
    for model_name, raw_model_settings in raw_settings.items():
        if isinstance(raw_model_settings, Mapping):
            model_settings[str(model_name)] = {
                key: value
                for key, value in raw_model_settings.items()
                if key != "vocabulary"
            }
        else:
            model_settings[str(model_name)] = raw_model_settings
    config["pipeline"]["vocabulary"] = vocabulary
    config["pipeline"]["model_settings"] = model_settings
    config["pipeline"]["vocabulary"] = normalize_vocabulary(config["pipeline"])
    config["pipeline"]["model_settings"] = normalize_model_settings(
        config["pipeline"]
    )
    config["pipeline"]["proposal_validation"] = {"enabled": False}
    config["pipeline"]["agreement"].update(
        {
            "strategy": "proposal_support",
            "min_models": 2 if len(config["pipeline"]["models"]) > 1 else 1,
        }
    )
    config["pipeline"]["model_roles"] = {
        "proposal": proposal_models,
        "validator": [],
        "evidence": evidence_models,
    }


def _configure_selection(config: dict[str, Any], payload: Mapping[str, Any]) -> None:
    """Normalize the same sample selection for drafts and saved runs."""
    mode = _text(payload, "selection_mode", required=False) or "all"
    if mode not in {"all", "count", "fids"}:
        raise ValueError("selection_mode must be all, count, or fids")
    raw_fids = payload.get("source_fids", [])
    if isinstance(raw_fids, str):
        raw_fids = [value.strip() for value in raw_fids.split(",") if value.strip()]
    if not isinstance(raw_fids, list):
        raise ValueError("source_fids must be a list or comma-separated text")
    source_fids = [int(value) for value in raw_fids] if mode == "fids" else []
    if mode == 'fids' and not source_fids:
        raise ValueError('Indica almenys un FID per a la selecció explícita.')
    raw_filters = payload.get("source_filters", {})
    if not isinstance(raw_filters, Mapping):
        raise ValueError("source_filters must be an object")
    count = (
        _integer(payload, "count", minimum=1)
        if mode == "count"
        else None
    )
    strategy = _text(payload, "selection_strategy", required=False) or "source_order"
    if strategy not in {"source_order", "maximin", "random"}:
        raise ValueError(f"Unsupported selection strategy: {strategy}")
    stratify_by = _text(payload, "stratify_by", required=False) or None
    if stratify_by is not None and (mode != "count" or strategy != "random"):
        raise ValueError(
            "Stratified selection requires a finite count and random strategy"
        )
    # Older editors don't send region. Clearing a saved restriction is explicit.
    region = SelectionRegion.from_config(payload.get('region', config.get('selection', {}).get('region')))
    config["selection"] = {
        **({'region': region.as_dict()} if region else {}),
        "count": count,
        "strategy": strategy,
        "stratify_by": stratify_by,
        "random_seed": _integer(payload, "random_seed")
        if payload.get("random_seed") not in (None, "")
        else 0,
        "source_fids": source_fids,
        "filters": normalize_attribute_filters(raw_filters),
    }


def _configure_execution(config: dict[str, Any], payload: Mapping[str, Any]) -> None:
    raw_operators = payload.get("operators")
    if raw_operators is None and "operators" not in payload:
        # Older clients may still edit CLI launch defaults. A team edit must
        # neither replace them nor turn them into project membership.
        raw_operators = run_operators(payload if 'operator' in payload else config.get('run', {}))
    if not isinstance(raw_operators, (list, tuple)):
        raise ValueError("Project field 'operators' must be a list")
    operators = normalize_operators(raw_operators)
    config["run"] = {
        "device": _text(payload, "device", required=False) or "auto",
        "operators": list(operators),
        "prepare_only": bool(payload.get("prepare_only", False)),
        "visual_limit": _integer(payload, "visual_limit", minimum=0)
        if payload.get("visual_limit") not in (None, "")
        else 50,
    }


def _apply_project_fields(config: dict[str, Any], payload: Mapping[str, Any]) -> None:
    if 'raster_retention' in payload:
        config['raster_retention'] = payload['raster_retention']
    config['project']['name'] = _text(payload, 'name')
    config['project']['description'] = _text(payload, 'description', required=False)
    if 'team' in payload:
        if not isinstance(payload['team'], list):
            raise ValueError('L’equip del projecte ha de ser una llista de noms.')
        config['project']['team'] = list(normalize_operators(payload['team']))
    _configure_inputs(config, payload)
    if 'input_metadata' in payload:
        raw = payload['input_metadata']
        if not isinstance(raw, Mapping):
            raise ValueError('Les metadades de les entrades han de ser un objecte.')
        fields = {'manifest','product','id','provider','kind','year','layer','feature_count','radiometric_transform',
                  'attribution','license','assembled_at','municipality','province_codes','seed_source','imagery','parcels',
                  'bands','width','height','dependencies','geometry','crs',
                  'file_bytes','payload_bytes','assets','manifest_bytes','source_file_bytes'}
        pipeline_meta = {role: {k: v for k, v in meta.items() if k in fields and isinstance(v, (str, int))}
                         for role, meta in raw.items() if role in {'seed_sources','imagery_sources','context_sources'}
                         and isinstance(meta, Mapping)}
        config['pipeline']['input_metadata'] = pipeline_meta


def _apply_project_payload(config: dict[str, Any], payload: Mapping[str, Any]) -> None:
    _apply_project_fields(config, payload)
    _configure_models(config, payload)
    _configure_selection(config, payload)
    _configure_execution(config, payload)
