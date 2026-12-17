"""Project ownership is independent of a draft, saved plan or completed job."""

from pathlib import Path
import os
import shutil
import pytest
import yaml

from fastapi.testclient import TestClient

from salabret_pipeline.project import REPOSITORY_ROOT, ProjectContext, RunSpec, initialize_project
from salabret_pipeline.project_test import run_project
from salabret_pipeline.imagery.dependencies import raster_dependencies
from salabret_web.projects import clone_project
from salabret_web.app import create_web_app
from salabret_web.config import WebConfig


def test_data_first_lock_at_first_plan_and_empty_clone(sample_config: WebConfig) -> None:
    """Edit inputs before a plan; protect every source once saved; cloning allocates only configuration."""
    root = sample_config.projects_root
    with TestClient(create_web_app(sample_config)) as client:
        preset = client.get('/api/control/startup-draft').json()
        data = {'name':'Projecte de prova','slug':'estudi','source_path':preset['seeds']['dataset']['value'],
                'source_layer':'punts','source_crs':'EPSG:25831','imagery_type':'geotiff_collection',
                'imagery_folders':[preset['imagery']['dataset']['value']], 'imagery_product':'Mosaic',
                'imagery_provider':'Prova','imagery_year':'mostra-v1','imagery_crs':'EPSG:25831','resolution_m':1,
                'imagery_attribution':'Prova', 'imagery_license':'CC0','context_source_type':'disabled'}
        project = client.post('/api/control/projects',json=data)
        assert project.status_code == 201 and not project.json()['models']
        endpoint = '/api/control/projects/estudi/eligible-seeds'
        assert client.post(endpoint,json={}).json() == {'count':2}
        assert client.post(endpoint,json={'source_filters':{'mostra':'A'}}).json() == {'count':1}
        assert client.post(endpoint,json={'source_path':'another.gpkg'}).status_code == 422
        assert client.post(endpoint,json={'region':{'bbox':[1,1,2,2]}}).status_code == 422
        catalog = lambda: client.get('/api/control/catalog').json()['projects']
        assert catalog()[0]['calades'] == [] and not catalog()[0]['data_locked']
        assert client.put('/api/control/projects/estudi',json={**data,'imagery_product':'Segona edició'}).status_code == 200
        assert client.post('/api/control/jobs',json={'project_slug':'estudi','operator':'A'}).status_code == 409
        base = ProjectContext.load('estudi',projects_root=root)
        with pytest.raises(ValueError,match='pla'):
            run_project(base,RunSpec.from_config(base.config))
        controls = {'proposal_models':['solarseg'], 'models':['solarseg','owlv2'], 'vocabulary':{'positive_labels':['solar panel'],'negative_labels':['skylight']},
                    'selection_mode':'all','context_size_m':96,'device':'cpu','prepare_only':True,
                    'region': {'crs':'EPSG:25831','bbox':[350000,4549900,350030,4550000]}}
        for changes in [{'source_filters': {'mostra':'A'}}, {'selection_mode':'fids', 'source_fids':[0]}]:
            blocked = client.post('/api/control/projects/estudi/preflight-draft', json={
                'plan':{**controls, **changes}, 'new_plan':'pla-1'}).json()
            assert not blocked['ready'] and blocked['selected_seed_count'] == 0
        preflight = client.post('/api/control/projects/estudi/preflight-draft',json={'plan':controls,'new_plan':'pla-1'})
        assert preflight.json()['ready'] and preflight.json()['selected_seed_count'] == 1 and not catalog()[0]['data_locked']
        assert client.post(endpoint,json={'region':controls['region']}).json() == {'count':1}
        assert client.post(endpoint,json={'region':controls['region'],'source_filters':{'mostra':'A'}}).json() == {'count':0}
        before = base.layout.config_path.read_bytes()
        created = client.post('/api/control/projects/estudi/calades',json={'id':'pla-1','name':'Primer pla','plan':controls})
        assert created.status_code == 201 and catalog()[0]['data_locked']
        assert client.put('/api/control/projects/estudi',json={**data,'name':'No'}).status_code == 409
        assert client.put('/api/control/projects/estudi/calades/pla-1',json={**controls,'source_path':'other.gpkg'}).status_code == 422
        old_controls = {k:v for k,v in controls.items() if k != 'region'}
        for update, expected in [(old_controls, controls['region']), ({**controls,'region':None}, None)]:
            edited = client.put('/api/control/projects/estudi/calades/pla-1', json=update).json()
            assert edited['selection'].get('region') == expected
        assert client.put('/api/control/projects/estudi/calades/pla-1',json={**controls,'selection_mode':'count','count':2}).json()['selection']['count'] == 2
        assert base.layout.config_path.read_bytes() == before and not list((root/'estudi/calades').rglob('*.tif'))
        cloned = client.post('/api/control/projects/estudi/clone',json={'name':'Còpia','slug':'copia'})
        assert cloned.status_code == 201
        clone = next(p for p in catalog() if p['slug'] == 'copia')
        assert clone['calades'] == [] and not clone['data_locked'] and not clone['models']
        assert client.put('/api/control/projects/copia',json={**data,'slug':'copia','name':'Altre conjunt'}).status_code == 200
        assert base.layout.config_path.read_bytes() == before
        plan = ProjectContext.load('estudi', projects_root=root, calada_id='pla-1')
        assert plan.config['selection']['region'] == controls['region']
        assert 'region' not in base.config['selection'] and 'region' not in clone['selection']
        result = run_project(plan, RunSpec.from_config(plan.config))
        assert plan.config['raster_retention'] == 'receipts' and not list(plan.configured_path('cache_dir').rglob('*.tif'))
        manifest = yaml.safe_load(Path(result['manifest_path']).read_text())
        source = manifest['source']
        assert source['region'] == controls['region'] and source['selected_seed_count'] == 1
        assert source['valid_geometry_count'] == 2 and source['outside_region_count'] == 1
        assert [s['source_fids'] for s in manifest['samples']] == [[1]]


def test_clone_reuses_project_local_tile_without_allocating_another_raster(tmp_path: Path) -> None:
    """An imported project's relative sources still resolve when its clone is moved on its own."""
    source = initialize_project('original',projects_root=tmp_path)
    sub = Path('data')/'study'
    shutil.copytree(REPOSITORY_ROOT/'res/samples/preparacio', source.root/sub)
    source.config['pipeline']['source'].update(path=str(sub/'punts.geojson'),layer='punts')
    source.config['pipeline']['imagery']['sources'][0]['folders'] = [str(sub/'mosaic.vrt')]
    clone = clone_project(source,tmp_path,{'slug':'empty-copy','name':'Còpia'})
    assert clone.data_only and clone.pipeline_config['models'] == []
    assert os.path.samefile(source.root/sub/'graella.asc', clone.root/sub/'graella.asc')
    shutil.rmtree(source.root)
    assert len(raster_dependencies(clone.root/sub/'mosaic.vrt',allowed_roots=(clone.root,))) == 2
    assert not list(clone.layout.dist_dir.iterdir()) and not (clone.root/'calades').exists()
