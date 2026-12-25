"""Project lifecycle and compatible public entry points for the web control plane."""

from __future__ import annotations

from copy import deepcopy
import os
import shutil
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Mapping
from uuid import uuid4
import fiona
import yaml
from salabret_pipeline.imagery.dependencies import raster_dependencies, vrt_sources
from salabret_pipeline.shared_imagery import (
    imagery_identity,
    require_same_imagery,
    verify_plan_imagery,
    vrt_fingerprint,
)
from salabret_pipeline.calades import project_run_lock
from .config import DraftPreset
from .local_inputs import require_local_project
from .project_preferences import project_crew, project_roster, save_crew
from salabret_review.crew import CampaignCrew
from salabret_pipeline.input_receipts import check_vectors
from salabret_pipeline.project import (
    ProjectContext,
    ProjectLayout,
    RunSpec,
    initialize_project,
)

from .project_services.catalog import (
    list_project_descriptors,
    model_catalog_descriptors,
    project_descriptor,
)
from .project_services.fields import _number, _text
from .project_services.plans import (
    _apply_project_fields,
    _apply_project_payload,
    _configure_execution,
    _configure_models,
    _configure_selection,
)
from .project_services.preflight import preflight_project
from .project_services.results import (
    has_saved_results,
    project_execution,
    project_outputs_exist,
)
from .project_services.sources import _configure_context_limits


def create_project(projects_root: Path, payload: Mapping[str, Any], *,
                   input_roots: tuple[Path, ...] | None = None, data_only: bool = False,
                   starter: DraftPreset | None = None) -> ProjectContext:
    """Atomically create and validate a project from allowlisted web fields."""
    slug = _text(payload, "slug")
    name = _text(payload, "name")
    root = Path(projects_root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    destination = root / slug
    if destination.exists():
        raise FileExistsError(f"Project already exists: {slug}")
    staging_root = root / f".create-{uuid4().hex}"
    try:
        context = initialize_project(
            slug,
            projects_root=staging_root,
            name=name,
            imagery_source=str(payload.get("imagery_type", "wms")),
        )
        config = context.config
        if data_only:
            config['plan_storage'] = 'named'
            config['raster_retention'] = 'receipts'
            _apply_project_fields(config, payload)
            if starter is not None:
                # Suggestions for the unsaved first plan, never an executable root calada.
                config['selection'].update(count=starter.count, strategy='source_order')
                config['pipeline']['vocabulary'] = deepcopy(starter.vocabulary or config['pipeline']['vocabulary'])
                if starter.proposal_model:
                    _configure_models(config, {'proposal_model':starter.proposal_model})
                config['run']['prepare_only'] = starter.prepare_only
        else:
            _apply_project_payload(config, payload)
        validated = ProjectContext(ProjectLayout(staging_root, slug), config)
        config = validated.config
        if data_only and input_roots is not None:
            require_local_project(validated,input_roots)
        if input_roots is not None and imagery_identity(validated) is not None:
            for src in config['pipeline']['imagery']['sources']:
                src['vrt_fingerprints'] = [vrt_fingerprint(validated.resolve_input_path(f), input_roots) for f in src['folders']]
        if data_only:
            _check_vector_headers(validated)
            check_vectors(validated, (*input_roots, validated.root) if input_roots is not None else None, pin=True)
        with validated.layout.config_path.open("w", encoding="utf-8") as stream:
            yaml.safe_dump(config, stream, sort_keys=False, allow_unicode=True)
        if "members" in payload:
            save_crew(validated, CampaignCrew.create(payload["members"]))
        os.replace(validated.root, destination)
    finally:
        shutil.rmtree(staging_root, ignore_errors=True)
    return ProjectContext.load(slug, projects_root=root)


def _check_vector_headers(context: ProjectContext) -> None:
    """Validate chosen layers without running the plan or scanning all seed geometries."""
    pipeline = context.pipeline_config
    datasets = [(pipeline['source'], True)]
    if pipeline.get('parcels', {}).get('enabled'):
        datasets.append((pipeline['parcels'], False))
    if pipeline.get('spatial_context', {}).get('enabled'):
        datasets.append((pipeline['spatial_context']['source'], False))
    for spec, seeds in datasets:
        try:
            with fiona.open(context.resolve_input_path(spec['path']), layer=spec['layer']) as layer:
                if not layer.crs:
                    raise ValueError(f"Falta el CRS de la capa {spec['layer']}.")
                geo_type = str(layer.schema['geometry']).removeprefix('3D ')
                if seeds and geo_type not in {'Point','MultiPoint'}:
                    raise ValueError('La capa de llavors ha de contindre punts.')
                if spec is pipeline.get('parcels') and geo_type not in {'Polygon','MultiPolygon'}:
                    raise ValueError('La capa d’agrupació ha de contindre polígons.')
        except fiona.errors.FionaError as error:
            raise ValueError(f"No es pot llegir la capa {spec['layer']}: {error}") from error


def has_initial_plan(context: ProjectContext) -> bool:
    """Recognise legacy root calades in place, without inventing one for new data projects."""
    configured = (context.config.get('selection', {}).get('models') or context.config.get('run', {}).get('models')
                  or context.config['pipeline'].get('models'))
    return not context.data_only and bool(configured or project_outputs_exist(context))


def project_data_locked(context: ProjectContext) -> bool:
    """A saved plan, even one never executed, fixes the parent identity and all datasets."""
    return (has_initial_plan(context) or any((context.root / 'calades').glob('*.yaml')) or has_saved_results(context))


def _publish_config(context: ProjectContext) -> ProjectContext:
    path = context.layout.config_path
    tmp = path.with_name(f'.project-{uuid4().hex}.tmp')
    try:
        tmp.write_text(yaml.safe_dump(context.config, sort_keys=False, allow_unicode=True), encoding='utf-8')
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    return context


def save_project_fields(context: ProjectContext, payload: Mapping[str, Any], roots: tuple[Path, ...]) -> ProjectContext:
    """Edit only root data under the same exclusion used when registering a new calada."""
    with project_run_lock(context.root):
        current = ProjectContext.load(context.project_slug, projects_root=context.layout.projects_root)
        if project_data_locked(current):
            raise FileExistsError('La campanya és immutable perquè ja té eixides. Clona-la sense eixides per modificar-la.')
        if payload.get('slug', current.project_slug) != current.project_slug:
            raise ValueError('No es pot canviar l’identificador de la campanya.')
        if payload.get('base_sha256', current.config_sha256) != current.config_sha256:
            raise FileExistsError('Aquesta campanya ha canviat en una altra finestra. Torna a obrir-la.')
        config = deepcopy(current.config)
        _apply_project_fields(config, payload)
        config['plan_storage'] = 'named'
        draft = ProjectContext(current.layout, config)
        require_local_project(draft, roots)
        _check_vector_headers(draft)
        check_vectors(draft, (*roots, current.root), pin=True, previous=current)
        config['pipeline'] = draft.config['pipeline']
        same = imagery_identity(current) == imagery_identity(draft)
        if same:
            verify_plan_imagery(current, (*roots, current.root))
        for src in config['pipeline']['imagery']['sources']:
            if not same:
                src.pop('area_sources', None)
            if not same or 'vrt_fingerprints' not in src:
                src['vrt_fingerprints'] = [vrt_fingerprint(draft.resolve_input_path(f), (*roots, current.root)) for f in src['folders']]
        return _publish_config(ProjectContext(current.layout, config))


def inference_draft(context: ProjectContext, payload: Mapping[str, Any]) -> ProjectContext:
    """Apply plan-only controls to the saved datasets; requests cannot replace project fields."""
    fields = {'region','selection_mode','count','source_fids','selection_strategy','random_seed','stratify_by','source_filters',
              'context_size_m','max_context_width_px','max_context_height_px','proposal_models','models','vocabulary',
              'model_settings','device','prepare_only','visual_limit'}
    if not isinstance(payload, Mapping) or set(payload) - fields:
        raise ValueError('El pla només admet paràmetres d’eixida. Les fonts es trien a Campanyes.')
    config = deepcopy(context.config)
    config['pipeline']['imagery']['context_size_m'] = _number(payload,'context_size_m',minimum=1,
        default=float(config['pipeline']['imagery'].get('context_size_m',128)))
    _configure_context_limits(config,payload)
    _configure_selection(config,payload)
    _configure_models(config,payload)
    _configure_execution(config,payload)
    draft = ProjectContext(context.layout, config)
    RunSpec.from_config(draft.config)
    return draft


def save_inference_plan(context: ProjectContext, payload: Mapping[str, Any]) -> ProjectContext:
    """Persist a plan without changing its sources, identity or a completed result."""
    with project_run_lock(context.root):
        current = ProjectContext.load(context.project_slug, projects_root=context.layout.projects_root, calada_id=context.layout.calada_id)
        if current.data_only or (project_execution(current) or {}).get('state') in {'completed','prepared','reviewable','stale'}:
            raise FileExistsError('No es pot substituir aquesta eixida. Crea un pla nou.')
        return _publish_config(inference_draft(current,payload))


def clone_project(
    context: ProjectContext,
    projects_root: Path,
    payload: Mapping[str, Any],
    *, input_roots: tuple[Path, ...] | None = None,
) -> ProjectContext:
    """Clone project data references only, never an inference plan or its products."""
    slug = _text(payload, "slug")
    name = _text(payload, "name")
    description = _text(payload, "description", required=False)
    root = Path(projects_root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    destination = root / slug
    if destination.exists():
        raise FileExistsError(f"Project already exists: {slug}")
    staging_root = root / f".clone-{uuid4().hex}"
    try:
        imagery = context.pipeline_config["imagery"]
        selected_imagery = next(
            source
            for source in imagery["sources"]
            if source["name"] == imagery["source"]
        )
        cloned = initialize_project(
            slug,
            projects_root=staging_root,
            name=name,
            imagery_source=str(selected_imagery["type"]),
        )
        config = cloned.config
        config['plan_storage'] = 'named'
        config['raster_retention'] = context.config.get('raster_retention','crops')
        config['project'].update(name=name, description=description, team=project_roster(context))
        base = context.pipeline_config
        for key in ('source','imagery','parcels','buildings','spatial_context','input_metadata'):
            if key in base:
                config['pipeline'][key] = deepcopy(base[key])
        config['pipeline']['imagery']['context_size_m'] = 128
        # External inputs stay references. For an imported project's own data,
        # keep the clone independently usable even if the source is moved:
        # hard-link just the selected files, not a copy of the raster payloads.
        linked: set[Path] = set()
        def link_data(original: Path) -> None:
            if original in linked or not original.is_relative_to(context.layout.data_dir):
                return
            linked.add(original)
            target = cloned.resolve_path(original.relative_to(context.root))
            target.parent.mkdir(parents=True, exist_ok=True)
            if original.suffix.lower() == '.vrt':
                roots = (context.root, *input_roots) if input_roots is not None else None
                for dep in raster_dependencies(original, allowed_roots=roots):
                    if dep != original:
                        link_data(dep)
                tree, refs = vrt_sources(original)
                for element, dep in refs:
                    local = dep.is_relative_to(context.layout.data_dir)
                    element.text = os.path.relpath(dep, original.parent) if local else str(dep)
                    element.set('relativeToVRT', '1' if local else '0')
                target.write_bytes(ET.tostring(tree.getroot(), encoding='utf-8', xml_declaration=True))
            elif original.is_file():
                try:
                    os.link(original,target)
                except OSError as error:
                    raise ValueError(f'No es pot enllaçar {original.name} al clon en aquest disc. Obri una campanya amb les fonts externes.') from error

        def shared(value: str) -> str:
            original = context.resolve_input_path(value)
            if original.is_relative_to(context.layout.data_dir) and original.is_file():
                # Do not detach a live SQLite dataset from its WAL.
                if Path(str(original)+'-wal').exists():
                    return str(original)
                if original.suffix.lower() == '.vrt':
                    roots = (context.root, *input_roots) if input_roots is not None else None
                    if any(not f.is_relative_to(context.layout.data_dir) for f in raster_dependencies(original, allowed_roots=roots)):
                        # Mixed internal/external graphs must retain their original base.
                        return str(original)
                link_data(original)
                if original.suffix.lower() == '.shp':
                    for part in original.parent.glob(original.stem+'.*'):
                        if part.is_file() and not part.is_symlink():
                            link_data(part)
                return original.relative_to(context.root).as_posix()
            return str(original) if original.is_relative_to(context.root) and original.exists() else value

        for section in (config['pipeline']['source'], config['pipeline']['imagery'], config['pipeline'].get('parcels', {}),
                        config['pipeline'].get('spatial_context', {}).get('source', {})):
            if section.get('path'):
                section['path'] = shared(section['path'])
        for item in config['pipeline']['imagery']['sources']:
            if 'folders' in item:
                item['folders'] = [shared(f) for f in item['folders']]
                if 'vrt_fingerprints' in item and any(not Path(f).is_absolute() and not f.startswith('repository://') for f in item['folders']):
                    # Check original pins before accepting rewritten descriptors.
                    verify_plan_imagery(context, (context.root, *input_roots) if input_roots is not None else None)
                    item['vrt_fingerprints'] = [vrt_fingerprint(cloned.resolve_input_path(f),
                        (cloned.root, context.root, *input_roots) if input_roots is not None else None) for f in item['folders']]
            if 'catalog_path' in item:
                item['catalog_path'] = 'sandbox/cache/imagery-index.sqlite'
        config['review'] = deepcopy(context.config.get('review', config['review']))
        validated = ProjectContext(cloned.layout, config)
        with validated.layout.config_path.open("w", encoding="utf-8") as stream:
            yaml.safe_dump(config, stream, sort_keys=False, allow_unicode=True)
        if crew := project_crew(context):
            save_crew(validated, CampaignCrew.create([person.document() for person in crew.members if person.active]))
        os.replace(validated.root, destination)
    finally:
        shutil.rmtree(staging_root, ignore_errors=True)
    return ProjectContext.load(slug, projects_root=root)


def preview_project(
    context: ProjectContext,
    payload: Mapping[str, Any],
) -> ProjectContext:
    """Validate a web draft against one project without writing it."""
    payload_slug = _text(payload, "slug", required=False)
    if payload_slug and payload_slug != context.project_slug:
        raise ValueError("Project slug cannot be changed")
    config = deepcopy(context.config)
    _apply_project_payload(config, payload)
    if context.layout.calada_id != 'inicial':
        config['project'] = deepcopy(context.config['project'])
    draft = ProjectContext(context.layout, config)
    require_same_imagery(context, draft)
    return draft


def preflight_new_project_draft(
    projects_root: Path,
    payload: Mapping[str, Any],
    allowed_input_roots: tuple[Path, ...] | None = None,
) -> dict[str, Any]:
    """Preflight a new web project in disposable managed storage."""
    slug = _text(payload, "slug")
    name = _text(payload, "name")
    root = Path(projects_root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    if (root / slug).exists():
        raise FileExistsError(f"Project already exists: {slug}")
    staging_root = root / f".preview-{uuid4().hex}"
    try:
        context = initialize_project(
            slug,
            projects_root=staging_root,
            name=name,
            imagery_source=str(payload.get("imagery_type", "wms")),
        )
        config = context.config
        _apply_project_payload(config, payload)
        draft = ProjectContext(ProjectLayout(root, slug), config)
        return preflight_project(draft, RunSpec.from_config(draft.config), allowed_input_roots)
    finally:
        shutil.rmtree(staging_root, ignore_errors=True)


def delete_project(projects_root: Path, slug: str) -> None:
    """Delete one managed project directory after validating its boundary."""
    layout = ProjectLayout(projects_root, slug)
    if not layout.root.exists() or not layout.config_path.is_file():
        raise FileNotFoundError(f"Project not found: {slug}")
    if layout.root.is_symlink():
        raise ValueError("Refusing to delete a symlinked project directory")
    tombstone = layout.projects_root / f".delete-{uuid4().hex}"
    with project_run_lock(layout.root):
        context = ProjectContext.load(slug, projects_root=projects_root)
        if project_data_locked(context):
            raise FileExistsError('Aquesta campanya conté eixides o resultats. No es pot eliminar des de Salabret.')
        os.replace(layout.root, tombstone)
    shutil.rmtree(tombstone)

__all__ = [
    "clone_project",
    "create_project",
    "delete_project",
    "has_initial_plan",
    "has_saved_results",
    "inference_draft",
    "list_project_descriptors",
    "model_catalog_descriptors",
    "preflight_new_project_draft",
    "preflight_project",
    "preview_project",
    "project_data_locked",
    "project_descriptor",
    "project_execution",
    "project_outputs_exist",
    "save_inference_plan",
    "save_project_fields",
]
