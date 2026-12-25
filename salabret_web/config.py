"""Configuration contract for the unified salabret web server."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlsplit

import yaml

from salabret_pipeline.transfer import DEFAULT_MAX_BYTES
from salabret_pipeline.project import validate_project_slug
from salabret_pipeline.config import load_task_defaults
from salabret_pipeline.model_catalog import normalize_vocabulary


@dataclass(frozen=True)
class InputRoot:
    """One administrator-approved directory for browsing spatial inputs."""

    root_id: str
    label: str
    path: Path
    listed: bool = True


@dataclass(frozen=True)
class DraftPreset:
    """An explicit starting selection in one approved input root, never a saved run."""

    root_id: str
    name: str
    slug: str
    origin: str
    seeds: str
    seed_layer: str
    vrt: str
    context: str
    context_layer: str
    count: int | None
    proposal_model: str
    prepare_only: bool
    edition: Mapping[str, str]
    description: str = ''
    vocabulary: Mapping[str, list[str]] = field(default_factory=dict)

    @classmethod
    def from_mapping(cls, value: object) -> DraftPreset:
        """Validate the administrator's preset. Paths are confined again at inspection."""
        item = _mapping(value, 'startup_draft')
        required = ('root_id', 'name', 'slug', 'origin', 'seeds', 'seed_layer', 'vrt')
        if any(not isinstance(item.get(k), str) or not item[k].strip() for k in required):
            raise ValueError(f'Startup draft requires {", ".join(required)}')
        validate_project_slug(item['slug'])
        count = item.get('count')
        if count is not None and (type(count) is not int or count < 1):
            raise ValueError('Startup draft count must be a positive integer or null (all seeds)')
        context, layer = item.get('context', ''), item.get('context_layer', '')
        if not isinstance(layer, str) or bool(context) != bool(layer):
            raise ValueError('Startup context requires both a file and a layer')
        for path in (item['seeds'], item['vrt'], context):
            if (not isinstance(path, str) or Path(path).is_absolute() or '..' in Path(path).parts
                    or '\\' in path or '://' in path):
                raise ValueError('Startup input paths must be relative to a named root')
        mode = item.get('prepare_only', False)
        if not isinstance(mode, bool):
            raise ValueError('Startup prepare_only must be a boolean')
        edition = _mapping(item.get('edition', {}), 'edition')
        description = item.get('description', '')
        if not isinstance(description, str):
            raise ValueError('Startup description must be text')
        vocabulary = {}
        if 'vocabulary_preset' in item:
            name = item['vocabulary_preset']
            choices = load_task_defaults()['vocabularies']
            if not isinstance(name, str) or name not in choices:
                raise ValueError(f'Unknown startup vocabulary preset: {name}')
            vocabulary = normalize_vocabulary({'vocabulary': choices[name]})
        return cls(**{k: item[k].strip() for k in required}, count=count, context=context,
                   context_layer=layer, proposal_model=str(item.get('proposal_model', '')),
                   prepare_only=mode, description=description, vocabulary=vocabulary, edition={k: str(v) for k, v in edition.items()
                   if k in ('provider', 'year', 'attribution', 'license') and v is not None})


@dataclass(frozen=True)
class ReferenceMap:
    """Public WMS layer with optional provenance for matching a run's ortho."""

    label: str
    url: str
    layer: str
    attribution: str
    provider: str | None = None
    product: str | None = None
    year: int | None = None

    @classmethod
    def from_mapping(cls, value: object) -> ReferenceMap:
        """Require explicit browser-facing layer metadata and an HTTP(S) endpoint."""
        item = _mapping(value, 'reference_maps entry')
        keys = ('label', 'url', 'layer', 'attribution')
        if any(not isinstance(item.get(k), str) or not item[k].strip() for k in keys):
            raise ValueError('Each reference map needs a label, url, layer and attribution')
        url = urlsplit(item['url'])
        if url.scheme not in {'http', 'https'} or not url.hostname or url.username or url.password or url.fragment:
            raise ValueError('Reference map url must be a public HTTP(S) endpoint')
        provenance = {}
        for key in ('provider', 'product'):
            if key in item:
                if not isinstance(item[key], str) or not item[key].strip():
                    raise ValueError(f'Reference map {key} must be a non-empty string')
                provenance[key] = item[key].strip()
        if 'year' in item and (type(item['year']) is not int or item['year'] < 1):
            raise ValueError('Reference map year must be a positive integer')
        return cls(**{k: item[k].strip() for k in keys}, **provenance, year=item.get('year'))


@dataclass(frozen=True)
class WebConfig:
    """Resolved server, storage, and worker settings."""

    host: str
    port: int
    projects_root: Path
    review_roots: tuple[Path, ...]
    jobs_database: Path
    logs_dir: Path
    max_parallel_runs: int
    input_roots: tuple[InputRoot, ...] = ()
    resource_catalogs: tuple[tuple[str, Path], ...] = ()
    project_transfer_max_bytes: int = DEFAULT_MAX_BYTES
    startup_drafts: tuple[DraftPreset, ...] = ()
    reference_maps: tuple[ReferenceMap, ...] = ()
    minimum_accepted_masks: int = 1
    review_pilots: Mapping[str, Path] = field(default_factory=dict)


def _mapping(value: object, name: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError(f"Web configuration requires a '{name}' mapping")
    return value


def _reference_maps(value: object) -> tuple[ReferenceMap, ...]:
    if not isinstance(value, list):
        raise ValueError("reference_maps must be a list")
    return tuple(ReferenceMap.from_mapping(item) for item in value)


def _read_reference_maps(path: Path) -> tuple[ReferenceMap, ...]:
    data = _mapping(yaml.safe_load(path.read_text(encoding="utf-8")), "reference map catalog")
    return _reference_maps(data.get("reference_maps"))


def load_project_reference_maps(project_root: Path) -> tuple[ReferenceMap, ...]:
    """Read the optional project map catalog independently of the run config."""
    catalog = project_root / "resources" / "reference-maps.yaml"
    try:
        path = catalog.resolve(strict=True)
        if not path.is_relative_to(project_root.resolve()):
            raise ValueError("El fitxer ha de quedar dins del projecte.")
        return _read_reference_maps(path)
    except FileNotFoundError:
        return ()
    except (OSError, RuntimeError, ValueError, yaml.YAMLError) as error:
        raise ValueError(f"No s’ha pogut llegir el catàleg WMS del projecte: {error}") from error


def _resolved(base: Path, value: object, name: str) -> Path:
    if not isinstance(value, (str, Path)) or not str(value).strip():
        raise ValueError(f"Web configuration requires {name}")
    path = Path(value)
    return path.resolve() if path.is_absolute() else (base / path).resolve()


def load_web_config(path: Path) -> WebConfig:
    """Load and validate one web-server YAML configuration."""
    config_path = Path(path).resolve()
    if not config_path.is_file():
        raise FileNotFoundError(f"Web configuration not found: {config_path}")
    with config_path.open(encoding="utf-8") as stream:
        raw = yaml.safe_load(stream) or {}
    if not isinstance(raw, Mapping) or raw.get("schema_version") != 1:
        raise ValueError("Unsupported or missing web schema_version")
    server = _mapping(raw.get("server"), "server")
    storage = _mapping(raw.get("storage"), "storage")
    workers = _mapping(raw.get("workers", {}), "workers")
    review = _mapping(raw.get("review", {}), "review")
    minimum_accepted = review.get("minimum_accepted_masks", 1)
    if type(minimum_accepted) is not int or minimum_accepted < 1:
        raise ValueError("review.minimum_accepted_masks must be a positive integer")
    host = str(server.get("host", "127.0.0.1")).strip()
    port = int(server.get("port", 8000))
    if not host:
        raise ValueError("Web server host cannot be empty")
    if not 1 <= port <= 65535:
        raise ValueError("Web server port must be between 1 and 65535")
    roots = storage.get("review_roots", [])
    if not isinstance(roots, list) or not roots:
        raise ValueError("Web storage review_roots must be a non-empty list")
    parallel = int(workers.get("max_parallel_runs", 1))
    if parallel < 1:
        raise ValueError("Web max_parallel_runs must be at least one")
    transfer_max_bytes = int(storage.get("project_transfer_max_bytes", DEFAULT_MAX_BYTES))
    if transfer_max_bytes < 1:
        raise ValueError("Web project_transfer_max_bytes must be positive")
    base = config_path.parent
    projects_root = _resolved(base, storage.get("projects_root"), "projects_root")
    pilots = _mapping(review.get("pilots", {}), "review.pilots")
    review_pilots = {}
    for slug, filename in pilots.items():
        validate_project_slug(slug)
        access = _resolved(base, filename, "review.pilots")
        if access.is_relative_to(projects_root):
            raise ValueError("Els comptes de Tailscale s’han de guardar fora de les campanyes.")
        if access in review_pilots.values():
            raise ValueError("Cada pilot necessita el seu propi fitxer d’accés.")
        review_pilots[slug] = access
    raw_input_roots = storage.get("input_roots", [])
    if not isinstance(raw_input_roots, list):
        raise ValueError("Web storage input_roots must be a list")
    input_roots: list[InputRoot] = []
    root_ids: set[str] = set()
    for index, raw_root in enumerate(raw_input_roots, start=1):
        root = _mapping(raw_root, f"input_roots entry {index}")
        root_id = str(root.get("id", "")).strip()
        label = str(root.get("label", "")).strip()
        if not root_id or any(
            character not in "abcdefghijklmnopqrstuvwxyz0123456789-"
            for character in root_id
        ):
            raise ValueError("Web input root id must be a lowercase slug")
        if root_id in root_ids:
            raise ValueError(f"Duplicate web input root id: {root_id}")
        if not label:
            raise ValueError(f"Web input root {root_id} requires a label")
        root_path = _resolved(base, root.get("path"), f"input root {root_id}")
        if root.get('optional') is True and not root_path.exists():
            continue
        if not root_path.is_dir():
            raise ValueError(f"Web input root {root_id} must be a directory")
        if root_path == Path(root_path.anchor):
            raise ValueError("Web input roots cannot expose a filesystem root")
        root_ids.add(root_id)
        listed = root.get('listed', True)
        if not isinstance(listed, bool):
            raise ValueError(f'Input root {root_id}: listed must be boolean')
        input_roots.append(InputRoot(root_id, label, root_path, listed))
    raw_catalogs = storage.get("resource_catalogs", {})
    if not isinstance(raw_catalogs, Mapping):
        raise ValueError("Web storage resource_catalogs must be a mapping")
    allowed_catalogs = {"seed_sources", "imagery_sources", "context_sources"}
    unknown_catalogs = set(raw_catalogs).difference(allowed_catalogs)
    if unknown_catalogs:
        raise ValueError(
            f"Unsupported web resource catalog: {sorted(unknown_catalogs)[0]}"
        )
    presets = raw.get('startup_drafts', [])
    if not isinstance(presets, list):
        raise ValueError('startup_drafts must be an ordered list')
    map_catalogs = raw.get("reference_map_catalogs", [])
    if not isinstance(map_catalogs, list):
        raise ValueError("reference_map_catalogs must be a list of YAML paths")
    reference_maps: dict[tuple[str, str], ReferenceMap] = {}
    for path in map_catalogs:
        for entry in _read_reference_maps(_resolved(base, path, "reference map catalog")):
            reference_maps[entry.url, entry.layer] = entry
    for entry in _reference_maps(raw.get("reference_maps", [])):
        reference_maps[entry.url, entry.layer] = entry
    return WebConfig(
        host=host,
        review_pilots=review_pilots,
        port=port,
        projects_root=projects_root,
        review_roots=tuple(
            _resolved(base, value, "review_roots entry") for value in roots
        ),
        jobs_database=_resolved(
            base,
            storage.get("jobs_database"),
            "jobs_database",
        ),
        logs_dir=_resolved(base, storage.get("logs_dir"), "logs_dir"),
        max_parallel_runs=parallel,
        project_transfer_max_bytes=transfer_max_bytes,
        input_roots=tuple(input_roots),
        startup_drafts=tuple(DraftPreset.from_mapping(item) for item in presets),
        reference_maps=tuple(reference_maps.values()),
        minimum_accepted_masks=minimum_accepted,
        resource_catalogs=tuple(
            (
                kind,
                _resolved(base, raw_catalogs[kind], f"resource catalog {kind}"),
            )
            for kind in ("seed_sources", "imagery_sources", "context_sources")
            if kind in raw_catalogs
        ),
    )
