"""Local input contract for the interactive calada, including imported jobs."""

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from salabret_pipeline.project import ProjectContext, REPOSITORY_ROOT


def _approved_file(value: object, formats: set[str], label: str, project: Path, allowed: Sequence[Path]) -> Path:
    text = str(value or '')
    if text.startswith('repository://'):
        path = REPOSITORY_ROOT / text.removeprefix('repository://')
    else:
        path = project / text
    resolved = path.resolve()
    if (not text or '://' in text.removeprefix('repository://') or text.startswith(('/vsi', '//'))
            or resolved.suffix.lower() not in formats or not any(resolved.is_relative_to(root) for root in allowed)):
        raise ValueError(f'{label}: selecciona un fitxer local dins de les carpetes permeses.')
    return resolved


def approved_seed_source(context: ProjectContext, roots: Sequence[Path]) -> Path:
    """Resolve only the configured vector source for a read-only selection query."""
    if context.root.is_symlink():
        raise ValueError('El projecte no pot ser un enllaç.')
    return _approved_file(context.config['pipeline']['source']['path'], {'.gpkg','.geojson'},
                          'Llavors', context.root, (*roots,context.root))


def require_local_inputs(payload: Mapping[str, Any], project: Path, roots: Sequence[Path], *,
                         allow_project: bool = True) -> None:
    """Reject nonlocal spatial sources before opening data or launching a job."""
    allowed = (*roots, project.resolve()) if allow_project else roots

    def file(value: object, formats: set[str], label: str) -> Path:
        return _approved_file(value, formats, label, project, allowed)

    vectors = {'.gpkg', '.geojson'}
    file(payload.get('source_path'), vectors, 'Llavors')
    rasters = payload.get('imagery_folders')
    if isinstance(rasters, str):
        rasters = rasters.splitlines()
    if payload.get('imagery_type') != 'geotiff_collection' or not isinstance(rasters, list) or not rasters:
        raise ValueError('Carrega un mosaic VRT local de Pantena per a la calada.')
    for value in rasters:
        file(value, {'.vrt'}, 'Ortofoto')
    role = payload.get('context_source_type', 'disabled')
    if (role not in {'disabled', 'local', 'extent_local'} or payload.get('building_source', 'disabled') != 'disabled'
            or payload.get('parcel_source', 'disabled') not in {'disabled', 'local'} or payload.get('preserve_legacy_context')):
        raise ValueError('L’entorn de la calada ha de ser local. Substitueix o lleva la font anterior.')
    if role != 'disabled':
        file(payload.get('context_path'), vectors, 'Context')
    if payload.get('parcel_source') == 'local':
        file(payload.get('parcel_path'), vectors, 'Parcel·les')


def require_local_project(context: ProjectContext, roots: Sequence[Path], *, allow_project: bool = True) -> None:
    """Check saved configuration too: opening an old result never authorizes remote acquisition."""
    pipeline = context.pipeline_config
    imagery = pipeline['imagery']
    selected = next((s for s in imagery.get('sources', []) if s.get('name') == imagery.get('source')), {})
    if any(s.get('type') != 'geotiff_collection' for s in imagery.get('sources', [])):
        raise ValueError('La configuració conté imatgeria remota. Tria el VRT local i desa una variant.')
    spatial = pipeline.get('spatial_context', {})
    parcels = pipeline.get('parcels', {})
    src = spatial.get('source', {}) if spatial.get('enabled') else {}
    require_local_inputs({
        'source_path': pipeline['source'].get('path'), 'imagery_type': selected.get('type'),
        'imagery_folders': selected.get('folders'), 'context_source_type': src.get('type', 'disabled'),
        'context_path': src.get('path'), 'building_source': 'remote' if pipeline.get('buildings', {}).get('enabled') else 'disabled',
        'parcel_source': ('local' if parcels.get('path') and not parcels.get('service_url') else 'remote') if parcels.get('enabled') else 'disabled',
        'parcel_path': parcels.get('path'),
    }, context.root, roots, allow_project=allow_project)
