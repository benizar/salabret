"""Named production runs under a single project; no relocation of existing results."""

from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path
from typing import Iterator
from uuid import uuid4
import os

import yaml

from .project import ProjectContext, ProjectLayout
from .shared_imagery import imagery_identity, require_same_imagery


@contextmanager
def project_run_lock(root: Path) -> Iterator[None]:
    """Exclude overlapping production runs, including separate CLI/web processes."""
    import fcntl

    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise FileExistsError('Aquest projecte ja té una calada en curs.') from exc
        yield
    finally:
        os.close(fd)


def project_calades(initial: ProjectContext) -> Iterator[ProjectContext]:
    """Enumerate stored configurations only, never sandbox tests or arbitrary directories."""
    yield initial
    directory = initial.root / 'calades'
    if directory.is_symlink():
        raise ValueError('El directori de calades no pot ser un enllaç.')
    for path in sorted(directory.glob('*.yaml')):
        if not path.name.startswith('.') and path.stem != 'inicial':
            yield ProjectContext.load(initial.project_slug, projects_root=initial.layout.projects_root, calada_id=path.stem)


def calada_layout(source: ProjectContext, key: str, name: str, *, draft: ProjectContext | None = None) -> ProjectContext:
    """Resolve an independent plan in memory for preflight as well as publication."""
    layout = ProjectLayout(source.layout.projects_root, source.project_slug, key)
    if key == 'inicial' or not isinstance(name, str) or not 1 <= len(name.strip()) <= 120:
        raise ValueError('Cal una calada nova amb un nom de fins a 120 caràcters.')
    parent = ProjectContext.load(layout.slug, projects_root=layout.projects_root)
    config = deepcopy((draft or source).config)
    config['project'] = parent.config['project']
    if 'raster_retention' in parent.config:
        config['raster_retention'] = parent.config['raster_retention']
    config['calada'] = {'id': key, 'name': name.strip()}
    # A previous plan can seed parameters, not a second dataset. Older named
    # plans remain readable with their recorded inputs; new ones use the owner.
    crop_size = config['pipeline']['imagery']['context_size_m']
    for field in ('source','imagery','parcels','buildings','spatial_context','input_metadata'):
        if field in parent.config['pipeline']:
            config['pipeline'][field] = deepcopy(parent.config['pipeline'][field])
        else:
            config['pipeline'].pop(field, None)
    config['pipeline']['imagery']['context_size_m'] = crop_size
    if imagery_identity(parent) is not None:
        require_same_imagery(parent, source)
        config['calada']['imagery_binding'] = 'project'
    config.setdefault('run', {}).pop('operator', None)
    config['run']['operators'] = []
    config['paths'].update(output_dir=f'dist/calades/{key}', cache_dir=f'sandbox/calades/{key}/cache')
    for imagery in config['pipeline']['imagery'].get('sources', []):
        if imagery.get('catalog_path'):
            imagery['catalog_path'] = f'sandbox/calades/{key}/imagery-index.sqlite'
    result = ProjectContext(layout, config)
    # A legacy hand-edited output path must not already claim this namespace.
    if parent.configured_path('output_dir').is_relative_to(result.configured_path('output_dir')):
        raise FileExistsError('Aquest directori ja correspon a la calada inicial.')
    return result


def new_calada(source: ProjectContext, key: str, name: str, *, draft: ProjectContext | None = None) -> ProjectContext:
    """Publish only YAML. Inputs stay project-relative; artifacts are private to the run."""
    result = calada_layout(source, key, name, draft=draft)
    layout = result.layout
    path = layout.config_path
    with project_run_lock(layout.root):
        fresh = ProjectContext.load(source.project_slug, projects_root=layout.projects_root, calada_id=source.layout.calada_id)
        if fresh.config_sha256 != source.config_sha256:
            raise FileExistsError('Han canviat les dades o el pla d’origen. Torna a obrir el projecte.')
        if path.exists() or result.configured_path('output_dir').exists():
            raise FileExistsError(f'La calada {key} ja existeix.')
        path.parent.mkdir(exist_ok=True)
        temporary = path.with_name(f'.calada-{uuid4().hex}.tmp')
        try:
            temporary.write_text(yaml.safe_dump(result.config, allow_unicode=True, sort_keys=False), encoding='utf-8')
            os.link(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
    return result
