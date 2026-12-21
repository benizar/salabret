"""Read-only descriptors for projects, plans and available models."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping
from salabret_pipeline.shared_imagery import imagery_identity
from salabret_pipeline.model_catalog import (
    effective_model_settings,
    list_model_definitions,
    normalize_crop_profiles,
    normalize_model_roles,
    normalize_model_settings,
    normalize_vocabulary,
)
from salabret_pipeline.project import ProjectContext, list_projects, run_operators

from ..project_preferences import project_roster
from .results import has_saved_results


def project_descriptor(context: ProjectContext) -> dict[str, Any]:
    """Return safe project metadata and configured execution defaults."""
    pipeline = context.pipeline_config
    imagery = pipeline.get("imagery", {})
    selected_source = next(
        (
            source
            for source in imagery.get("sources", [])
            if source.get("name") == imagery.get("source")
        ),
        {},
    )
    model_roles = normalize_model_roles(pipeline)
    vocabulary = normalize_vocabulary(pipeline)
    model_settings = normalize_model_settings(pipeline)
    proposal_validation = pipeline.get("proposal_validation", {})
    parcels = pipeline.get("parcels", {})
    spatial_context = pipeline.get("spatial_context", {})
    spatial_source = (
        spatial_context.get("source", {})
        if isinstance(spatial_context, Mapping)
        else {}
    )
    if isinstance(spatial_context, Mapping) and spatial_context.get("enabled"):
        context_source_type = (
            spatial_source.get("type", "local")
            if isinstance(spatial_source, Mapping)
            else "local"
        )
    elif isinstance(parcels, Mapping) and parcels.get("enabled"):
        if parcels.get("path") and parcels.get("layer"):
            context_source_type = "extent_local"
        elif parcels.get("service_url") and parcels.get("type_name"):
            context_source_type = "extent_wfs"
        else:
            context_source_type = "disabled"
    else:
        context_source_type = "disabled"
    run = context.config.get("run", {})
    if not isinstance(run, Mapping):
        raise ValueError("Project run configuration must be a mapping")
    canonical_run = {
        **{
            str(key): value
            for key, value in run.items()
            if key not in {"operator", "operators", "overwrite"}
        },
        "operators": list(run_operators(run)),
    }
    try:
        team = project_roster(context)
    except (OSError, ValueError):
        team = context.config["project"].get("team", [])
    return {
        "slug": context.project_slug,
        "calada_id": context.layout.calada_id,
        "calada_name": context.config.get('calada', {}).get('name', 'Eixida inicial'),
        "data_only": context.data_only,
        "raster_retention": context.config.get('raster_retention','crops'),
        "imagery_fixed": imagery_identity(context) is not None,
        "name": context.config["project"].get("name"),
        "team": team,
        "description": context.config["project"].get("description"),
        "source": pipeline.get("source", {}),
        "input_metadata": pipeline.get('input_metadata', {}),
        "imagery": {
            "provider": imagery.get("provider"),
            "product": imagery.get("product"),
            "year": imagery.get("year"),
            "source": imagery.get("source"),
            "source_type": selected_source.get("type"),
            "crs": imagery.get("crs"),
            "resolution_m": imagery.get("resolution_m"),
            "context_size_m": imagery.get("context_size_m"),
            "minimum_coverage": imagery.get("minimum_coverage"),
            "attribution": imagery.get("attribution"),
            "license": imagery.get("license"),
            "service_url": selected_source.get("service_url"),
            "layer": selected_source.get("layer"),
            "version": selected_source.get("version"),
            "folders": selected_source.get("folders", []),
            "area_sources": selected_source.get('area_sources', []),
        },
        "parcels": parcels,
        "buildings": pipeline.get("buildings", {}),
        "spatial_context": spatial_context,
        "context_source_type": context_source_type,
        "context_limits": pipeline.get("context_limits", {}),
        "crop_profiles": normalize_crop_profiles(
            pipeline, list(dict.fromkeys([*pipeline.get('models', []), *pipeline.get('crop_profiles', {})]))
        ),
        "models": pipeline.get("models", []),
        "model_roles": model_roles,
        "vocabulary": vocabulary,
        "model_settings": model_settings,
        "effective_model_settings": {
            definition.name: effective_model_settings(pipeline, definition.name)
            for definition in list_model_definitions()
        },
        "proposal_validation": dict(proposal_validation)
        if isinstance(proposal_validation, Mapping)
        else {},
        "automatic_review": bool(
            pipeline.get("proposal_validation", {}).get("enabled", False)
        ),
        "selection": context.config.get("selection", {}),
        "run": canonical_run,
        "configuration_sha256": context.config_sha256,
        "has_results": has_saved_results(context),
    }


def model_catalog_descriptors() -> list[dict[str, object]]:
    """Return proposal and consensus capabilities exposed by the workbench."""
    validation_only = {
        "clear_proposal_score",
        "validator_score_threshold",
        "minimum_positive_score",
        "minimum_positive_negative_ratio",
    }
    descriptors: list[dict[str, object]] = []
    for definition in list_model_definitions():
        descriptor = definition.as_dict()
        descriptor["roles"] = [
            role for role in definition.roles if role != "validator"
        ]
        descriptor["configurable_parameters"] = {
            key: value
            for key, value in definition.configurable_parameters.items()
            if key not in validation_only
        }
        descriptor["defaults"] = {
            key: value
            for key, value in definition.defaults.items()
            if key not in validation_only
        }
        descriptors.append(descriptor)
    return descriptors


def list_project_descriptors(projects_root: Path) -> list[dict[str, Any]]:
    """List valid projects while omitting invalid directories."""
    descriptors = []
    for slug in list_projects(projects_root):
        try:
            descriptors.append(
                project_descriptor(
                    ProjectContext.load(slug, projects_root=projects_root)
                )
            )
        except (OSError, ValueError):
            continue
    return descriptors
