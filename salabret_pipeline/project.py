"""Persistent project layout, configuration, and scaffolding helpers."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass
import hashlib
from pathlib import Path
import re
from typing import Any

import yaml

from .filters import normalize_attribute_filters
from .region import SelectionRegion
from .config import load_task_defaults


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PROJECTS_ROOT = REPOSITORY_ROOT / "projects"
DEFAULT_TEST_CONFIG_PATH = Path("tests/smoke/test.yaml")
REPOSITORY_URI_PREFIX = "repository://"
_SLUG_PATTERN = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_RUN_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def validate_project_slug(slug: str) -> str:
    """Return a normalized project slug or raise for an unsafe name."""
    normalized = slug.strip()
    if (
        normalized != slug
        or len(normalized) > 63
        or not _SLUG_PATTERN.fullmatch(normalized)
    ):
        raise ValueError(
            "Project slug must contain only lowercase letters, numbers, and "
            "single hyphens"
        )
    return normalized


def deep_merge(
    base: Mapping[str, Any],
    overrides: Mapping[str, Any],
) -> dict[str, Any]:
    """Recursively merge mappings while replacing scalar and list values."""
    merged = deepcopy(dict(base))
    for key, value in overrides.items():
        existing = merged.get(key)
        if isinstance(existing, Mapping) and isinstance(value, Mapping):
            merged[key] = deep_merge(existing, value)
        else:
            merged[key] = deepcopy(value)
    return merged


def _load_mapping(path: Path) -> dict[str, Any]:
    with path.open(encoding="utf-8") as stream:
        value = yaml.safe_load(stream) or {}
    if not isinstance(value, dict):
        raise ValueError(f"Expected a YAML mapping in {path}")
    return value


@dataclass(frozen=True)
class ProjectLayout:
    """Filesystem locations belonging to one persistent project."""

    projects_root: Path
    slug: str
    calada_id: str = 'inicial'

    def __post_init__(self) -> None:
        object.__setattr__(self, "projects_root", self.projects_root.resolve())
        object.__setattr__(self, "slug", validate_project_slug(self.slug))
        validate_project_slug(self.calada_id)

    @property
    def root(self) -> Path:
        """Return the isolated project root directory."""
        return self.projects_root / self.slug

    @property
    def config_path(self) -> Path:
        """The original project file remains the initial calada without migration."""
        if self.calada_id == 'inicial':
            return self.root / 'project.yaml'
        path = self.root / 'calades' / f'{self.calada_id}.yaml'
        if path.resolve() != path:
            raise ValueError('La configuració de calada no pot ser un enllaç.')
        return path

    @property
    def test_config_path(self) -> Path:
        """Return the default smoke-test configuration path."""
        return self.root / DEFAULT_TEST_CONFIG_PATH

    @property
    def data_dir(self) -> Path:
        """Return the standard project input directory."""
        return self.root / "data"

    @property
    def seeds_dir(self) -> Path:
        """Return the standard project seed-dataset directory."""
        return self.data_dir / "seeds"

    @property
    def orthophotos_dir(self) -> Path:
        """Return the standard project orthophoto directory."""
        return self.data_dir / "orthophotos"

    @property
    def tests_dir(self) -> Path:
        """Return the project test-definition directory."""
        return self.root / "tests"

    @property
    def smoke_test_dir(self) -> Path:
        """Return the canonical smoke-test directory."""
        return self.tests_dir / "smoke"

    @property
    def sandbox_dir(self) -> Path:
        """Return the project-local temporary workspace."""
        return self.root / "sandbox"

    @property
    def cache_dir(self) -> Path:
        """Return the standard project cache directory."""
        return self.sandbox_dir / "cache"

    @property
    def model_cache_dir(self) -> Path:
        """Return the standard project model cache directory."""
        return self.sandbox_dir / "models"

    @property
    def test_runs_dir(self) -> Path:
        """Return the project-test output directory."""
        return self.sandbox_dir / "tests"

    @property
    def dist_dir(self) -> Path:
        """Return the project result directory."""
        return self.root / "dist"

    @property
    def readme_path(self) -> Path:
        """Return the project-local README path."""
        return self.root / "README.md"

    @property
    def gitignore_path(self) -> Path:
        """Return the project-local Git ignore path."""
        return self.root / ".gitignore"


@dataclass(frozen=True)
class ProjectContext:
    """Loaded project configuration bound to its isolated filesystem root."""

    layout: ProjectLayout
    config: dict[str, Any]
    enforce_directory_slug: bool = True

    def __post_init__(self) -> None:
        copied = deepcopy(self.config)
        project = copied.get("project")
        if not isinstance(project, Mapping):
            raise ValueError("project.yaml must contain a 'project' mapping")
        configured_slug = project.get("slug")
        if self.enforce_directory_slug and configured_slug != self.layout.slug:
            raise ValueError(
                "Configured project slug does not match its directory: "
                f"{configured_slug!r} != {self.layout.slug!r}"
            )
        if copied.get("schema_version") != 1:
            raise ValueError("Unsupported or missing project schema_version")
        if copied.get('raster_retention','crops') not in ('receipts','crops'):
            raise ValueError('raster_retention must be receipts or crops')
        if not isinstance(copied.get("pipeline"), Mapping):
            raise ValueError("project.yaml must contain a 'pipeline' mapping")
        paths = copied.get("paths")
        if not isinstance(paths, Mapping):
            raise ValueError("project.yaml must contain a 'paths' mapping")
        object.__setattr__(self, "config", copied)
        if self.layout.calada_id != 'inicial':
            key = self.layout.calada_id
            if copied.get('calada', {}).get('id') != key:
                raise ValueError('El fitxer i l’identificador de la calada no coincideixen.')
            for name, expected in [('output_dir', f'dist/calades/{key}'), ('cache_dir', f'sandbox/calades/{key}/cache')]:
                if paths.get(name) != expected or self.resolve_path(expected) != self.root / expected:
                    raise ValueError(f'La calada ha de conservar el seu propi {name}.')
        for key in (
            "cache_dir",
            "model_cache_dir",
            "output_dir",
            "test_output_dir",
        ):
            if key not in paths:
                raise ValueError(f"Missing configured project path: {key}")
            if key == "model_cache_dir":
                self.resolve_shared_cache_path(paths[key])
            else:
                self.resolve_path(paths[key])
        pipeline = copied["pipeline"]
        source = pipeline.get("source", {})
        if isinstance(source, Mapping) and "path" in source:
            self.resolve_input_path(source["path"])
        imagery = pipeline.get("imagery", {})
        if isinstance(imagery, Mapping):
            if "path" in imagery:
                self.resolve_input_path(imagery["path"])
            configured_sources = imagery.get("sources", [])
            if isinstance(configured_sources, list):
                for imagery_source in configured_sources:
                    if not isinstance(imagery_source, Mapping):
                        continue
                    folders = imagery_source.get("folders", [])
                    if isinstance(folders, list):
                        for folder in folders:
                            self.resolve_input_path(folder)
                    if "catalog_path" in imagery_source:
                        self.resolve_path(imagery_source["catalog_path"])
                    if "cache_root" in imagery_source:
                        self.resolve_shared_cache_path(imagery_source["cache_root"])
        parcels = pipeline.get("parcels", {})
        if isinstance(parcels, Mapping) and "path" in parcels:
            self.resolve_input_path(parcels["path"])
        spatial_context = pipeline.get("spatial_context", {})
        if isinstance(spatial_context, Mapping):
            context_source = spatial_context.get("source", {})
            if isinstance(context_source, Mapping) and "path" in context_source:
                self.resolve_input_path(context_source["path"])
        model_comparison = pipeline.get("model_comparison", {})
        if isinstance(model_comparison, Mapping) and "output_dir" in model_comparison:
            self.resolve_path(model_comparison["output_dir"])

    @classmethod
    def load(
        cls,
        slug: str,
        *,
        projects_root: Path = DEFAULT_PROJECTS_ROOT,
        calada_id: str = 'inicial',
    ) -> ProjectContext:
        """Load one project from ``projects/<slug>/project.yaml``."""
        layout = ProjectLayout(projects_root, slug, calada_id)
        if not layout.config_path.is_file():
            raise FileNotFoundError(
                f"Project configuration not found: {layout.config_path}"
            )
        return cls(layout, _load_mapping(layout.config_path))

    @property
    def root(self) -> Path:
        """Return this project's root directory."""
        return self.layout.root

    @property
    def project_slug(self) -> str:
        """Return the stable logical project identifier."""
        return str(self.config["project"]["slug"])

    @property
    def data_only(self) -> bool:
        """The root file of a split project owns inputs, not an implicit first run."""
        return self.layout.calada_id == 'inicial' and self.config.get('plan_storage') == 'named'

    @property
    def pipeline_config(self) -> dict[str, Any]:
        """Return pipeline settings with canonical project paths attached."""
        pipeline = deepcopy(self.config["pipeline"])
        pipeline["paths"] = deepcopy(self.config["paths"])
        return pipeline

    @property
    def config_sha256(self) -> str:
        """Return a stable digest of the effective project configuration."""
        serialized = yaml.safe_dump(
            self.config,
            allow_unicode=True,
            sort_keys=True,
        ).encode("utf-8")
        return hashlib.sha256(serialized).hexdigest()

    def resolve_path(self, value: str | Path) -> Path:
        """Resolve a managed path and require it to stay inside the project."""
        if isinstance(value, str) and value.startswith(REPOSITORY_URI_PREFIX):
            raise ValueError(
                f"Managed project paths cannot use repository URIs: {value}"
            )
        path = Path(value)
        if path.is_absolute():
            raise ValueError(f"Project paths must be relative: {value}")
        resolved = (self.root / path).resolve()
        try:
            resolved.relative_to(self.root.resolve())
        except ValueError as error:
            raise ValueError(f"Project path escapes project root: {value}") from error
        return resolved

    def resolve_input_path(self, value: str | Path) -> Path:
        """Resolve a project-relative, repository, or absolute input path."""
        if isinstance(value, str) and value.startswith(REPOSITORY_URI_PREFIX):
            relative_value = value.removeprefix(REPOSITORY_URI_PREFIX)
            relative_path = Path(relative_value)
            if not relative_value or relative_path.is_absolute():
                raise ValueError(f"Invalid repository path URI: {value}")
            resolved = (REPOSITORY_ROOT / relative_path).resolve()
            try:
                resolved.relative_to(REPOSITORY_ROOT.resolve())
            except ValueError as error:
                raise ValueError(
                    f"Repository path escapes repository root: {value}"
                ) from error
            return resolved
        path = Path(value)
        return path.resolve() if path.is_absolute() else self.resolve_path(path)

    def portable_input_path(self, path: str | Path) -> str:
        """Serialize an input path relative to the project or repository."""
        resolved = self.resolve_input_path(path)
        try:
            return resolved.relative_to(self.root.resolve()).as_posix()
        except ValueError:
            pass
        try:
            repository_path = resolved.relative_to(REPOSITORY_ROOT.resolve())
        except ValueError:
            return str(resolved)
        return f"{REPOSITORY_URI_PREFIX}{repository_path.as_posix()}"

    def resolve_shared_cache_path(self, value: str | Path) -> Path:
        """Resolve a project cache or a repository-global cache under sandbox."""
        if isinstance(value, str) and value.startswith(REPOSITORY_URI_PREFIX):
            resolved = self.resolve_input_path(value)
            repository_sandbox = (REPOSITORY_ROOT / "sandbox").resolve()
            try:
                resolved.relative_to(repository_sandbox)
            except ValueError as error:
                raise ValueError(
                    "Shared repository caches must stay under repository://sandbox/"
                ) from error
            return resolved
        return self.resolve_path(value)

    def relative_path(self, path: str | Path) -> str:
        """Serialize an absolute project path as a portable relative path."""
        path = Path(path)
        resolved = path.resolve() if path.is_absolute() else self.resolve_path(path)
        try:
            return resolved.relative_to(self.root.resolve()).as_posix()
        except ValueError as error:
            raise ValueError(f"Path is outside project root: {path}") from error

    def configured_path(self, name: str) -> Path:
        """Resolve one entry from the top-level ``paths`` mapping."""
        paths = self.config["paths"]
        if name not in paths:
            raise KeyError(f"Unknown configured project path: {name}")
        if name == "model_cache_dir":
            return self.resolve_shared_cache_path(paths[name])
        return self.resolve_path(paths[name])

    def with_overrides(self, overrides: Mapping[str, Any]) -> ProjectContext:
        """Return a new context with deterministic test-time overrides."""
        return ProjectContext(
            self.layout,
            deep_merge(self.config, overrides),
            enforce_directory_slug=self.enforce_directory_slug,
        )


def _deduplicate(values: Sequence[Any]) -> tuple[Any, ...]:
    return tuple(dict.fromkeys(values))


def normalize_operators(values: Sequence[object]) -> tuple[str, ...]:
    """Return canonical run operator names or reject blank and duplicate names."""
    if isinstance(values, (str, bytes)):
        raise ValueError("Run operators must be a list or tuple of names")
    operators: list[str] = []
    for value in values:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("Run operator names must be non-empty strings")
        operator = value.strip()
        if operator in operators:
            raise ValueError(f"Duplicate run operator: {operator}")
        operators.append(operator)
    return tuple(operators)


def run_operators(run: Mapping[str, Any]) -> tuple[str, ...]:
    """Read canonical operators, falling back to one legacy scalar operator."""
    if "operators" in run:
        configured = run["operators"]
        if not isinstance(configured, (list, tuple)):
            raise ValueError("Run operators must be a list or tuple of names")
        return normalize_operators(configured)
    legacy = run.get("operator")
    if legacy in (None, ""):
        return ()
    return normalize_operators((legacy,))


@dataclass(frozen=True)
class RunSpec:
    """Normalized, immutable selection and execution settings for one run."""

    run_id: str = "run"
    count: int | None = None
    source_fids: tuple[int, ...] = ()
    source_filters: tuple[tuple[str, object], ...] = ()
    selection_strategy: str = "source_order"
    random_seed: int = 0
    stratify_by: str | None = None
    model_names: tuple[str, ...] = ()
    prompt_profile: str | None = None
    device: str = "auto"
    prepare_only: bool = False
    overwrite: bool = False
    visual_limit: int | None = None
    run_kind: str = "project"
    operators: tuple[str, ...] = ()
    region: SelectionRegion | None = None

    def __post_init__(self) -> None:
        if self.region is not None and not isinstance(self.region, SelectionRegion):
            raise ValueError('Run region must be a SelectionRegion')
        if not isinstance(self.run_id, str):
            raise ValueError("run_id must be a simple directory name")
        if (
            not _RUN_ID_PATTERN.fullmatch(self.run_id)
            or ".." in self.run_id
        ):
            raise ValueError("run_id must be a simple directory name")
        if self.count is not None and (
            isinstance(self.count, bool)
            or not isinstance(self.count, int)
            or self.count < 1
        ):
            raise ValueError("Run count must be at least one")
        source_fids = _deduplicate(tuple(self.source_fids))
        if any(
            isinstance(value, bool)
            or not isinstance(value, int)
            or value < 0
            for value in source_fids
        ):
            raise ValueError("Source FIDs must be non-negative integers")
        if any(not isinstance(value, str) for value in self.model_names):
            raise ValueError("Model names must be strings")
        raw_filters = tuple(self.source_filters)
        if any(not isinstance(item, tuple) or len(item) != 2 for item in raw_filters):
            raise ValueError("Source filters must contain attribute/value pairs")
        filters = normalize_attribute_filters(dict(raw_filters))
        if self.selection_strategy not in {"source_order", "maximin", "random"}:
            raise ValueError(
                f"Unsupported selection strategy: {self.selection_strategy}"
            )
        if isinstance(self.random_seed, bool) or not isinstance(
            self.random_seed,
            int,
        ):
            raise ValueError("random_seed must be an integer")
        if self.stratify_by is not None:
            if not isinstance(self.stratify_by, str) or not self.stratify_by.strip():
                raise ValueError("stratify_by must be a non-empty attribute name")
            if self.selection_strategy != "random":
                raise ValueError("Stratified selection requires the random strategy")
            if self.count is None:
                raise ValueError("Stratified selection requires a finite count")
            if source_fids:
                raise ValueError("Stratified selection cannot use explicit source FIDs")
        models = _deduplicate(
            tuple(value.strip() for value in self.model_names if value.strip())
        )
        if self.device not in {"auto", "cuda", "cpu"}:
            raise ValueError(f"Unsupported device: {self.device}")
        if self.visual_limit is not None and self.visual_limit < 0:
            raise ValueError("visual_limit cannot be negative")
        if self.run_kind not in {"project", "project_test", "repository_test"}:
            raise ValueError(f"Unsupported run kind: {self.run_kind}")
        if self.run_kind == "project" and self.overwrite:
            raise ValueError(
                "Completed project executions are immutable; duplicate the project instead"
            )
        operators = normalize_operators(tuple(self.operators))
        object.__setattr__(self, "source_fids", source_fids)
        object.__setattr__(
            self,
            "source_filters",
            tuple(filters.items()),
        )
        object.__setattr__(self, "model_names", models)
        object.__setattr__(
            self,
            "stratify_by",
            self.stratify_by.strip() if self.stratify_by is not None else None,
        )
        object.__setattr__(self, "operators", operators)

    @classmethod
    def from_config(
        cls,
        config: Mapping[str, Any],
        *,
        run_id: str | None = None,
        count: int | None = None,
        all_samples: bool = False,
        source_fids: Sequence[int] | None = None,
        source_filters: Mapping[str, object] | None = None,
        selection_strategy: str | None = None,
        random_seed: int | None = None,
        stratify_by: str | None = None,
        model_names: Sequence[str] | None = None,
        prompt_profile: str | None = None,
        device: str | None = None,
        prepare_only: bool | None = None,
        overwrite: bool | None = None,
        visual_limit: int | None = None,
        run_kind: str = "project",
        operators: Sequence[str] | None = None,
    ) -> RunSpec:
        """Build a run spec from project defaults plus explicit CLI values."""
        selection = config.get("selection", {})
        run = config.get("run", {})
        pipeline = config.get("pipeline", {})
        if not all(
            isinstance(value, Mapping) for value in (selection, run, pipeline)
        ):
            raise ValueError("Project selection, run, and pipeline must be mappings")

        configured_visual_limit = run.get("visual_limit")
        configured_filters = selection.get("filters", {})
        if not isinstance(configured_filters, Mapping):
            raise ValueError("Project selection filters must be a mapping")
        selected_filters = (
            source_filters if source_filters is not None else configured_filters
        )
        selected_count = (
            None
            if all_samples
            else count if count is not None else selection.get("count")
        )
        selected_fids = tuple(
            source_fids
            if source_fids is not None
            else selection.get("source_fids", ())
        )
        selected_strategy = str(
            selection_strategy
            if selection_strategy is not None
            else selection.get("strategy", "source_order")
        )
        selected_stratify_by = (
            stratify_by
            if stratify_by is not None
            else selection.get("stratify_by")
        )
        if selected_count is None or selected_fids or selected_strategy != "random":
            selected_stratify_by = None
        return cls(
            run_id=(
                run_id
                if run_id is not None
                else (
                    str(config.get('calada', {}).get('id') or config.get("project", {}).get("slug", "project"))
                    if run_kind == "project"
                    else str(run.get("run_id", "run"))
                )
            ),
            count=selected_count,
            source_fids=selected_fids,
            source_filters=tuple(selected_filters.items()),
            region=SelectionRegion.from_config(selection.get('region')),
            selection_strategy=selected_strategy,
            random_seed=(
                random_seed
                if random_seed is not None
                else int(selection.get("random_seed", 0))
            ),
            stratify_by=selected_stratify_by,
            model_names=tuple(
                model_names
                if model_names is not None
                else selection.get(
                    "models",
                    run.get("models", pipeline.get("models", ())),
                )
            ),
            prompt_profile=(
                prompt_profile
                if prompt_profile is not None
                else run.get("prompt_profile", pipeline.get("prompt_profile"))
            ),
            device=str(device if device is not None else run.get("device", "auto")),
            prepare_only=(
                bool(prepare_only)
                if prepare_only is not None
                else bool(run.get("prepare_only", False))
            ),
            overwrite=(
                False
                if run_kind == "project"
                else bool(overwrite)
                if overwrite is not None
                else bool(run.get("overwrite", False))
            ),
            visual_limit=(
                visual_limit
                if visual_limit is not None
                else (
                    int(configured_visual_limit)
                    if configured_visual_limit is not None
                    else None
                )
            ),
            run_kind=run_kind,
            operators=(
                tuple(operators) if operators is not None else run_operators(run)
            ),
        )


def _imagery_placeholder(source: str) -> dict[str, Any]:
    selected_name = (
        "project-imagery"
        if source == "geotiff_collection"
        else "project-wms"
    )
    common: dict[str, Any] = {
        "source": selected_name,
        "provider": "replace-me",
        "product": "orthophoto",
        "year": 2026,
        "crs": "EPSG:32631" if source == "mgrs_1k_wms" else "EPSG:25831",
        "resolution_m": 0.25,
        "context_size_m": 128,
        "timeout_s": 120,
    }
    if source == "geotiff_collection":
        common["sources"] = [
            {
                "type": "geotiff_collection",
                "name": "project-imagery",
                "folders": ["data/orthophotos"],
                "catalog_path": "sandbox/cache/imagery-index.sqlite",
            }
        ]
    else:
        common["sources"] = [
            {
                "type": source,
                "name": "project-wms",
                "service_url": "https://example.invalid/wms",
                "layer": "replace-me",
                "connect_timeout_s": 10,
                "read_timeout_s": 120,
                "request_interval_s": 1.0,
                "retry_total": 3,
                "retry_backoff_factor_s": 1.0,
                "retry_jitter_s": 0.5,
                "max_width_px": 4096,
                "max_height_px": 4096,
                "offline": False,
                "user_agent": "salabret/0.1 (+replace-with-project-url)",
                **(
                    {
                        "cache_root": "repository://sandbox/imagery-cache",
                        "tile_resolution_m": 0.25,
                    }
                    if source in {"mgrs_1k_wms", "coord_1k_wms"}
                    else {}
                ),
            }
        ]
    return common


def scaffold_config(
    slug: str,
    *,
    name: str | None = None,
    imagery_source: str = "geotiff_collection",
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Create portable project and smoke-test configuration mappings."""
    normalized_slug = validate_project_slug(slug)
    task_defaults = load_task_defaults()["new_project"]
    if imagery_source not in {
        "mgrs_1k_wms",
        "coord_1k_wms",
        "geotiff_collection",
        "wms",
    }:
        raise ValueError(
            "imagery_source must be 'mgrs_1k_wms', 'coord_1k_wms', "
            "'geotiff_collection', or 'wms'"
        )
    project_config = {
        "schema_version": 1,
        "project": {
            "slug": normalized_slug,
            "name": name.strip() if name and name.strip() else normalized_slug,
            "team": [],
        },
        "paths": {
            "cache_dir": "sandbox/cache",
            "model_cache_dir": "repository://sandbox/models",
            "output_dir": "dist",
            "test_output_dir": "sandbox/tests",
        },
        "selection": {
            "count": None,
            "strategy": "source_order",
            "stratify_by": None,
            "source_fids": [],
            "filters": {},
        },
        "run": {
            "device": "auto",
            "operators": [],
            "prepare_only": False,
            "visual_limit": 50,
        },
        "pipeline": {
            "source": {
                "path": "data/seeds/seeds.gpkg",
                "layer": "seeds",
                "crs": "EPSG:25831",
            },
            "imagery": _imagery_placeholder(imagery_source),
            "parcels": {
                "enabled": False,
                "cache_dir": "sandbox/parcel-cache",
                "service_url": "https://ovc.catastro.meh.es/INSPIRE/wfsCP.aspx",
                "type_name": "cp:CadastralParcel",
                "query_buffer_m": 10,
                "context_margin_m": 16,
                "max_context_width_px": 4096,
                "max_context_height_px": 4096,
                "timeout_s": 60,
                "request_interval_s": 1.0,
                "attribution": "Dirección General del Catastro",
                "license": "CC-BY-4.0",
            },
            "buildings": {
                "enabled": False,
                "collection_url": "https://example.invalid/collections/buildings/items",
                "filter": "",
                "search_radius_m": 50,
                "max_candidates": 3,
                "timeout_s": 60,
            },
            "spatial_context": {
                "enabled": False,
                "name": "Entorn",
                "buffer_m": 0,
                "spatial_predicate": "intersects",
                "source": {
                    "type": "local",
                    "path": "data/context/context.gpkg",
                    "layer": "context",
                },
            },
            "context_limits": {
                "max_context_width_px": 4096,
                "max_context_height_px": 4096,
            },
            "models": [],
            "model_roles": {
                "proposal": [],
                "validator": [],
                "evidence": [],
            },
            "vocabulary": deepcopy(task_defaults["vocabulary"]),
            "model_settings": {},
            "crop_profiles": {},
            "segmenter": task_defaults["segmenter"],
            "segmentation": {
                "candidate_policy": "all",
                "quality": {
                    "minimum_prompt_overlap": 0.75,
                    "maximum_mask_to_prompt_area_ratio": 1.25,
                },
            },
            "proposal_validation": {"enabled": False},
            "seed_priority": {"strategy": "none"},
            "agreement": {
                "strategy": "proposal_support",
                "min_models": 1,
                "iou_threshold": 0.3,
                "strong_iou_threshold": 0.45,
                "iom_threshold": 0.5,
                "max_centroid_distance_m": 8,
                "sam_box_padding_fraction": 0.05,
                "sam_prompt_strategy": "median",
                "chip_edge_margin_px": 2,
            },
            "appearance_analysis": {},
            "installation_grouping": {"max_gap_m": 2},
            "consolidation": {
                "duplicates": {
                    "scope": "global",
                    "iou_threshold": 0.50,
                    "iom_threshold": 0.80,
                    "max_area_ratio": 4.0,
                    "min_intersection_area_m2": 0.0,
                },
                "installation_max_gap_m": 2,
            },
            "visualization": {"max_cases": 5, "dpi": 160},
        },
        "review": {
            "overlap_area_tolerance_m2": 0.0,
            "wms": {},
        },
    }
    test_config = {
        "schema_version": 1,
        "test": {"id": "smoke"},
        "selection": {
            "count": 1,
            "strategy": "maximin",
            "stratify_by": None,
            "source_fids": [],
            "filters": {},
        },
        "run": {
            "prepare_only": True,
            "overwrite": False,
            "visual_limit": 1,
        },
        "overrides": {},
    }
    return project_config, test_config


def _project_readme(name: str) -> str:
    return (
        f"# {name}\n\n"
        "This directory is a salabret project. Configure inputs and pipeline "
        "settings in `project.yaml`, and use `tests/smoke/test.yaml` for the "
        "default smoke test.\n\n"
        "Project data belongs under `data/`; generated work is written to "
        "`sandbox/` for temporary/test artifacts and `dist/` for project "
        "results and review workspaces.\n"
    )


def _project_gitignore() -> str:
    return (
        "sandbox/\n"
        "dist/**/*.gpkg-wal\n"
        "dist/**/*.gpkg-shm\n"
        "data/orthophotos/*\n"
        "!data/orthophotos/.gitkeep\n"
    )


def initialize_project(
    slug: str,
    *,
    projects_root: Path = DEFAULT_PROJECTS_ROOT,
    name: str | None = None,
    imagery_source: str = "geotiff_collection",
) -> ProjectContext:
    """Create a persistent project scaffold without overwriting existing data."""
    layout = ProjectLayout(projects_root, slug)
    if layout.root.exists():
        raise FileExistsError(f"Project already exists: {layout.root}")
    project_config, test_config = scaffold_config(
        layout.slug,
        name=name,
        imagery_source=imagery_source,
    )
    for directory in (
        layout.seeds_dir,
        layout.orthophotos_dir,
        layout.smoke_test_dir,
        layout.sandbox_dir,
        layout.cache_dir,
        layout.model_cache_dir,
        layout.test_runs_dir,
        layout.dist_dir,
    ):
        directory.mkdir(parents=True, exist_ok=True)
    with layout.config_path.open("w", encoding="utf-8") as stream:
        yaml.safe_dump(project_config, stream, sort_keys=False)
    with layout.test_config_path.open("w", encoding="utf-8") as stream:
        yaml.safe_dump(test_config, stream, sort_keys=False)
    layout.readme_path.write_text(
        _project_readme(project_config["project"]["name"]),
        encoding="utf-8",
    )
    layout.gitignore_path.write_text(_project_gitignore(), encoding="utf-8")
    (layout.orthophotos_dir / ".gitkeep").write_text("", encoding="utf-8")
    return ProjectContext(layout, project_config)


def list_projects(projects_root: Path = DEFAULT_PROJECTS_ROOT) -> list[str]:
    """List scaffolded project slugs in stable order."""
    root = projects_root.resolve()
    if not root.is_dir():
        return []
    projects: list[str] = []
    for path in root.iterdir():
        if not path.is_dir() or not (path / "project.yaml").is_file():
            continue
        try:
            projects.append(validate_project_slug(path.name))
        except ValueError:
            continue
    return sorted(projects)
