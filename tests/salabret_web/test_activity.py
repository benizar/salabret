"""Project-local anonymous sessions and honest, phase-specific audit receipts."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import yaml
import pytest
from fastapi.testclient import TestClient
from shapely.geometry import box

from salabret_pipeline.activity import ACTIVITY_FILE, ProjectActivity
from salabret_pipeline.project import initialize_project
from salabret_pipeline.transfer import export_project, import_project
from salabret_review import GeoPackageReviewRepository, ImportItem, ReviewService
from salabret_web.app import create_web_app
from salabret_web.config import WebConfig


def test_sessions_scope_writes_preserve_event_names_and_travel(tmp_path: Path) -> None:
    root = tmp_path/'p'; project = initialize_project('alpha', projects_root=root)
    project.config['paths']['model_cache_dir'] = 'sandbox/models'
    project.layout.config_path.write_text(yaml.safe_dump(project.config))
    config = project.layout.config_path.read_bytes()
    other = initialize_project('beta',projects_root=root)
    log = ProjectActivity(project.root)
    assert log.history() == {'events':[],'sessions':[],'next':None} and not log.path.exists()
    a = log.start(); b = log.start(); assert a['actor'] == b['actor'] == 'Furtiu' and a['id'] != b['id']
    with pytest.raises(FileExistsError): ProjectActivity(other.root).current(a['token'])
    named = log.change(a['token'],' Ada ')
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(lambda i: log.record(named,'plan','save_plan',calada=f'p-{i}'),range(10)))
    log.change(a['token'],None)
    with pytest.raises(FileExistsError): log.current(a['token'])
    events = log.history(session_id=a['id'])['events']
    assert events[-1]['actor'] == 'Furtiu' and events[-2]['actor'] == events[0]['actor'] == 'Ada'
    page = log.history(limit=3); assert page['next'] and max(e['seq'] for e in log.history(before=page['next'])['events']) < page['next']
    archived = export_project(project,tmp_path/'s.zip')
    imported = import_project(archived,tmp_path/'restored')
    restored = ProjectActivity(imported.root)
    assert restored.history() == log.history() and log.current(b['token'])['actor'] == 'Furtiu'
    with pytest.raises(FileExistsError): restored.current(b['token'])
    assert project.layout.config_path.read_bytes() == config
    assert 'token' not in str(restored.history())


def test_confirmed_phase_actions_only_and_real_actor(tmp_path: Path, sample_config: WebConfig) -> None:
    root = sample_config.projects_root
    p = initialize_project('study',projects_root=root)
    output = p.configured_path('output_dir')
    repo = GeoPackageReviewRepository(output/'review.gpkg'); service = ReviewService(repo)
    service.create_collection('Masks',collection_id='m',working_crs='EPSG:25831')
    service.import_items('m',[ImportItem('p',box(0,0,1,1))],source_crs='EPSG:25831')
    (output/'run.yaml').write_text(yaml.safe_dump({'run':{'completed_at':'2026-01-01T10:00:00Z','models_requested':['solarseg'],
        'prepare_only':False,'project_config_sha256':p.config_sha256},'models':{'solarseg':{'status':'ok'}},'segmenter':{'status':'ok'}}))
    with TestClient(create_web_app(sample_config)) as c:
        base = '/api/control/projects/study'
        assert c.get(base+'/activity').json()['events'] == [] and not (p.root/ACTIVITY_FILE).exists()
        a = c.post(base+'/sessions').json(); h = {'X-Salabret-Session':a['token']}
        assert c.post(base+'/sessions',headers=h).json()['id'] == a['id']
        assert c.patch(base+'/sessions/current',headers=h,json={'actor':'Ada'}).json()['actor'] == 'Ada'
        wid = c.get('/api/control/workflow?project=study').json()['workspace_id']
        work = f'/api/workspaces/{wid}/collections/m'; stats = f'/api/control/workspaces/{wid}/statistics'
        feature, = c.get(work+'/items').json()['features']
        assert c.post(work+'/geometry-preview', headers=h, json={
            'geometry': feature['geometry'], 'operation': 'rectangle',
        }).status_code == 200
        assert c.post(stats,headers=h).status_code == 409
        assert c.post(work+'/items/p/accept',json={'version':1},headers={'X-Salabret-Session':'0'*64}).status_code == 409
        assert c.post(work+'/items/p/accept',json={'version':1},headers=h).status_code == 200
        assert c.post(work+'/items/p/remove',json={'version':1,'reason':'false_positive'},headers=h).status_code == 409
        assert c.post(stats,headers=h).status_code == 200
        assert c.post(work+'/export.geojson',headers=h,json={}).json()['salabret_export']['exported_by']=='Ada'
        events = c.get(base+'/activity').json()['events']
        assert [(e['phase'],e['action']) for e in reversed(events)] == [('project','open'),('project','identify'),
            ('review','review_update'),('analysis','analyse'),('export','geojson')]
        assert all(e['actor']=='Ada' and e['session_id']==a['id'] for e in events[:-1])
        assert c.delete(base+'/sessions/current',headers=h).status_code == 204
        assert c.post(stats,headers=h).status_code == 409
        assert c.post(base+'/sessions').json()['actor']=='Furtiu'
