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
from salabret_pipeline.gis_outputs.metadata import write_run_metadata
from salabret_review import GeoPackageReviewRepository, ImportItem, ReviewService
from rasterio.shutil import copy as raster_copy
from rasterio.transform import from_origin
from shapely.geometry import Polygon, box

from salabret_web.app import create_web_app
from salabret_web.config import DraftPreset, InputRoot, ReferenceMap, WebConfig
from salabret_web.projects import create_project


def fixture(root: Path) -> WebConfig:
    """Make everything under a fresh directory; never refer to a host project."""
    data = root / 'inputs'
    data.mkdir()
    seeds = data / 'punts.gpkg'
    with fiona.open(seeds, 'w', driver='GPKG', layer='punts_auxiliars', crs='EPSG:25831',
                    schema={'geometry': 'Point', 'properties': {'code': 'int'}}) as dst:
        dst.write({'geometry': {'type': 'Point', 'coordinates': (350010, 4550010)},
                   'properties': {'code': 2}})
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
                    schema={'geometry':'Polygon','properties':{'parcel_ref':'str','provider_key':'str'}}) as dst:
        dst.write({'geometry': {'type':'Polygon', 'coordinates':[[(349995,4549995),(350005,4549995),
                   (350005,4550005),(349995,4550005),(349995,4549995)]]},
                   'properties':{'parcel_ref':'A','provider_key':'source:A'}})
    (data / 'PANTENA.json').write_text(json.dumps({'format':'pantena-package', 'id':'pilot-rgb',
        'provider':'Prova', 'license':'CC0', 'attribution':'Pilot de prova',
        'products':[{'path':mosaic.name, 'year':2024}, {'path':seeds.name,'layer':'punts'},
                    {'path':'unitats.gpkg','layer':'context_units','feature_count':1,'id_attribute':'provider_key'}]}), encoding='utf-8')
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
    review = ReviewService(GeoPackageReviewRepository(out/'review.gpkg'))
    review.create_collection('Màscares', collection_id='masks', working_crs='EPSG:25831')
    review.import_items('masks', [ImportItem('accepted', box(350058, 4550030, 350070, 4550040),
        properties={'sample_id': 'prepared', 'representative_prompt_model': 'deeppvmapper'})],
        source_crs='EPSG:25831')
    review.accept('masks', 'accepted', expected_version=1)
    workspace = out / 'review.gpkg'
    with fiona.open(workspace, 'w', driver='GPKG', layer='origins', crs='EPSG:25831',
                    schema={'geometry': 'Point',
                            'properties': {'sample_id': 'str', 'source_seed_id': 'str'}}) as dst:
        for seed_id, x in (('seed-original', 350000), ('seed-nearer', 350012)):
            dst.write({'geometry': {'type': 'Point', 'coordinates': (x, 4550000)},
                       'properties': {'sample_id': 'prepared', 'source_seed_id': seed_id}})
    with fiona.open(workspace, 'w', driver='GPKG', layer='chip_bounds', crs='EPSG:25831',
                     schema={'geometry': 'Polygon', 'properties': {'chip_id': 'str'}}) as dst:
        for x in (349950, 350050):
            ring = [(x,4550000),(x+50,4550000),(x+50,4550050),(x,4550050),(x,4550000)]
            dst.write({'geometry': {'type': 'Polygon', 'coordinates': [ring]},
                       'properties': {'chip_id': f'chip-{x}'}})
    with fiona.open(workspace, 'w', driver='GPKG', layer='detections', crs='EPSG:25831',
                    schema={'geometry': 'Polygon', 'properties': {'detection_id': 'str', 'sample_id': 'str'}}) as dst:
        for detection_id, x in (('detection-near', 350025), ('detection-far', 350095)):
            dst.write({
                'geometry': box(x, 4550030, x + 12, 4550040).__geo_interface__,
                'properties': {'sample_id': 'prepared', 'detection_id': detection_id},
            })
    with fiona.open(workspace, 'w', driver='GPKG', layer='cadastral_parcels', crs='EPSG:25831',
                    schema={'geometry': 'Polygon',
                            'properties': {'sample_id': 'str', 'parcel_id': 'str', 'area_m2': 'float'}}) as dst:
        dst.write({
            'geometry': box(350015, 4550018, 350052, 4550052).__geo_interface__,
            'properties': {'sample_id': 'prepared', 'parcel_id': 'parcel·la-fixture', 'area_m2': 1258},
        })
    write_run_metadata(workspace, out/'run.yaml', {'run':{'completed_at':'2026-12-01T10:00:00Z','prepare_only':False,
        'models_requested':['solarseg'], 'project_config_sha256':complete.config_sha256}, 'models':{'solarseg':{'status':'ok'}},
        'segmenter':{'status':'skipped','reason':'no detector candidates'},
        'source':{'path':str(seeds),'layer':'punts'}, 'imagery':complete.pipeline_config['imagery'],
        'outputs': {'crs': 'EPSG:25831'},
        'samples': [{'sample_id': 'prepared', 'context_bounds': [349910, 4549960, 350130, 4550090]}]})
    imagery = complete.pipeline_config['imagery']
    maps = initial.root / 'resources' / 'reference-maps.yaml'
    maps.parent.mkdir()
    maps.write_text(yaml.safe_dump({'reference_maps': [
        {'label': label, 'url': 'http://web:8000/reference-wms', 'layer': layer,
         'attribution': 'Prova', 'provider': imagery['provider'], 'product': imagery['product'],
         'year': imagery['year'] + offset}
        for label, layer, offset in (('WMS d’un any anterior', 'earlier', -1),
                                     ('WMS d’un any posterior', 'later', 1))
    ]}), encoding='utf-8')
    portable = root / 'portable' / 'review.gpkg'
    portable_review = ReviewService(GeoPackageReviewRepository(portable))
    portable_review.create_collection(
        'Màscares', collection_id='masks', working_crs='EPSG:25831',
    )
    portable_review.import_items('masks', [
        ImportItem('lot-oest', box(350000, 4550000, 350005, 4550005)),
        ImportItem('lot-est', box(350010, 4550000, 350015, 4550005)),
        ImportItem('lot-seguent', Polygon([(350020, 4550000), (350025, 4550000), (350023, 4550005)])),
        ImportItem('lot-final', box(350030, 4550000, 350035, 4550005)),
    ], source_crs='EPSG:25831')
    write_run_metadata(portable, portable.with_name('run.yaml'), {
        'run': {'run_id': 'calada-portatil', 'completed_at': '2026-12-01T10:00:00Z',
                'prepare_only': False, 'models_requested': ['solarseg'], 'operators': ['Operadora del pilot']},
        'models': {'solarseg': {'status': 'ok'}}, 'segmenter': {'status': 'skipped'},
        'imagery': imagery, 'source': {'selected_seed_count': 1},
    })
    return WebConfig(host='0.0.0.0', port=8000, projects_root=projects, review_roots=(projects, portable.parent),
                     jobs_database=root / 'jobs.sqlite', logs_dir=root / 'logs', max_parallel_runs=1,
                     input_roots=(InputRoot('pilot', 'Dades del pilot', data),),
                      reference_maps=(ReferenceMap('WMS de prova', 'http://web:8000/reference-wms', 'ok', 'Cartografia de prova',
                                                    provider=imagery['provider'], product=imagery['product'], year=imagery['year']),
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
            q = {key.upper(): value for key, value in request.query_params.items()}
            if not (q.get('REQUEST') == 'GetMap' and q.get('VERSION') == '1.1.1'
                    and q.get('LAYERS') in {'ok', 'earlier', 'later'}
                    and q.get('SRS') in ('EPSG:25831', 'EPSG:3857') and len(q.get('BBOX', '').split(',')) == 4):
                return Response(status_code=400)
            buffer = BytesIO()
            Image.new('RGB', (int(q['WIDTH']), int(q['HEIGHT'])), (87, 136, 91)).save(buffer, format='PNG')
            return Response(buffer.getvalue(), media_type='image/png')

        uvicorn.run(app, host=config.host, port=config.port)
