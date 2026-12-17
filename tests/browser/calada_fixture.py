"""Serve the real workbench with a disposable point layer and a local RGB VRT."""

from __future__ import annotations

import tempfile
import json
from io import BytesIO
from pathlib import Path

import fiona
import numpy as np
import rasterio
import uvicorn
import yaml
from fastapi import Request, Response
from PIL import Image
from salabret_pipeline.calades import new_calada
from salabret_review import GeoPackageReviewRepository, ReviewService
from rasterio.shutil import copy as raster_copy
from rasterio.transform import from_origin

from salabret_web.app import create_web_app
from salabret_web.config import DraftPreset, InputRoot, ReferenceMap, WebConfig
from salabret_web.projects import create_project


def fixture(root: Path) -> WebConfig:
    """Make everything under a fresh directory; never refer to a host project."""
    data = root / 'inputs'
    data.mkdir()
    seeds = data / 'punts.gpkg'
    with fiona.open(seeds, 'w', driver='GPKG', layer='punts', crs='EPSG:25831',
                    schema={'geometry': 'Point', 'properties': {'code': 'int'}}) as dst:
        dst.write({'geometry': {'type': 'Point', 'coordinates': (350000, 4550000)},
                   'properties': {'code': 1}})
    tile, mosaic = data / 'peça.tif', data / 'ortofoto.vrt'
    with rasterio.open(tile, 'w', driver='GTiff', width=256, height=256, count=3,
                       dtype='uint8', crs='EPSG:25831', transform=from_origin(349872, 4550128, 1, 1)) as dst:
        dst.write(np.full((3, 256, 256), 80, dtype='uint8'))
    raster_copy(tile, mosaic, driver='VRT')
    with fiona.open(data / 'unitats.gpkg', 'w', driver='GPKG', layer='context_units', crs='EPSG:25831',
                    schema={'geometry':'Polygon','properties':{'parcel_ref':'str'}}) as dst:
        dst.write({'geometry': {'type':'Polygon', 'coordinates':[[(349995,4549995),(350005,4549995),
                   (350005,4550005),(349995,4550005),(349995,4549995)]]}, 'properties':{'parcel_ref':'A'}})
    (data / 'PANTENA.json').write_text(json.dumps({'format':'pantena-package', 'id':'pilot-rgb',
        'provider':'Prova', 'license':'CC0', 'attribution':'Pilot de prova',
        'products':[{'path':mosaic.name, 'year':2024}, {'path':'unitats.gpkg','layer':'context_units','feature_count':1}]}), encoding='utf-8')
    projects = root / 'projects'
    initial = create_project(projects, {
        'slug': 'calada-local', 'name': 'Calada de prova', 'source_path': str(seeds),
        'source_layer': 'punts', 'source_crs': 'EPSG:25831', 'selection_mode': 'all',
        'imagery_type': 'geotiff_collection', 'imagery_folders': [str(mosaic)],
        'imagery_name': 'orto-local', 'imagery_provider': 'Prova', 'imagery_product': 'RGB',
        'imagery_year': 2024, 'imagery_crs': 'EPSG:25831', 'resolution_m': 1,
        'imagery_attribution': 'Prova', 'imagery_license': 'CC0', 'context_size_m': 128,
        'building_source': 'disabled', 'parcel_source': 'disabled', 'proposal_model': 'solarseg',
        'prepare_only': True, 'device': 'cpu', 'visual_limit': 1,
    })
    # Recorded synthetic completion for navigation tests; no model download.
    complete = new_calada(initial, 'resultat-fixture', 'Resultat sintètic')
    complete.config['run']['prepare_only'] = False
    complete.layout.config_path.write_text(yaml.safe_dump(complete.config))
    out = complete.configured_path('output_dir')
    ReviewService(GeoPackageReviewRepository(out/'review.gpkg')).create_collection('Màscares', collection_id='masks', working_crs='EPSG:25831')
    (out/'run.yaml').write_text(yaml.safe_dump({'run':{'completed_at':'2026-12-01T10:00:00Z','prepare_only':False,
        'models_requested':['solarseg'], 'project_config_sha256':complete.config_sha256}, 'models':{'solarseg':{'status':'ok'}},
        'segmenter':{'status':'skipped','reason':'no detector candidates'}}))
    return WebConfig(host='0.0.0.0', port=8000, projects_root=projects, review_roots=(projects,),
                     jobs_database=root / 'jobs.sqlite', logs_dir=root / 'logs', max_parallel_runs=1,
                     input_roots=(InputRoot('pilot', 'Dades del pilot', data),),
                     reference_maps=(ReferenceMap('WMS de prova', 'http://web:8000/reference-wms', 'ok', 'Cartografia de prova'),
                                     ReferenceMap('WMS no disponible', 'http://web:8000/reference-wms', 'absent', 'Prova')),
                     startup_drafts=(DraftPreset.from_mapping({
                         'root_id': 'pilot', 'name': 'Pilot precarregat', 'slug': 'calada-local',
                         'description': 'Una llavor i una imatge local per provar la calada.',
                         'origin': 'Dades del pilot', 'seeds': 'punts.gpkg', 'seed_layer': 'punts',
                         'vrt': 'ortofoto.vrt', 'context': 'unitats.gpkg', 'context_layer': 'context_units',
                          'proposal_model': 'solarseg', 'prepare_only': True,
                          'vocabulary_preset': 'photovoltaic',
                     }),),
                     resource_catalogs=tuple((kind, root / f'{kind}.yaml') for kind in
                                             ('seed_sources', 'imagery_sources', 'context_sources')))


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='salabret-calada-') as directory:
        config = fixture(Path(directory))
        app = create_web_app(config)

        @app.get('/reference-wms')
        def reference_wms(request: Request) -> Response:
            """Use a deterministic GetMap response without contacting any external service."""
            q = request.query_params
            if not (q.get('REQUEST') == 'GetMap' and q.get('VERSION') == '1.1.1' and q.get('LAYERS') == 'ok'
                    and q.get('WIDTH') == '768' and q.get('HEIGHT') == '384'
                    and q.get('SRS') == 'EPSG:25831' and len(q.get('BBOX', '').split(',')) == 4):
                return Response(status_code=400)
            buffer = BytesIO()
            Image.new('RGB', (768, 384), (87, 136, 91)).save(buffer, format='PNG')
            return Response(buffer.getvalue(), media_type='image/png')

        uvicorn.run(app, host=config.host, port=config.port)
