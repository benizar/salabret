"""Validate a plan against real sources, model capabilities and its output workspace."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping
import fiona
from salabret_pipeline.imagery.catalog import RasterCatalog
from salabret_pipeline.imagery.dependencies import raster_dependencies
from salabret_pipeline.shared_imagery import verify_plan_imagery
from ..device import cuda_available
from salabret_pipeline.model_catalog import (
    effective_model_settings,
    model_definition,
    normalize_crop_profiles,
    normalize_model_roles,
    normalize_model_settings,
    normalize_vocabulary,
    project_model_names,
)
from salabret_pipeline.prep.seeds import load_seed_candidates, select_seeds
from salabret_pipeline.input_receipts import check_vectors
from salabret_pipeline.project import ProjectContext, RunSpec
from salabret_pipeline.filters import format_attribute_filter

from .estimates import _execution_estimate, _positive_number
from .model_inputs import _model_input_metadata
from .results import project_execution


def preflight_project(context: ProjectContext, spec: RunSpec,
                      allowed_input_roots: tuple[Path, ...] | None = None) -> dict[str, Any]:
    """Check inputs and effective run settings without starting remote work."""
    checks: list[dict[str, str]] = []
    pipeline = context.pipeline_config
    source = pipeline["source"]
    diagnostics: dict[str, Any] = {}
    try:
        check_vectors(context, allowed_input_roots)
        source_path = context.resolve_input_path(source["path"])
        candidates = load_seed_candidates(
            source_path,
            str(source["layer"]),
            source_crs=str(source["crs"]),
            target_crs=str(pipeline["imagery"]["crs"]),
            stratify_by=spec.stratify_by,
            attribute_filters=dict(spec.source_filters),
            region=spec.region,
            diagnostics=diagnostics,
        )
        checks.append(
            {
                "name": "seed_layer",
                "status": "ok",
                "message": (
                    f"{source['layer']} · {len(candidates)} punts elegibles · "
                    f"{source['crs']}"
                ),
            }
        )
    except (OSError, ValueError, KeyError) as error:
        candidates = []
        checks.append(
            {"name": "seed_layer", "status": "error", "message": str(error)}
        )
    try:
        if not candidates:
            if spec.region and diagnostics:
                raise ValueError('La regió i els filtres del pla no contenen cap llavor vàlida.')
            raise ValueError(
                "La capa de punts no està disponible o no conté geometries vàlides"
            )
        selected = select_seeds(
            candidates,
            count=spec.count,
            source_fids=spec.source_fids,
            strategy=spec.selection_strategy,
            random_seed=spec.random_seed,
            stratify_by=spec.stratify_by,
        )
        if not selected:
            raise ValueError("La selecció no conté cap punt vàlid")
        strategy_labels = {
            "source_order": "ordre de la font",
            "maximin": "màxima separació",
            "random": "aleatòria reproduïble",
        }
        checks.append(
            {
                "name": "selection",
                "status": "ok",
                "message": (
                    f"{len(selected)} seleccionades · "
                    + (f"regió {spec.region.crs} · " if spec.region else "")
                    + (f"se n’han demanat {spec.count} · " if spec.count and spec.count > len(selected) else "")
                    + f"{strategy_labels[spec.selection_strategy]} · "
                    + (
                        f"repartides per {spec.stratify_by} · "
                        if spec.stratify_by
                        else ""
                    )
                    + (
                        ", ".join(
                            format_attribute_filter(name, value)
                            for name, value in spec.source_filters
                        )
                        if spec.source_filters
                        else "sense filtre d'atributs"
                    )
                ),
            }
        )
    except (OSError, ValueError, KeyError) as error:
        selected = []
        checks.append(
            {"name": "selection", "status": "error", "message": str(error)}
        )
    imagery = pipeline["imagery"]
    imagery_source = next(
        (
            value
            for value in imagery.get("sources", [])
            if value.get("name") == imagery.get("source")
        ),
        None,
    )
    if imagery_source is None:
        checks.append(
            {
                "name": "imagery",
                "status": "error",
                "message": "La font d'ortofoto seleccionada no està configurada",
            }
        )
    elif imagery_source.get("type") == "geotiff_collection":
        imagery_error = None
        try:
            verify_plan_imagery(context, allowed_input_roots)
            rasters = RasterCatalog.discover(
                context.resolve_input_path(value)
                for value in imagery_source.get("folders", [])
            )
            for raster in rasters:
                raster_dependencies(raster, allowed_roots=allowed_input_roots)
            raster_count = len(rasters)
        except (OSError, ValueError) as error:
            raster_count = 0
            imagery_error = str(error)
        checks.append(
            {
                "name": "imagery",
                "status": "ok" if raster_count else "error",
                "message": imagery_error or f"{raster_count} ràsters locals trobats",
            }
        )
    else:
        checks.append(
            {
                "name": "imagery",
                "status": "warning",
                "message": (
                    "Preflight fora de línia, sense consulta de xarxa: "
                    f"capa {imagery_source.get('layer', 'no configurada')} · "
                    f"{imagery.get('resolution_m', '?')} m/px · cobertura mínima "
                    f"{imagery.get('minimum_coverage', '?')} configurats. La "
                    "cobertura real es valida durant la preparació; qualsevol "
                    "error atura l'execució sense font alternativa."
                ),
            }
        )
    context_messages: list[str] = []
    context_errors: list[str] = []
    parcels = pipeline.get("parcels", {})
    if isinstance(parcels, Mapping) and parcels.get("enabled"):
        if _positive_number(parcels.get('query_buffer_m', 5)) is None:
            context_errors.append('El radi de consulta de parcel·les ha de ser positiu.')
        if parcels.get("service_url") and parcels.get("type_name"):
            context_messages.append(
                f"geometries WFS d’agrupació/extensió {parcels['type_name']}"
            )
        elif parcels.get("path") and parcels.get("layer"):
            try:
                parcel_path = context.resolve_input_path(parcels["path"])
                with fiona.open(
                    parcel_path,
                    layer=str(parcels["layer"]),
                ) as layer:
                    source_crs = layer.crs_wkt or layer.crs
                    if not source_crs:
                        raise ValueError(
                            f"La font parcel·lària local no té CRS: {parcel_path}"
                        )
                    geometry = str(layer.schema.get("geometry", ""))
                    geometry_type = geometry.removeprefix("3D ")
                    if geometry_type not in {"Polygon", "MultiPolygon"}:
                        raise ValueError(
                            "La capa parcel·lària local ha de tenir geometria "
                            f"poligonal, no {geometry or 'desconeguda'}"
                        )
                    crs_label = layer.crs.to_string()
                context_messages.append(
                    "geometries locals d’agrupació/extensió "
                    f"{parcels['layer']} · {geometry} · {crs_label}"
                )
            except (OSError, ValueError) as error:
                context_errors.append(str(error))
        else:
            context_errors.append(
                "falta la font o la capa d’agrupació/extensió"
            )
    buildings = pipeline.get("buildings", {})
    if isinstance(buildings, Mapping) and buildings.get("enabled"):
        if buildings.get("collection_url"):
            context_messages.append("API d'edificis candidats")
        else:
            context_errors.append("falta l'URL de la col·lecció d'edificis")
    spatial_context = pipeline.get("spatial_context", {})
    if isinstance(spatial_context, Mapping) and spatial_context.get("enabled"):
        source = spatial_context.get("source", {})
        if not isinstance(source, Mapping):
            context_errors.append("falta la font d'entorn")
        elif source.get("type") == "local":
            if source.get("path") and source.get("layer"):
                try:
                    context_path = context.resolve_input_path(source["path"])
                    with fiona.open(context_path, layer=str(source["layer"])) as layer:
                        geometry = layer.schema.get("geometry", "geometria")
                    context_messages.append(
                        f"{spatial_context.get('name', 'entorn')} local · "
                        f"{source['layer']} · {geometry}"
                    )
                except (OSError, ValueError) as error:
                    context_errors.append(str(error))
            else:
                context_errors.append("falta el fitxer o la capa d'entorn")
        elif source.get("type") == "wfs":
            if source.get("service_url") and source.get("layer"):
                context_messages.append(
                    f"{spatial_context.get('name', 'entorn')} WFS · {source['layer']}"
                )
            else:
                context_errors.append("falta l'URL WFS o la capa d'entorn")
        elif source.get("type") == "ogc_api_features":
            if source.get("service_url"):
                context_messages.append(
                    f"{spatial_context.get('name', 'entorn')} · OGC API Features"
                )
            else:
                context_errors.append("falta l'URL de la col·lecció d'entorn")
        else:
            context_errors.append("el tipus de font d'entorn no és vàlid")
    checks.append(
        {
            "name": "geometric_context",
            "status": "error" if context_errors else "ok",
            "message": "; ".join(context_errors or context_messages)
            or "només context fix al voltant del punt",
        }
    )
    model_inputs: list[dict[str, Any]] = []
    resolution = imagery.get("resolution_m")
    try:
        resolution_m = float(resolution)
        if resolution_m <= 0:
            raise ValueError("La resolució d'ortofoto no és vàlida")
        profiles = normalize_crop_profiles(pipeline, list(spec.model_names))
        model_inputs = _model_input_metadata(pipeline, list(spec.model_names))
        descriptions = []
        for model_name, profile in profiles.items():
            if profile["strategy"] == "regular_grid":
                descriptions.append(
                    f"{model_name}: {profile['size_m']:g} m, "
                    f"solapament {profile['overlap_m']:g} m"
                )
            else:
                descriptions.append(
                    f"{model_name}: propostes {profile['minimum_size_m']:g}-"
                    f"{profile['maximum_size_m']:g} m, marge "
                    f"{profile['padding_m']:g} m"
                )
        checks.append(
            {
                "name": "crops",
                "status": "ok",
                "message": "; ".join(descriptions) or "sense models seleccionats",
            }
        )
    except (KeyError, TypeError, ValueError) as error:
        checks.append({"name": "crops", "status": "error", "message": str(error)})
    unsupported_models = sorted(set(spec.model_names) - project_model_names())
    role_errors: list[str] = []
    configured_roles: dict[str, list[str]] = {
        "proposal": [],
        "validator": [],
        "evidence": [],
    }
    if not unsupported_models:
        try:
            configured_roles = normalize_model_roles(pipeline)
            missing_proposals = sorted(
                set(configured_roles["proposal"]).difference(spec.model_names)
            )
            if missing_proposals:
                role_errors.append(
                    "falten generadors de propostes: "
                    f"{', '.join(missing_proposals)}"
                )
            for model_name in spec.model_names:
                if (
                    model_name not in configured_roles["proposal"]
                    and "evidence" not in model_definition(model_name).roles
                ):
                    role_errors.append(
                        f"{model_name} no admet el rol d'evidència"
                    )
        except ValueError as error:
            role_errors.append(str(error))
    if unsupported_models:
        checks.append(
            {
                "name": "models",
                "status": "error",
                "message": (
                    f"Models no compatibles: {', '.join(unsupported_models)}"
                ),
            }
        )
    elif not spec.model_names or role_errors:
        checks.append(
            {
                "name": "models",
                "status": "error",
                "message": "; ".join(role_errors)
                if role_errors
                else "No hi ha models seleccionats",
            }
        )
    else:
        evidence_names = [
            name
            for name in spec.model_names
            if name not in configured_roles["proposal"]
        ]
        model_input_labels: list[str] = []
        for model_name in spec.model_names:
            definition = model_definition(model_name)
            preprocessing = definition.input_preprocessing
            try:
                parameters = effective_model_settings(pipeline, model_name)[
                    "parameters"
                ]
            except (TypeError, ValueError):
                model_input_labels.append(
                    f"{definition.label}: entrada no vàlida"
                )
                continue
            if preprocessing["mode"] == "fixed_square_resize":
                target = f"{preprocessing['size_px']} px"
            elif preprocessing["mode"] == "square_resize":
                target = f"{parameters[str(preprocessing['size_parameter'])]} px"
            else:
                shortest = parameters[str(preprocessing["shortest_edge_parameter"])]
                longest = parameters[str(preprocessing["longest_edge_parameter"])]
                target = f"costat curt {shortest} px, màxim {longest} px"
            model_input_labels.append(
                f"{definition.label} → {target}"
            )
        checks.append(
            {
                "name": "models",
                "status": "ok",
                "message": (
                    f"proposta: {', '.join(configured_roles['proposal'])} · "
                    f"evidència: {', '.join(evidence_names) or 'cap'} · "
                    f"entrada: {'; '.join(model_input_labels)}"
                ),
            }
        )
    vocabulary_errors: list[str] = []
    zero_shot_models = [
        name
        for name in dict.fromkeys(spec.model_names)
        if not unsupported_models and model_definition(name).supports_vocabulary
    ]
    try:
        vocabulary = normalize_vocabulary(pipeline)
        normalize_model_settings(pipeline)
        for model_name in zero_shot_models:
            effective_model_settings(pipeline, model_name)
        if zero_shot_models and not vocabulary["positive_labels"]:
            raise ValueError("Selected zero-shot models require positive vocabulary labels")
    except (OSError, TypeError, ValueError) as error:
        vocabulary = {"positive_labels": [], "negative_labels": []}
        vocabulary_errors.append(str(error))
    checks.append(
        {
            "name": "vocabulary",
            "status": "error" if vocabulary_errors else "ok",
            "message": "; ".join(vocabulary_errors)
            if vocabulary_errors
            else (
                f"{len(vocabulary['positive_labels'])} "
                f"senyal{'s' if len(vocabulary['positive_labels']) != 1 else ''} · "
                f"{len(vocabulary['negative_labels'])} "
                f"confusor{'s' if len(vocabulary['negative_labels']) != 1 else ''} · "
                f"{len(zero_shot_models)} "
                f"model{'s' if len(zero_shot_models) != 1 else ''} zero-shot"
            ),
        }
    )
    if spec.device == "cuda":
        has_cuda = cuda_available()
        checks.append(
            {
                "name": "device",
                "status": "ok" if has_cuda else "error",
                "message": (
                    "CUDA disponible" if has_cuda else "No s’ha pogut verificar CUDA" if has_cuda is None else "CUDA no disponible"
                ),
            }
        )
    else:
        checks.append(
            {"name": "device", "status": "ok", "message": spec.device}
        )
    execution = project_execution(context)
    execution_state = execution["state"] if execution is not None else None
    recoverable = execution_state in {"incomplete", "invalid"}
    if recoverable:
        output_status = "warning"
        output_message = (
            "Execució interrompuda o invàlida recuperable: en tornar a "
            "executar es netejaran només els resultats gestionats de dist; "
            "es conservaran les memòries cau de preparació i d'ortofoto."
        )
    elif execution is not None:
        output_status = "error"
        output_message = (
            "Ja hi ha un resultat immutable; crea una nova eixida a la campanya per "
            "executar una altra configuració"
        )
    else:
        output_status = "ok"
        output_message = "Directori de resultats disponible"
    checks.append(
        {
            "name": "output",
            "status": output_status,
            "message": output_message,
        }
    )
    return {
        "ready": not any(check["status"] == "error" for check in checks),
        "selected_seed_count": len(selected),
        "execution_estimate": _execution_estimate(
            context,
            pipeline,
            spec,
            len(selected),
        ),
        "model_inputs": model_inputs,
        "checks": checks,
    }
