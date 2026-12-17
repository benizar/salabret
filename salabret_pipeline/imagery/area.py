"""Lossless, coverage-limited copies of local, north-up tiled RGB VRTs."""

from __future__ import annotations

from collections.abc import Iterable
import hashlib
import math
from pathlib import Path
from typing import Any
import xml.etree.ElementTree as ET

import rasterio
from shapely import STRtree
from shapely.geometry import box

from .dependencies import raster_dependencies, vrt_sources
from ..config import validate_seed_priority
from ..model_catalog import model_definition, normalize_crop_profiles
from ..prep.seeds import load_seed_candidates, select_seeds
from ..prep.windows import effective_context_size, local_context_windows
from ..project import ProjectContext, RunSpec


def plan_windows(context: ProjectContext, spec: RunSpec, roots: tuple[Path, ...] | None
                 ) -> tuple[list[Path], str, float, list[tuple[float, float, float, float]]]:
    """Use the effective run selection, regular-chip minima and parcel grouping."""
    def approved(value: str) -> Path:
        path = context.resolve_input_path(value)
        if roots is not None and not any(path.is_relative_to(r.resolve()) for r in roots):
            raise ValueError(f'External input is outside storage.input_roots: {value}')
        return path

    config = context.pipeline_config
    imagery, source = config['imagery'], config['source']
    sources = imagery.get('sources', [])
    if (len(sources) != 1 or sources[0].get('name') != imagery.get('source') or sources[0].get('type') != 'geotiff_collection'
            or config.get('buildings', {}).get('enabled') or config.get('spatial_context', {}).get('enabled') and
            config['spatial_context'].get('source', {}).get('type') != 'local'):
        raise ValueError('La còpia de zona necessita una font VRT local i context local en tots els plans.')
    paths = [approved(v) for v in sources[0].get('folders', [])]
    if not paths or any(p.suffix.lower() != '.vrt' or p.is_relative_to(context.root) for p in paths):
        raise ValueError('La còpia de zona necessita un mosaic VRT extern. Per a imatgeria ja interna, tria la còpia completa.')
    parcels = {**config.get('parcels', {}), **config.get('context_limits', {})}
    if parcels.get('enabled'):
        if not parcels.get('path') or parcels.get('service_url'):
            raise ValueError('La còpia de zona necessita una font parcel·lària local.')
        parcels['path'] = str(approved(parcels['path']))
    models = [m for m in spec.model_names if model_definition(m).kind == 'specialized']
    imagery['context_size_m'] = effective_context_size(float(imagery['context_size_m']), normalize_crop_profiles(config, models))
    priority = validate_seed_priority(config.get('seed_priority', {}))
    seeds = select_seeds(load_seed_candidates(approved(source['path']), source['layer'], source_crs=source['crs'],
        target_crs=imagery['crs'], stratify_by=spec.stratify_by, attribute_filters=dict(spec.source_filters), region=spec.region,
        reliability_attribute=priority['reliability_attribute'] if priority['strategy'] == 'seed_distance' else None),
        count=spec.count, source_fids=spec.source_fids, strategy=spec.selection_strategy, random_seed=spec.random_seed,
        stratify_by=spec.stratify_by)
    if not seeds:
        raise ValueError('La selecció del pla no conté llavors. No es pot delimitar la còpia de zona.')
    return paths, imagery['crs'], float(imagery['resolution_m']), [b for b,_ in local_context_windows(seeds, imagery, parcels)]


def subset_vrt(path: Path, regions: Iterable[tuple[str, float, tuple[float, ...]]], roots: tuple[Path, ...] | None
               ) -> tuple[ET.ElementTree, list[tuple[ET.Element, Path]], dict[str, Any]]:
    """Keep whole source tiles in the same order/grid in every band, including alpha."""
    raster_dependencies(path, allowed_roots=roots)
    tree, all_sources = vrt_sources(path)
    root = tree.getroot()
    by_node = dict(all_sources)
    windows = []
    with rasterio.Env(GDAL_VRT_ENABLE_PYTHON='NO', GDAL_PAM_ENABLED='NO', GDAL_DISABLE_READDIR_ON_OPEN='EMPTY_DIR'), rasterio.open(path, driver='VRT') as ds:
        if ds.transform.b or ds.transform.d or ds.transform.a <= 0 or ds.transform.e >= 0:
            raise ValueError('La còpia de zona necessita una graella orientada al nord.')
        for crs, resolution, bounds in regions:
            if ds.crs != rasterio.crs.CRS.from_user_input(crs) or not all(abs(r-resolution) < 1e-8 for r in ds.res):
                raise ValueError('La còpia de zona necessita el CRS i la resolució nativa del mosaic.')
            if len(bounds) != 4 or not all(math.isfinite(v) for v in bounds) or bounds[2] <= bounds[0] or bounds[3] <= bounds[1]:
                raise ValueError('Finestra de calada no vàlida per a una còpia de zona.')
            w = ds.window(*bounds)
            # Keep neighbours needed by the local nearest/bilinear/cubic kernels.
            windows.append(box(w.col_off-4,w.row_off-4,w.col_off+w.width+4,w.row_off+w.height+4))
    lookup = STRtree(windows)
    kept = []
    seen = set()
    intersects: dict[tuple[float, ...], bool] = {}
    for band in root.findall('VRTRasterBand'):
        for child in list(band):
            ref = child.find('SourceFilename')
            if child.tag not in ('SimpleSource','ComplexSource'):
                continue
            rect = child.find('DstRect')
            if ref not in by_node or rect is None or by_node[ref].suffix.lower() == '.vrt':
                raise ValueError('Aquest VRT no declara les peces directes i les seues finestres. Tria una còpia vinculada o completa.')
            try:
                dest = tuple(float(rect.attrib[k]) for k in ('xOff','yOff','xSize','ySize'))
            except (KeyError, ValueError) as error:
                raise ValueError('Finestra de peça no vàlida al mosaic.') from error
            x, y, w, h = dest
            if not all(map(math.isfinite, dest)) or w <= 0 or h <= 0:
                raise ValueError('Finestra de peça no vàlida al mosaic.')
            seen.add(ref)
            if dest not in intersects:
                intersects[dest] = bool(len(lookup.query(box(x,y,x+w,y+h))))
            if intersects[dest]:
                kept.append((ref, by_node[ref]))
            else:
                band.remove(child)
    if seen != set(by_node) or not kept:
        raise ValueError('VRT no compatible o sense cobertura per a la còpia de zona.')
    files = {f for _,f in kept}; original = {f for _,f in all_sources}
    if len(kept) != len(all_sources) and not any(b.findtext('ColorInterp') == 'Alpha' for b in root.findall('VRTRasterBand')):
        raise ValueError('Cal una banda alfa per distingir la cobertura que queda fora del paquet de zona.')
    return tree, kept, {'tiles':len(files), 'source_tiles':len(original), 'tile_bytes':sum(f.stat().st_size for f in files),
                        'source_vrt_sha256':hashlib.sha256(path.read_bytes()).hexdigest()}


def include_recorded_windows(context: ProjectContext, records: Iterable[dict[str, Any]], regions: dict[Path, set]) -> None:
    """Include historical crop extents (e.g. a test count override), never open paths from a result."""
    for record in records:
        img = record.get('imagery', {})
        for sample in record.get('samples', []):
            bounds = sample.get('context_bounds')
            if not bounds:
                continue
            for entry in sample.get('imagery', {}).get('contributors', []):
                path = context.resolve_input_path(entry.get('asset', ''))
                if path not in regions or not img.get('crs') or not img.get('resolution_m'):
                    raise ValueError('Un resultat antic usa una altra font. No es pot garantir la seua cobertura al paquet de zona.')
                regions[path].add((img['crs'], float(img['resolution_m']), tuple(float(v) for v in bounds)))
