"""Comparable-run duration estimates and remote request pacing."""

from __future__ import annotations

import math
from pathlib import Path
from statistics import median
from typing import Any, Mapping
import yaml
from salabret_pipeline.project import ProjectContext, RunSpec

from .results import _manifest_mapping


def _positive_number(value: object) -> float | None:
    """Return one finite positive number without accepting booleans."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) and number > 0 else None


def _positive_integer(value: object) -> int | None:
    """Return one positive integer without coercing malformed manifest data."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        return None
    return value


def _comparable_run_rates(
    projects_root: Path,
    *,
    model_names: tuple[str, ...],
    device: str,
    prepare_only: bool,
    project_config_sha256: str,
) -> list[float]:
    """Read rates from comparable project runs and exact-config calibrations."""
    try:
        project_dirs = sorted(projects_root.iterdir(), key=lambda path: path.name)
    except OSError:
        return []
    requested_models = frozenset(model_names)
    rates: list[float] = []
    for project_dir in project_dirs:
        if project_dir.is_symlink() or not project_dir.is_dir():
            continue
        config_path = project_dir / "project.yaml"
        if config_path.is_symlink() or not config_path.is_file():
            continue
        manifest_paths = [project_dir / "dist" / "run.yaml"]
        test_root = project_dir / "sandbox" / "tests"
        if test_root.is_dir() and not test_root.is_symlink():
            try:
                test_dirs = sorted(test_root.iterdir(), key=lambda path: path.name)
            except OSError:
                test_dirs = []
            manifest_paths.extend(
                test_dir / "run.yaml"
                for test_dir in test_dirs
                if test_dir.is_dir() and not test_dir.is_symlink()
            )
        for manifest_path in manifest_paths:
            if (
                manifest_path.parent.is_symlink()
                or manifest_path.is_symlink()
                or not manifest_path.is_file()
            ):
                continue
            try:
                with manifest_path.open(encoding="utf-8") as stream:
                    loaded = yaml.safe_load(stream)
            except (OSError, UnicodeError, RecursionError, yaml.YAMLError):
                continue
            if not isinstance(loaded, Mapping):
                continue
            run = _manifest_mapping(loaded.get("run"))
            source = _manifest_mapping(loaded.get("source"))
            completed_at = run.get("completed_at")
            models = run.get("models_requested")
            manifest_prepare_only = run.get("prepare_only", False)
            run_kind = run.get("run_kind", "project")
            if (
                not isinstance(completed_at, str)
                or not completed_at.strip()
                or not isinstance(models, list)
                or any(not isinstance(name, str) for name in models)
                or frozenset(models) != requested_models
                or run.get("device_requested") != device
                or not isinstance(manifest_prepare_only, bool)
                or manifest_prepare_only != prepare_only
                or run_kind not in {"project", "project_test"}
                or (
                    run_kind == "project_test"
                    and run.get("project_config_sha256")
                    != project_config_sha256
                )
            ):
                continue
            duration_s = _positive_number(run.get("duration_s"))
            seed_count = _positive_integer(source.get("selected_seed_count"))
            if duration_s is None or seed_count is None:
                continue
            rates.append(duration_s / seed_count)
    return rates


def _remote_pacing_budget(
    pipeline: Mapping[str, Any],
    selected_seed_count: int,
) -> dict[str, Any]:
    """Describe worst-case base pacing before spatial WFS cache reuse."""
    services: list[dict[str, Any]] = []
    parcels = pipeline.get("parcels")
    if isinstance(parcels, Mapping):
        service_url = parcels.get("service_url")
        interval_s = _positive_number(parcels.get("request_interval_s"))
        is_remote_wfs = (
            parcels.get("enabled") is True
            and parcels.get("path") is None
            and isinstance(service_url, str)
            and bool(service_url.strip())
        )
        if is_remote_wfs and interval_s is not None and selected_seed_count > 0:
            services.append(
                {
                    "service": "parcel_wfs",
                    "request_count_ceiling": selected_seed_count,
                    "request_interval_s": interval_s,
                    "maximum_base_pacing_s": round(
                        selected_seed_count * interval_s,
                        2,
                    ),
                    "basis": "one_request_per_seed_without_spatial_reuse",
                }
            )
    maximum_base_pacing_s = round(
        sum(service["maximum_base_pacing_s"] for service in services),
        2,
    )
    return {
        "status": "available" if services else "not_applicable",
        "maximum_base_pacing_s": maximum_base_pacing_s,
        "pacing_ceiling_only": True,
        "cache_assumption": "cold",
        "spatial_reuse": True,
        "services": services,
        "excludes": [
            "network_transfer_and_server_response_time",
            "retries_and_backoff",
            "remote_requests_without_a_deterministic_preflight_count",
            "model_loading_and_inference_time",
            "local_processing_and_output_time",
        ],
    }


def _duration_ca(seconds: float) -> str:
    """Format a duration compactly for a Catalan explanatory message."""
    total_seconds = max(0, round(seconds))
    hours, remainder = divmod(total_seconds, 3600)
    minutes, remaining_seconds = divmod(remainder, 60)
    parts = []
    if hours:
        parts.append(f"{hours} h")
    if minutes:
        parts.append(f"{minutes} min")
    if remaining_seconds or not parts:
        parts.append(f"{remaining_seconds} s")
    return " ".join(parts)


def _execution_estimate(
    context: ProjectContext,
    pipeline: Mapping[str, Any],
    spec: RunSpec,
    selected_seed_count: int,
) -> dict[str, Any]:
    """Build an honest historical projection and remote pacing budget."""
    rates = _comparable_run_rates(
        context.layout.projects_root,
        model_names=spec.model_names,
        device=spec.device,
        prepare_only=spec.prepare_only,
        project_config_sha256=context.config_sha256,
    )
    remote_pacing = _remote_pacing_budget(pipeline, selected_seed_count)
    assumptions = [
        "Només es comparen execucions completades amb el mateix conjunt de "
        "models, dispositiu sol·licitat i mode de preparació; les calibracions "
        "de test exigeixen exactament la configuració actual.",
        "La projecció central usa la mediana dels segons per llavor; el rang usa "
        "les taxes mínima i màxima observades i no és un interval estadístic.",
        "Les diferències de maquinari, memòria cau, dades, xarxa i càrrega dels "
        "serveis entre execucions no estan controlades.",
        "El pressupost remot és el màxim de pauses base si cap parcel·la WFS es "
        "reutilitza; la cache espacial pot reduir-lo. Exclou transferència, "
        "resposta, reintents, models i processament local.",
    ]
    estimate: dict[str, Any] = {
        "method": "historical_per_seed",
        "status": "unavailable_no_comparable_runs",
        "selected_seed_count": selected_seed_count,
        "estimated_duration_s": None,
        "estimated_duration_range_s": None,
        "historical_projection_s": None,
        "historical_rate_s_per_seed": None,
        "comparable_run_count": len(rates),
        "remote_pacing": remote_pacing,
        "assumptions": assumptions,
        "message_ca": (
            "No hi ha execucions comparables; no es pot estimar honestament "
            "la durada total."
        ),
    }
    if selected_seed_count < 1:
        estimate["status"] = "unavailable_no_selected_seeds"
        estimate["message_ca"] = (
            "No hi ha llavors seleccionades; no es pot estimar la durada."
        )
        return estimate
    if not rates:
        if remote_pacing["status"] == "available":
            pacing_s = float(remote_pacing["maximum_base_pacing_s"])
            estimate["message_ca"] = (
                "No hi ha execucions comparables per estimar el total. Amb la "
                "memòria cau freda i sense cap reutilització espacial, les pauses "
                f"WFS sumarien com a màxim {_duration_ca(pacing_s)}; no és una "
                "estimació del temps total."
            )
        return estimate

    central_rate = median(rates)
    minimum_rate = min(rates)
    maximum_rate = max(rates)
    historical_central = central_rate * selected_seed_count
    historical_minimum = minimum_rate * selected_seed_count
    historical_maximum = maximum_rate * selected_seed_count
    estimated_duration = historical_central
    estimated_minimum = historical_minimum
    estimated_maximum = historical_maximum
    comparable_label = (
        "1 execució comparable"
        if len(rates) == 1
        else f"{len(rates)} execucions comparables"
    )
    estimate.update(
        {
            "status": "available",
            "estimated_duration_s": round(estimated_duration, 2),
            "estimated_duration_range_s": {
                "minimum": round(estimated_minimum, 2),
                "maximum": round(estimated_maximum, 2),
                "basis": "minimum_and_maximum_observed_per_seed_rates",
            },
            "historical_projection_s": {
                "central": round(historical_central, 2),
                "minimum": round(historical_minimum, 2),
                "maximum": round(historical_maximum, 2),
            },
            "historical_rate_s_per_seed": {
                "central": round(central_rate, 6),
                "minimum_observed": round(minimum_rate, 6),
                "maximum_observed": round(maximum_rate, 6),
                "central_method": "median",
            },
            "message_ca": (
                f"Estimació de {_duration_ca(estimated_duration)} basada en "
                f"{comparable_label}; rang observat de "
                f"{_duration_ca(estimated_minimum)} a "
                f"{_duration_ca(estimated_maximum)}."
            ),
        }
    )
    return estimate
