"""Read-only initial draft selection. Never substitute inputs in a saved project."""

from __future__ import annotations

from collections.abc import Sequence
import logging
from typing import Any

from .config import DraftPreset
from .spatial import SpatialBrowser


def initial_draft(browser: SpatialBrowser, presets: Sequence[DraftPreset]) -> dict[str, Any] | None:
    """Return the first complete, locally inspectable preset; never mix sources."""
    for index, preset in enumerate(presets):
        try:
            def vector(path: str, layer_name: str, *, seeds: bool) -> dict[str, Any]:
                result = browser.inspect(root_id=preset.root_id, relative_path=path)
                layer = next((v for v in result['layers'] if v['name'] == layer_name), None)
                if not layer or not layer['crs'] or (seeds and
                        str(layer['geometry']).removeprefix('3D ') not in {'Point', 'MultiPoint'}):
                    raise ValueError(f'Missing or incompatible layer: {layer_name}')
                return {**result, 'layer': layer_name}

            points = vector(preset.seeds, preset.seed_layer, seeds=True)
            context = vector(preset.context, preset.context_layer, seeds=False) if preset.context else None
            image = browser.inspect(root_id=preset.root_id, relative_path=preset.vrt, kind='raster')
            raster = image['raster']
            if raster['bands'] < 3 or not raster['resolution_m'] or raster['resolution_m'] <= 0:
                raise ValueError('Expected an RGB mosaic on a projected metric grid')
            provenance = {**preset.edition, **(image.get('pantena') or {})}
            edition = {k: provenance.get(k) for k in ('provider', 'year', 'attribution', 'license')}
            if not all(edition.values()):
                raise ValueError('Missing imagery edition or attribution')
            return {'name': preset.name, 'slug': preset.slug, 'description': preset.description,
                    'origin': preset.origin, 'fallback': index != 0,
                    'seeds': points, 'imagery': image, 'edition': edition, 'context': context,
                    'count': preset.count, 'proposal_model': preset.proposal_model,
                    'prepare_only': preset.prepare_only, 'vocabulary': preset.vocabulary}
        except (KeyError, ValueError, OSError) as exc:
            logging.getLogger(__name__).debug('Startup draft %s unavailable: %s', preset.slug, exc)
    return None
