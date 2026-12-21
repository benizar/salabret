"""Verify historical windows against current inputs, independently of TIFF encoding and caches."""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
import re
import json
from tempfile import TemporaryDirectory
from typing import Any

import yaml

from ..input_receipts import check_vectors
from ..project import ProjectContext
from ..shared_imagery import imagery_identity, verify_plan_imagery
from .grid import RasterGrid
from .local import LocalImagerySource
from .materialize import pixel_digest


def _samples(context: ProjectContext) -> list[dict[str, Any]]:
    path = context.configured_path('output_dir') / 'run.yaml'
    if not path.is_file():
        return []
    if path.resolve() != path:
        raise ValueError('Ruta del manifest de calada no vàlida.')
    with path.open(encoding='utf-8') as stream:
        data = yaml.safe_load(stream)
    if not isinstance(data, dict) or not isinstance(data.get('samples', []), list):
        raise ValueError('Manifest de finestres no vàlid.')
    retries = data.get('roi_retry', {})
    if not isinstance(retries, dict) or not isinstance(retries.get('windows', []), list):
        raise ValueError('Manifest de finestres de repesca no vàlid.')
    return [*data.get('samples', []), *retries.get('windows', [])]


def recorded_cache_files(plans: Iterable[ProjectContext]) -> set[Path]:
    """Omit only recorded regenerable TIFFs under that plan's own sandbox cache."""
    result: set[Path] = set()
    for plan in plans:
        cache = plan.configured_path('cache_dir')
        if not cache.is_relative_to(plan.layout.sandbox_dir):
            continue
        if plan.config.get('raster_retention') == 'receipts':
            continue  # This policy already uses a temporary working directory.
        for sample in _samples(plan):
            receipt = sample.get('imagery', {})
            if not receipt.get('pixels_sha256_v1'):
                continue  # Historical cache without a pixel receipt must travel intact.
            if not re.fullmatch(r'[\w.-]+', sample['sample_id']) or sample['sample_id'] in ('.','..'):
                raise ValueError('Identificador de finestra no vàlid.')
            directory = cache / sample['sample_id']
            path = plan.resolve_path(sample['context_path'])
            if path != directory / 'context.tif':
                raise ValueError('El retall registrat no correspon a la memòria cau del pla.')
            result.add(path)
            for name in receipt.get('derived_chips', []):
                chip = plan.resolve_path(name)
                if chip.parent.parent.parent != directory or chip.parent.parent.name != 'crops' or chip.suffix.lower() != '.tif':
                    raise ValueError('Xip registrat fora de la seua finestra.')
                result.add(chip)
    return result


def compare_previous_windows(context: ProjectContext, samples: list[dict[str, Any]]) -> int:
    """Reject different pixels for an identical grid/edition/resampling in a sibling calada."""
    from ..calades import project_calades

    def identity(plan: ProjectContext) -> tuple | None:
        value = imagery_identity(plan)
        if value is None: return None
        imagery = plan.config['pipeline']['imagery']
        source = next(s for s in imagery['sources'] if s['name'] == imagery['source'])
        return (*value, source.get('resampling','bilinear'))

    def signatures(rows: list[dict[str, Any]]):
        for sample in rows:
            receipt = sample.get('imagery', {})
            if digest := receipt.get('pixels_sha256_v1'):
                yield json.dumps(receipt['grid'],sort_keys=True), digest, sample['sample_id']

    edition = identity(context)
    current = {key:sha for key,sha,_ in signatures(samples)}
    if not current or edition is None:
        return 0  # An unbound legacy source does not identify a shared VRT edition.
    base = ProjectContext.load(context.project_slug, projects_root=context.layout.projects_root)
    matched = set()
    for sibling in project_calades(base):
        if sibling.layout.calada_id == context.layout.calada_id or identity(sibling) != edition: continue
        for key, digest, sample_id in signatures(_samples(sibling)):
            if key not in current: continue
            if current[key] != digest:
                raise ValueError(f'Píxels diferents per a la mateixa finestra: {sibling.layout.calada_id} / {sample_id}.')
            matched.add(key)
    return len(matched)


def verify_inputs(context: ProjectContext, roots: tuple[Path, ...] | None = None, *,
                  checked: dict[Path, str] | None = None) -> dict[str, Any]:
    """Replay recorded local windows using configured inputs only; never run inference or update a receipt."""
    vectors = check_vectors(context, roots, checked=checked)
    verify_plan_imagery(context, roots)
    samples = _samples(context)
    recorded = [s for s in samples if s.get('imagery', {}).get('pixels_sha256_v1')]
    inventories = [(Path(f).name,fp) for s in context.config['pipeline']['imagery']['sources']
                   for f,fp in zip(s.get('folders', []),s.get('vrt_fingerprints', []))]
    result = {'vectors':len(vectors), 'windows':0, 'unrecorded':len(samples)-len(recorded), 'inventories':len(inventories),
              'digests':[{'file':p.name,'kind':'vector','sha256':sha} for p,sha in vectors.items()] +
                        [{'file':p,'kind':'vrt','sha256':fp['vrt_sha256'],'inventory_sha256':fp['inventory_sha256']} for p,fp in inventories]}
    if not recorded:
        return result
    pipeline = context.config['pipeline']
    imagery = pipeline['imagery']
    source = next((s for s in imagery['sources'] if s['name'] == imagery['source']), {})
    if source.get('type') != 'geotiff_collection':
        raise ValueError('La verificació de píxels necessita la font local de la calada.')
    files = [context.resolve_input_path(f) for f in source['folders']]
    if roots is not None:
        from .dependencies import raster_dependencies
        for file in files:
            if file.suffix.lower() != '.vrt' or not file.is_file():
                raise ValueError('La verificació web necessita un mosaic VRT local.')
            raster_dependencies(file, allowed_roots=roots)
    with TemporaryDirectory(prefix='salabret-verify-') as tmp:
        raster = LocalImagerySource(source['name'], files, Path(tmp)/'index.sqlite', resampling=source.get('resampling','bilinear'))
        raster.begin_batch(roots)
        for sample in recorded:
            receipt = sample['imagery']
            grid = RasterGrid.from_bounds(tuple(sample['context_bounds']), crs=imagery['crs'], resolution=float(imagery['resolution_m']))
            if grid.to_dict() != receipt.get('grid') or grid.width > 4096 or grid.height > 4096:
                raise ValueError('Graella de verificació no vàlida o superior a 4096 px per costat.')
            read = raster.read(grid)
            if pixel_digest(grid, read.data, read.valid_mask) != receipt['pixels_sha256_v1']:
                raise ValueError(f"El SHA-256 dels píxels no coincideix: {sample['sample_id']}.")
            result['windows'] += 1
    return result
