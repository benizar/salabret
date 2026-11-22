"""Canonical project execution and smoke-test orchestration."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone
import logging
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import time
from typing import Any

import yaml
from shapely.geometry import MultiPoint

from salabret_masks import (
    DeduplicatedMask,
    DuplicateConfig,
    InstallationCandidate,
    MaskRecord,
    deduplicate_masks,
    group_installations,
)

from .agreement import (
    cluster_proposals,
    rank_consensuses,
)
from .config import (
    validate_consolidation,
    validate_proposal_validation,
    validate_seed_priority,
    validate_segmentation,
)
from .imagery.wms import redact_url_mapping
from .models import run_detectors, validate_proposal_groups
from .model_catalog import (
    effective_model_settings,
    model_definition,
    model_manifest,
    normalize_crop_profiles,
    normalize_model_roles,
    normalize_model_settings,
    normalize_vocabulary,
)
from .outputs import write_project_outputs, write_run_metadata
from .preparation import prepare_samples
from .project import (
    DEFAULT_TEST_CONFIG_PATH,
    REPOSITORY_ROOT,
    ProjectContext,
    ProjectLayout,
    RunSpec,
    deep_merge,
)
from .segmentation import group_segmentations, run_sam2
from .types import Segmentation
from .visualize import DEFAULT_CHIP_GUIDE_WIDTH_RATIO, render_gallery


log = logging.getLogger(__name__)
DEFAULT_REPOSITORY_TEST_CONFIG_PATH = Path(
    "tests/repository/fifty-random/test.yaml"
)
MANAGED_RUN_OUTPUTS = (
    "origins.geojson",
    "parcels.geojson",
    "buildings.geojson",
    "context.geojson",
    "chips.geojson",
    "detections.geojson",
    "proposal_masks.geojson",
    "consensus.geojson",
    "masks.geojson",
    "sample_installations.geojson",
    "installations.geojson",
    "review.gpkg",
    "run.yaml",
    "qa",
    "raw_masks",
)


def _git_revision() -> str:
    try:
        return subprocess.run(
            ["git", "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
            timeout=5,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def _command_output(command: list[str]) -> str | None:
    try:
        return subprocess.run(
            command,
            check=True,
            capture_output=True,
            text=True,
            timeout=5,
        ).stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def _system_memory_bytes() -> int | None:
    if sys.platform.startswith("linux"):
        try:
            lines = Path("/proc/meminfo").read_text(encoding="utf-8").splitlines()
            for line in lines:
                if line.startswith("MemTotal:"):
                    return int(line.split()[1]) * 1024
        except (OSError, IndexError, ValueError):
            pass
    if sys.platform == "darwin":
        value = _command_output(["sysctl", "-n", "hw.memsize"])
        if value is not None:
            try:
                return int(value)
            except ValueError:
                pass
    if sys.platform == "win32":
        try:
            import ctypes

            class MemoryStatus(ctypes.Structure):
                _fields_ = [
                    ("length", ctypes.c_ulong),
                    ("memory_load", ctypes.c_ulong),
                    ("total_physical", ctypes.c_ulonglong),
                    ("available_physical", ctypes.c_ulonglong),
                    ("total_page_file", ctypes.c_ulonglong),
                    ("available_page_file", ctypes.c_ulonglong),
                    ("total_virtual", ctypes.c_ulonglong),
                    ("available_virtual", ctypes.c_ulonglong),
                    ("available_extended_virtual", ctypes.c_ulonglong),
                ]

            status = MemoryStatus()
            status.length = ctypes.sizeof(MemoryStatus)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return int(status.total_physical)
        except (AttributeError, OSError):
            pass
    try:
        return int(os.sysconf("SC_PAGE_SIZE")) * int(os.sysconf("SC_PHYS_PAGES"))
    except (AttributeError, KeyError, OSError, TypeError, ValueError):
        return None


def _cpu_metadata() -> dict[str, Any]:
    metadata: dict[str, Any] = {
        "cpu_model": platform.processor() or None,
        "physical_cpu_count": None,
        "physical_core_count": None,
    }
    if sys.platform.startswith("linux"):
        try:
            text = Path("/proc/cpuinfo").read_text(encoding="utf-8")
        except OSError:
            text = ""
        records = [
            dict(
                line.split(":", 1)
                for line in block.splitlines()
                if ":" in line
            )
            for block in text.split("\n\n")
            if block.strip()
        ]
        for record in records:
            normalized = {
                key.strip(): value.strip() for key, value in record.items()
            }
            model = (
                normalized.get("model name")
                or normalized.get("Processor")
                or normalized.get("Hardware")
            )
            if model:
                metadata["cpu_model"] = model
                break
        packages: set[str] = set()
        cores: set[tuple[str, str]] = set()
        for record in records:
            normalized = {
                key.strip(): value.strip() for key, value in record.items()
            }
            package = normalized.get("physical id")
            core = normalized.get("core id")
            if package is not None:
                packages.add(package)
            if package is not None and core is not None:
                cores.add((package, core))
        if packages:
            metadata["physical_cpu_count"] = len(packages)
        if cores:
            metadata["physical_core_count"] = len(cores)
    elif sys.platform == "darwin":
        values = {
            "cpu_model": _command_output(
                ["sysctl", "-n", "machdep.cpu.brand_string"]
            ),
            "physical_cpu_count": _command_output(["sysctl", "-n", "hw.packages"]),
            "physical_core_count": _command_output(["sysctl", "-n", "hw.physicalcpu"]),
        }
        for key, value in values.items():
            if value is None:
                continue
            try:
                metadata[key] = int(value) if key.endswith("_count") else value
            except ValueError:
                continue
    elif sys.platform == "win32":
        metadata["cpu_model"] = os.environ.get("PROCESSOR_IDENTIFIER") or metadata[
            "cpu_model"
        ]
    return metadata


def _nvidia_smi_gpus() -> list[dict[str, Any]]:
    output = _command_output(
        [
            "nvidia-smi",
            "--query-gpu=index,name,memory.total",
            "--format=csv,noheader,nounits",
        ]
    )
    if output is None:
        return []
    gpus: list[dict[str, Any]] = []
    for line in output.splitlines():
        fields = [value.strip() for value in line.split(",", 2)]
        if len(fields) != 3:
            continue
        try:
            gpus.append(
                {
                    "index": int(fields[0]),
                    "name": fields[1],
                    "total_vram_bytes": int(float(fields[2]) * 1024**2),
                }
            )
        except ValueError:
            continue
    return gpus


def _gpu_metadata() -> dict[str, Any]:
    metadata: dict[str, Any] = {}
    try:
        import torch
    except ImportError:
        torch = None
    gpus: list[dict[str, Any]] = []
    if torch is not None:
        metadata["torch_version"] = str(torch.__version__)
        try:
            metadata["cuda_available"] = bool(torch.cuda.is_available())
        except (AttributeError, OSError, RuntimeError):
            metadata["cuda_available"] = False
        if metadata["cuda_available"]:
            try:
                device_count = int(torch.cuda.device_count())
            except (AttributeError, OSError, RuntimeError, TypeError, ValueError):
                device_count = 0
            for index in range(device_count):
                try:
                    properties = torch.cuda.get_device_properties(index)
                    gpu = {
                        "index": index,
                        "name": str(properties.name),
                        "total_vram_bytes": int(properties.total_memory),
                    }
                    gpus.append(gpu)
                    torch.cuda.reset_peak_memory_stats(index)
                except (AttributeError, OSError, RuntimeError, TypeError, ValueError):
                    continue
    if not gpus:
        gpus = _nvidia_smi_gpus()
        metadata["cuda_available"] = bool(gpus)
    metadata["cuda_device_count"] = len(gpus)
    metadata["gpus"] = gpus
    if gpus:
        metadata["cuda_device"] = gpus[0]["name"]
    return metadata


def _peak_process_memory_bytes() -> int | None:
    try:
        import resource

        peak = int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    except (ImportError, OSError, ValueError):
        return None
    return peak if sys.platform == "darwin" else peak * 1024


def _gpu_peak_metadata() -> list[dict[str, int]]:
    try:
        import torch
    except ImportError:
        return []
    try:
        available = bool(torch.cuda.is_available())
    except (AttributeError, OSError, RuntimeError):
        return []
    if not available:
        return []
    peaks: list[dict[str, int]] = []
    try:
        device_count = int(torch.cuda.device_count())
    except (AttributeError, OSError, RuntimeError, TypeError, ValueError):
        return []
    for index in range(device_count):
        try:
            peaks.append(
                {
                    "index": index,
                    "peak_memory_allocated_bytes": int(
                        torch.cuda.max_memory_allocated(index)
                    ),
                    "peak_memory_reserved_bytes": int(
                        torch.cuda.max_memory_reserved(index)
                    ),
                }
            )
        except (AttributeError, OSError, RuntimeError, TypeError):
            continue
    return peaks


def _hardware_metadata(device_requested: str) -> dict[str, Any]:
    metadata: dict[str, Any] = {
        "platform": platform.platform(),
        "machine": platform.machine(),
        "processor": platform.processor() or None,
        "python_version": platform.python_version(),
        "system_ram_bytes": _system_memory_bytes(),
        "logical_cpu_count": os.cpu_count(),
        "device_requested": device_requested,
    }
    metadata.update(_cpu_metadata())
    metadata.update(_gpu_metadata())
    return metadata


def _refresh_peak_hardware_metadata(metadata: dict[str, Any]) -> None:
    """Add final process and per-device peak memory values in place."""
    metadata["peak_process_memory_bytes"] = _peak_process_memory_bytes()
    gpu_by_index = {
        int(gpu["index"]): gpu
        for gpu in metadata.get("gpus", [])
        if isinstance(gpu, dict) and isinstance(gpu.get("index"), int)
    }
    for peak in _gpu_peak_metadata():
        gpu_by_index.setdefault(peak["index"], {"index": peak["index"]}).update(peak)
    metadata["gpus"] = [gpu_by_index[index] for index in sorted(gpu_by_index)]


def is_completed_project_manifest(value: object) -> bool:
    """Return whether a project manifest records a valid completion timestamp."""
    if not isinstance(value, Mapping):
        return False
    run = value.get("run")
    if not isinstance(run, Mapping):
        return False
    completed_at = run.get("completed_at")
    if not isinstance(completed_at, str) or not completed_at.strip():
        return False
    try:
        datetime.fromisoformat(completed_at.strip().replace("Z", "+00:00"))
    except ValueError:
        return False
    return True


def completed_project_manifest(output_dir: Path) -> dict[str, Any] | None:
    """Load a completed project manifest, or return ``None`` when incomplete."""
    manifest_path = output_dir / "run.yaml"
    if not manifest_path.is_file():
        return None
    try:
        with manifest_path.open(encoding="utf-8") as stream:
            loaded = yaml.safe_load(stream)
    except (OSError, UnicodeError, RecursionError, yaml.YAMLError):
        return None
    if not is_completed_project_manifest(loaded):
        return None
    return dict(loaded)


def _prepare_run_output_dir(output_dir: Path, *, overwrite: bool) -> None:
    existing = [
        output_dir / name
        for name in MANAGED_RUN_OUTPUTS
        if (output_dir / name).exists()
    ]
    if existing and not overwrite:
        raise FileExistsError(
            f"Project output already exists: {output_dir}. "
            "Enable overwrite explicitly to replace it."
        )
    for path in existing:
        if path.is_dir():
            shutil.rmtree(path)
        else:
            path.unlink()


def load_project_test(
    context: ProjectContext,
    test_path: str | Path | None = None,
    **run_overrides: Any,
) -> tuple[ProjectContext, RunSpec]:
    """Load test overrides and selection into a normal project run spec."""
    resolved_path = context.resolve_path(test_path or DEFAULT_TEST_CONFIG_PATH)
    with resolved_path.open(encoding="utf-8") as stream:
        test_config = yaml.safe_load(stream) or {}
    if not isinstance(test_config, Mapping):
        raise ValueError(f"Expected a YAML mapping in {resolved_path}")
    if test_config.get("schema_version") != 1:
        raise ValueError("Unsupported or missing test schema_version")
    test_metadata = test_config.get("test")
    if not isinstance(test_metadata, Mapping):
        raise ValueError("test.yaml must contain a 'test' mapping")
    test_id = test_metadata.get("id")
    if not isinstance(test_id, str) or not test_id.strip():
        raise ValueError("test.id must be a non-empty string")
    overrides = test_config.get("overrides", {})
    if not isinstance(overrides, Mapping):
        raise ValueError("test.yaml overrides must be a mapping")
    test_context = context.with_overrides(overrides)

    spec_config = test_context.config
    for section in ("selection", "run"):
        values = test_config.get(section, {})
        if not isinstance(values, Mapping):
            raise ValueError(f"test.yaml {section} must be a mapping")
        spec_config = deep_merge(spec_config, {section: values})
    if "run_id" not in test_config.get("run", {}):
        spec_config = deep_merge(
            spec_config,
            {"run": {"run_id": test_id}},
        )
    supplied = {
        key: value
        for key, value in run_overrides.items()
        if value is not None
    }
    return test_context, RunSpec.from_config(
        spec_config,
        run_kind="project_test",
        **supplied,
    )


def run_project_test(
    context: ProjectContext,
    test_path: str | Path | None = None,
    **run_overrides: Any,
) -> dict[str, Any]:
    """Execute a configured smoke test through the full project engine."""
    test_context, spec = load_project_test(
        context,
        test_path,
        **run_overrides,
    )
    return run_project(test_context, spec)


def load_repository_test(
    test_path: str | Path = DEFAULT_REPOSITORY_TEST_CONFIG_PATH,
    **run_overrides: Any,
) -> tuple[ProjectContext, RunSpec]:
    """Load a self-contained test whose artifacts stay in repository sandbox."""
    path = Path(test_path)
    resolved_path = (
        path.resolve() if path.is_absolute() else (REPOSITORY_ROOT / path).resolve()
    )
    repository_tests = (REPOSITORY_ROOT / "tests" / "repository").resolve()
    try:
        resolved_path.relative_to(repository_tests)
    except ValueError as error:
        raise ValueError(
            "Repository test configuration must be under tests/repository"
        ) from error
    with resolved_path.open(encoding="utf-8") as stream:
        test_config = yaml.safe_load(stream) or {}
    if not isinstance(test_config, Mapping):
        raise ValueError(f"Expected a YAML mapping in {resolved_path}")
    test_metadata = test_config.get("test")
    if not isinstance(test_metadata, Mapping):
        raise ValueError("Repository test config must contain a 'test' mapping")
    test_id = test_metadata.get("id")
    if not isinstance(test_id, str) or not test_id.strip():
        raise ValueError("test.id must be a non-empty string")

    config = dict(test_config)
    if "run_id" not in config.get("run", {}):
        config = deep_merge(config, {"run": {"run_id": test_id}})
    layout = ProjectLayout(REPOSITORY_ROOT.parent, REPOSITORY_ROOT.name)
    context = ProjectContext(layout, config, enforce_directory_slug=False)
    sandbox = (REPOSITORY_ROOT / "sandbox").resolve()
    for name in (
        "cache_dir",
        "model_cache_dir",
        "output_dir",
        "test_output_dir",
    ):
        try:
            context.configured_path(name).relative_to(sandbox)
        except ValueError as error:
            raise ValueError(
                f"Repository test path {name} must stay under sandbox/"
            ) from error
    source_path = context.resolve_input_path(context.pipeline_config["source"]["path"])
    try:
        source_path.relative_to(REPOSITORY_ROOT.resolve())
    except ValueError as error:
        raise ValueError(
            "Repository tests cannot read inputs outside the repository"
        ) from error

    supplied = {
        key: value
        for key, value in run_overrides.items()
        if value is not None
    }
    return context, RunSpec.from_config(
        config,
        run_kind="repository_test",
        **supplied,
    )


def run_repository_test(
    test_path: str | Path = DEFAULT_REPOSITORY_TEST_CONFIG_PATH,
    **run_overrides: Any,
) -> dict[str, Any]:
    """Execute a repository test through the canonical project engine."""
    context, spec = load_repository_test(test_path, **run_overrides)
    return run_project(context, spec)


def consolidate_segmentations(
    segmentations: list[Segmentation],
    *,
    crs: str,
    config: Mapping[str, Any] | None = None,
    source_seed_ids_by_sample: Mapping[str, tuple[str, ...]] | None = None,
) -> list[InstallationCandidate]:
    """Deduplicate segmentation parts globally and group installations."""
    deduplicated = deduplicate_segmentations(
        segmentations,
        crs=crs,
        config=config,
        source_seed_ids_by_sample=source_seed_ids_by_sample,
    )
    return group_installations(
        deduplicated,
        max_gap=float((config or {}).get("installation_max_gap_m", 2.0)),
    )


def deduplicate_segmentations(
    segmentations: list[Segmentation],
    *,
    crs: str,
    config: Mapping[str, Any] | None = None,
    source_seed_ids_by_sample: Mapping[str, tuple[str, ...]] | None = None,
) -> list[DeduplicatedMask]:
    """Deduplicate segmentation masks globally while retaining full lineage."""
    values = validate_consolidation(config or {})
    duplicate_values = values.get("duplicates", {})
    duplicate_config = DuplicateConfig(
        iou_threshold=float(duplicate_values.get("iou_threshold", 0.50)),
        iom_threshold=float(duplicate_values.get("iom_threshold", 0.80)),
        max_area_ratio=float(duplicate_values.get("max_area_ratio", 4.0)),
        min_intersection_area=float(
            duplicate_values.get("min_intersection_area_m2", 0.0)
        ),
        min_mask_area=float(duplicate_values.get("min_mask_area_m2", 0.0)),
        max_mask_area=(
            float(duplicate_values["max_mask_area_m2"])
            if duplicate_values.get("max_mask_area_m2") is not None
            else None
        ),
    )
    records = [
        MaskRecord(
            record_id=item.mask_id,
            geometry=item.geometry,
            crs=crs,
            source="project-segmentation",
            source_feature_id=item.mask_id,
            seed_id=item.sample_id,
            properties={
                "consensus_id": item.consensus_id,
                "sample_id": item.sample_id,
                "chip_id": item.chip_id,
                "building_id": item.building_id,
                "area_m2": item.area_m2,
                "source_seed_ids": list(
                    (source_seed_ids_by_sample or {}).get(
                        item.sample_id,
                        (item.sample_id,),
                    )
                ),
                "rotated_rectangularity": item.rotated_rectangularity,
                "boundary_complexity": item.boundary_complexity,
                "segmenter": item.segmenter,
                "proposal_model": item.proposal_model,
            },
        )
        for item in segmentations
    ]
    if duplicate_values["scope"] == "global":
        return deduplicate_masks(records, config=duplicate_config)
    if len({item.record_id for item in records}) != len(records):
        raise ValueError("Mask record_id values must be unique")
    missing = [
        item.record_id
        for item in records
        if not item.properties["proposal_model"]
    ]
    if missing:
        raise ValueError(
            "Proposal-model duplicate scope requires proposal_model for every "
            f"segmentation: {', '.join(sorted(missing))}"
        )
    by_proposal_model: dict[str, list[MaskRecord]] = {}
    for record in records:
        proposal_model = str(record.properties["proposal_model"])
        by_proposal_model.setdefault(proposal_model, []).append(record)
    deduplicated = [
        item
        for proposal_model in sorted(by_proposal_model)
        for item in deduplicate_masks(
            by_proposal_model[proposal_model],
            config=duplicate_config,
        )
    ]
    return sorted(
        deduplicated,
        key=lambda item: (*item.geometry.bounds, item.mask_id),
    )


def run_project(context: ProjectContext, spec: RunSpec) -> dict[str, Any]:
    """Run preparation, detectors, consensus, segmentation, and QA outputs."""
    started_at = datetime.now(timezone.utc)
    started_monotonic = time.monotonic()
    config = context.pipeline_config
    seed_priority = validate_seed_priority(config.get("seed_priority", {}))
    segmentation_config = validate_segmentation(config.get("segmentation", {}))
    consolidation_config = validate_consolidation(
        config.get("consolidation", {})
    )
    installation_grouping = config.get("installation_grouping", {})
    installation_max_gap_m = float(
        installation_grouping.get("max_gap_m", 0.0)
    )
    if installation_max_gap_m < 0:
        raise ValueError("Installation grouping max_gap_m cannot be negative")

    if spec.run_kind == "project":
        output_dir = context.configured_path("output_dir")
    elif spec.run_kind == "project_test":
        output_dir = context.configured_path("test_output_dir") / spec.run_id
    else:
        output_dir = context.configured_path("output_dir") / spec.run_id
    if spec.run_kind == "project":
        if completed_project_manifest(output_dir) is not None:
            raise FileExistsError(
                f"Project output already exists: {output_dir}. "
                "Completed executions are immutable; duplicate the project instead."
            )
        _prepare_run_output_dir(output_dir, overwrite=True)
    else:
        _prepare_run_output_dir(output_dir, overwrite=spec.overwrite)
    hardware_metadata = _hardware_metadata(spec.device)
    if spec.run_kind == "project_test":
        config = deep_merge(
            config,
            {
                "paths": {
                    "cache_dir": context.relative_path(output_dir / "cache"),
                }
            },
        )
    selected_models = list(spec.model_names or config.get("models", []))
    specialized_models = [
        name
        for name in selected_models
        if model_definition(name).kind == "specialized"
    ]
    zero_shot_models = [
        name
        for name in selected_models
        if model_definition(name).kind == "zero_shot"
    ]
    if zero_shot_models and not specialized_models:
        raise ValueError("Zero-shot models require at least one specialized model")
    configured_model_roles = normalize_model_roles(config)
    if bool(config.get("proposal_validation", {}).get("enabled", False)):
        for model_name in configured_model_roles["validator"]:
            if model_name not in zero_shot_models:
                zero_shot_models.append(model_name)
            if model_name not in selected_models:
                selected_models.append(model_name)
    model_roles = {
        "proposal": specialized_models,
        "validator": [],
        "evidence": zero_shot_models,
    }
    run_crop_profiles = normalize_crop_profiles(config, selected_models)
    vocabulary = normalize_vocabulary(config)
    if zero_shot_models and not vocabulary["positive_labels"]:
        raise ValueError("Selected zero-shot models require positive vocabulary labels")
    model_settings = normalize_model_settings(config)
    proposal_validation_config = dict(config.get("proposal_validation", {}))
    explicit_validation_settings = set(proposal_validation_config)
    if proposal_validation_config.get("enabled"):
        validator_name = str(proposal_validation_config["model"])
        validator_settings = effective_model_settings(config, validator_name)
        proposal_settings = effective_model_settings(
            config,
            str(proposal_validation_config["proposal_model"]),
        )
        validator_parameters = validator_settings["parameters"]
        defaults = {
            "positive_labels": validator_settings["vocabulary"][
                "positive_labels"
            ],
            "negative_labels": validator_settings["vocabulary"][
                "negative_labels"
            ],
            "score_threshold": validator_parameters.get(
                "validator_score_threshold", 0.01
            ),
            "minimum_positive_score": validator_parameters.get(
                "minimum_positive_score", 0.02
            ),
            "minimum_positive_negative_ratio": validator_parameters.get(
                "minimum_positive_negative_ratio", 0.65
            ),
            "clear_proposal_score": proposal_settings["parameters"].get(
                "clear_proposal_score", 0.70
            ),
            "model_parameters": validator_parameters,
        }
        for key, value in defaults.items():
            proposal_validation_config.setdefault(key, value)
    proposal_validation = validate_proposal_validation(
        proposal_validation_config
    )
    agreement = dict(config.get("agreement", {}))
    if zero_shot_models:
        agreement["support_labels"] = list(
            dict.fromkeys(
                label
                for model_name in zero_shot_models
                for label in effective_model_settings(config, model_name)[
                    "vocabulary"
                ]["positive_labels"]
            )
        )
    else:
        agreement["support_labels"] = vocabulary["positive_labels"]
    config = deep_merge(
        config,
        {
            "proposal_validation": proposal_validation,
            "segmentation": segmentation_config,
            "model_roles": model_roles,
            "vocabulary": vocabulary,
            "model_settings": model_settings,
            "agreement": agreement,
        },
    )

    requested_fids = list(spec.source_fids)
    requested_filters = dict(spec.source_filters)
    samples, manifest = prepare_samples(
        config,
        count=spec.count,
        source_fids=requested_fids,
        source_filters=requested_filters,
        selection_strategy=spec.selection_strategy,
        random_seed=spec.random_seed,
        stratify_by=spec.stratify_by,
        model_names=specialized_models,
        overwrite=spec.overwrite if spec.run_kind != "project" else False,
        context=context,
    )
    selected_prompt_profile = spec.prompt_profile or config.get("prompt_profile")
    model_cache = context.configured_path("model_cache_dir")
    model_cache.mkdir(parents=True, exist_ok=True)

    detections = []
    analysis_detections = []
    model_metadata: dict[str, Any] = {}
    consensuses = []
    segmentations = []
    segmenter_metadata: dict[str, Any] = {
        "status": "skipped",
        "reason": "prepare-only run",
    }
    display_models = list(dict.fromkeys(selected_models))
    global_installations: list[InstallationCandidate] = []
    deduplicated_segmentations: list[DeduplicatedMask] = []
    if not spec.prepare_only:
        detections, model_metadata = run_detectors(
            samples,
            specialized_models,
            model_cache=model_cache,
            device=spec.device,
            prompt_profile=selected_prompt_profile,
            prompt_profiles=config.get("prompt_profiles", {}),
            pipeline_config=config,
            appearance_config=config.get("appearance_analysis", {}),
            chip_edge_margin_px=float(
                config["agreement"].get("chip_edge_margin_px", 2.0)
            ),
            crop_profiles=run_crop_profiles,
        )
        analysis_detections = [
            item
            for item in detections
            if bool(item.appearance.get("nms_kept", True))
        ]
        for validator_model in zero_shot_models:
            validator_settings = effective_model_settings(config, validator_model)
            validator_parameters = validator_settings["parameters"]
            validation_detections, validation_metadata = validate_proposal_groups(
                samples,
                analysis_detections,
                config={
                    **proposal_validation,
                    "proposal_models": specialized_models,
                    "model": validator_model,
                    "output_model": validator_model,
                    "positive_labels": validator_settings["vocabulary"][
                        "positive_labels"
                    ],
                    "negative_labels": validator_settings["vocabulary"][
                        "negative_labels"
                    ],
                    "score_threshold": (
                        proposal_validation["score_threshold"]
                        if validator_model
                        == proposal_validation.get("model")
                        and "score_threshold" in explicit_validation_settings
                        else validator_parameters.get(
                            "validator_score_threshold",
                            validator_parameters.get(
                                "score_threshold",
                                validator_parameters.get("box_threshold", 0.01),
                            ),
                        )
                    ),
                    "minimum_positive_score": (
                        proposal_validation["minimum_positive_score"]
                        if validator_model
                        == proposal_validation.get("model")
                        and "minimum_positive_score"
                        in explicit_validation_settings
                        else validator_parameters.get(
                            "minimum_positive_score", 0.02
                        )
                    ),
                    "minimum_positive_negative_ratio": (
                        proposal_validation["minimum_positive_negative_ratio"]
                        if validator_model
                        == proposal_validation.get("model")
                        and "minimum_positive_negative_ratio"
                        in explicit_validation_settings
                        else validator_parameters.get(
                            "minimum_positive_negative_ratio", 0.65
                        )
                    ),
                    "model_parameters": validator_parameters,
                    "crop_profile": run_crop_profiles[validator_model],
                    "chip_edge_margin_px": float(
                        config["agreement"].get("chip_edge_margin_px", 2.0)
                    ),
                },
                model_cache=model_cache,
                device=spec.device,
            )
            detections.extend(validation_detections)
            analysis_detections.extend(
                item
                for item in validation_detections
                if bool(item.appearance.get("nms_kept", True))
            )
            model_metadata[validator_model] = validation_metadata
        agreement = config["agreement"]
        agreement_kwargs = {
            "min_models": int(agreement["min_models"]),
            "iou_threshold": float(agreement["iou_threshold"]),
            "strong_iou_threshold": float(
                agreement.get("strong_iou_threshold", 0.45)
            ),
            "iom_threshold": float(agreement["iom_threshold"]),
            "max_centroid_distance_m": float(
                agreement["max_centroid_distance_m"]
            ),
            "padding_fraction": float(agreement["sam_box_padding_fraction"]),
            "edge_margin_px": float(agreement.get("chip_edge_margin_px", 2.0)),
        }
        consensuses = cluster_proposals(
            analysis_detections,
            proposal_models=tuple(specialized_models),
            support_models=tuple(zero_shot_models),
            support_labels=tuple(agreement["support_labels"]),
            clear_proposal_score=float(
                proposal_validation.get("clear_proposal_score", 0.70)
            ),
            **agreement_kwargs,
        )
        if seed_priority["strategy"] == "seed_distance":
            reliability_attribute = seed_priority["reliability_attribute"]
            minimum_reliability = seed_priority["minimum_reliability"]
            seed_points = {}
            for sample in samples:
                eligible = [
                    seed.point
                    for seed in sample.source_seeds
                    if reliability_attribute is None
                    or (
                        seed.priority_reliability is not None
                        and seed.priority_reliability >= minimum_reliability
                    )
                ]
                if eligible:
                    seed_points[sample.sample_id] = MultiPoint(eligible)
            consensuses = rank_consensuses(
                consensuses,
                seed_points,
            )
        segmentations, segmenter_metadata = run_sam2(
            samples,
            consensuses,
            model_cache=model_cache,
            device=spec.device,
            diagnostics_dir=output_dir / "raw_masks",
            detections=analysis_detections,
            candidate_policy=segmentation_config["candidate_policy"],
            prompt_models=tuple(specialized_models),
            segmenter_name=config.get("segmenter"),
        )
        segmentations = group_segmentations(
            segmentations,
            max_gap_m=installation_max_gap_m,
        )
        segmenter_metadata["installation_candidate_count"] = len(
            {item.installation_id for item in segmentations}
        )
        deduplicated_segmentations = deduplicate_segmentations(
            segmentations,
            crs=str(config["imagery"]["crs"]),
            config=consolidation_config,
            source_seed_ids_by_sample={
                sample.sample_id: sample.source_seed_ids
                for sample in samples
            },
        )
        global_installations = group_installations(
            deduplicated_segmentations,
            max_gap=float(
                consolidation_config.get(
                    "installation_max_gap_m",
                    2.0,
                )
            ),
        )
        segmenter_metadata["deduplicated_mask_count"] = len(
            deduplicated_segmentations
        )
        segmenter_metadata["global_installation_count"] = len(
            global_installations
        )

    manifest.update(
        {
            "project": {
                "slug": context.project_slug,
                "name": context.config["project"].get("name"),
            },
            "run": {
                **(
                    {"run_id": spec.run_id}
                    if spec.run_kind != "project"
                    else {}
                ),
                "run_kind": spec.run_kind,
                "created_at": started_at.isoformat(),
                "started_at": started_at.isoformat(),
                "git_revision": _git_revision(),
                "operators": list(spec.operators),
                "device_requested": spec.device,
                "prepare_only": spec.prepare_only,
                "models_requested": selected_models,
                **(
                    {"prompt_profile": selected_prompt_profile}
                    if selected_prompt_profile is not None
                    else {}
                ),
                "source_attributes_are_ground_truth": False,
                "project_config_sha256": context.config_sha256,
            },
            "imagery": redact_url_mapping(config["imagery"]),
            "crop_profiles": run_crop_profiles,
            "agreement": config["agreement"],
            "proposal_validation": config.get("proposal_validation", {}),
            "segmentation": segmentation_config,
            "model_roles": model_roles,
            "vocabulary": vocabulary,
            "model_settings": {
                name: effective_model_settings(config, name)
                for name in set(selected_models + model_roles["validator"])
            },
            "appearance_analysis": config.get("appearance_analysis", {}),
            "seed_priority": seed_priority,
            "installation_grouping": {
                "max_gap_m": installation_max_gap_m,
            },
            "consolidation": consolidation_config,
            "models": model_metadata,
            "model_registry": {
                name: model_manifest(name)
                for name in dict.fromkeys([
                    *selected_models,
                    *([config["segmenter"]] if config.get("segmenter") else []),
                ])
            },
            "segmenter": segmenter_metadata,
            "hardware": hardware_metadata,
        }
    )
    gpkg_path = write_project_outputs(
        output_dir,
        crs=config["imagery"]["crs"],
        samples=samples,
        detections=detections,
        consensuses=consensuses,
        segmentations=segmentations,
        deduplicated_masks=deduplicated_segmentations,
        installations=global_installations,
        manifest=manifest,
        context=context,
        proposal_models=tuple(specialized_models),
    )
    visualization = config["visualization"]
    gallery_path = render_gallery(
        output_dir / "qa",
        samples,
        analysis_detections,
        consensuses,
        segmentations,
        max_cases=(
            spec.visual_limit
            if spec.visual_limit is not None
            else int(visualization.get("max_cases", 5))
        ),
        dpi=int(visualization.get("dpi", 160)),
        chip_config=None,
        model_names=display_models,
        imagery_config=redact_url_mapping(config["imagery"]),
        proposal_validation_config=config.get("proposal_validation", {}),
        chip_guide_width_ratio=float(
            visualization.get(
                "chip_guide_width_ratio",
                DEFAULT_CHIP_GUIDE_WIDTH_RATIO,
            )
        ),
        chip_display_offset_m=float(
            visualization.get("chip_display_offset_m", 0.8)
        ),
        path_serializer=context.relative_path,
    )
    completed_at = datetime.now(timezone.utc)
    manifest["run"].update(
        {
            "completed_at": completed_at.isoformat(),
            "duration_s": round(time.monotonic() - started_monotonic, 2),
        }
    )
    _refresh_peak_hardware_metadata(manifest["hardware"])
    write_run_metadata(gpkg_path, output_dir / "run.yaml", manifest)
    result = {
        "project": context.project_slug,
        "run_spec": spec,
        "output_dir": output_dir,
        "manifest_path": output_dir / "run.yaml",
        "geopackage_path": gpkg_path,
        "gallery_path": gallery_path,
        "sample_count": len(samples),
        "detection_count": len(detections),
        "analysis_detection_count": len(analysis_detections),
        "consensus_count": sum(
            item.accepted_for_segmentation for item in consensuses
        ),
        "mask_count": len(segmentations),
        "installation_count": len(global_installations),
        "model_metadata": model_metadata,
        "segmenter_metadata": segmenter_metadata,
    }
    log.info("Project run complete: %s", result)
    return result
