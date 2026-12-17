"""Read-only queries for the plan's seed selection panel."""

from collections.abc import Mapping, Sequence
from pathlib import Path

from fiona.errors import FionaError
from pyproj.exceptions import ProjError

from salabret_pipeline.prep.seeds import iter_seed_candidates
from salabret_pipeline.project import ProjectContext
from salabret_pipeline.region import SelectionRegion
from .local_inputs import approved_seed_source


def eligible_count(context: ProjectContext, payload: Mapping[str, object], roots: Sequence[Path]) -> int:
    """Count candidates after region and attributes, before quota, FIDs or sampling."""
    if set(payload) - {'region', 'source_filters'}:
        raise ValueError('El recompte només admet la regió i els filtres.')
    filters = payload.get('source_filters', {})
    if not isinstance(filters, Mapping):
        raise ValueError('Els filtres han de ser un objecte JSON.')
    region = SelectionRegion.from_config(payload.get('region'))
    path = approved_seed_source(context, roots)
    pipeline = context.config['pipeline']
    source = pipeline['source']
    try:
        eligible = iter_seed_candidates(
            path,
            source['layer'],
            source_crs=source['crs'],
            target_crs=pipeline['imagery']['crs'],
            attribute_filters=filters,
            region=region,
        )
        return sum(1 for _ in eligible)
    except (FionaError, OSError, ProjError) as error:
        raise ValueError(f'No es pot comptar la capa de llavors: {error}') from error
