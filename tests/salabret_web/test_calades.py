"""Per-run selection, phase prerequisites and immutable sibling results."""

from pathlib import Path
import yaml
import pytest
from fastapi.testclient import TestClient
from shapely.geometry import box

from salabret_pipeline.calades import new_calada, project_run_lock
from salabret_pipeline.project import ProjectContext, RunSpec, initialize_project
from salabret_pipeline.transfer import export_project, import_project
from salabret_review import GeoPackageReviewRepository, ImportItem, ReviewService
from salabret_web.app import create_web_app
from salabret_web.config import WebConfig


def test_sibling_paths_lock_and_round_trip(tmp_path: Path) -> None:
    """The new plan shares inputs, never the first configuration, cache or result."""
    first = initialize_project('pilot', projects_root=tmp_path / 'projects')
    first.config['paths']['model_cache_dir'] = 'sandbox/models'
    first.layout.config_path.write_text(yaml.safe_dump(first.config))
    original = first.layout.config_path.read_bytes()
    with project_run_lock(first.root), pytest.raises(FileExistsError):
        new_calada(first, 'segona', 'Segona')
    second = new_calada(first, 'segona', 'Segona')
    assert second.root == first.root and second.configured_path('output_dir') == first.root / 'dist/calades/segona'
    assert second.configured_path('cache_dir') != first.configured_path('cache_dir')
    for key in ('../outside', 'inicial'):
        with pytest.raises(ValueError):
            new_calada(first, key, 'Invàlida')
    with pytest.raises(FileExistsError):
        new_calada(first, 'segona', 'Ja existeix')
    assert first.layout.config_path.read_bytes() == original
    output = second.configured_path('output_dir'); output.mkdir(parents=True)
    (output / 'run.yaml').write_text(yaml.safe_dump({'run':{'project_config_sha256':second.config_sha256}}))
    restored = import_project(export_project(first, tmp_path / 'project.zip'), tmp_path / 'other')
    sibling = ProjectContext.load('pilot', projects_root=restored.layout.projects_root, calada_id='segona')
    assert yaml.safe_load((sibling.configured_path('output_dir') / 'run.yaml').read_text())['run']['project_config_sha256'] == sibling.config_sha256
    assert RunSpec.from_config(sibling.config).run_kind == 'project'


def test_stages_follow_selected_run_and_latest_review(tmp_path: Path) -> None:
    """Direct URLs, scoped APIs and browser links agree, including after a review reopens."""
    projects = tmp_path / 'projects'
    initial = initialize_project('pilot', projects_root=projects)
    sibling = new_calada(initial, 'segona', 'Segona')
    out = sibling.configured_path('output_dir'); out.mkdir(parents=True)
    review = ReviewService(GeoPackageReviewRepository(out / 'review.gpkg'))
    review.create_collection('Masks', collection_id='m', working_crs='EPSG:25831')
    review.import_items('m', [ImportItem('p', box(0,0,1,1)), ImportItem('q', box(0,0,1,1)),
                              ImportItem('r', box(2,2,3,3))], source_crs='EPSG:25831')
    data = {'run':{'completed_at':'2026-12-01T10:00:00Z','prepare_only':False, 'models_requested':['solarseg'],
                   'project_config_sha256':sibling.config_sha256}, 'models':{'solarseg':{'status':'ok'}}, 'segmenter':{'status':'ok'}}
    (out / 'run.yaml').write_text(yaml.safe_dump(data))
    config = WebConfig(host='127.0.0.1', port=8000, projects_root=projects, review_roots=(projects,),
                       jobs_database=tmp_path/'jobs.sqlite', logs_dir=tmp_path/'logs', max_parallel_runs=1,
                       minimum_accepted_masks=2)
    with TestClient(create_web_app(config)) as client:
        query = '?project=pilot&calada=segona'
        def state() -> dict:
            return client.get('/api/control/workflow' + query).json()
        assert not client.get('/api/control/workflow?project=pilot').json()['review']
        assert '/projects?' in client.get('/review?project=pilot', follow_redirects=False).headers['location']
        assert '/projects?' in client.get('/review', follow_redirects=False).headers['location']
        phases = state(); wid = phases['workspace_id']; assert phases['review'] and not phases['analysis']
        assert not client.get('/api/control/workflow?project=pilot&workspace=' + wid).json()['review']
        assert '/review?' in client.get('/analysis'+query, follow_redirects=False).headers['location']
        stats = f'/api/control/workspaces/{wid}/statistics'; export = f'/api/workspaces/{wid}/collections/m/export.geojson'
        assert client.post(stats).status_code == 409 and client.get(export).status_code == 409
        review.accept('m','p',expected_version=1)
        assert state()['accepted'] == 1 and not state()['analysis'] and not state()['export']
        review.accept('m','r',expected_version=1)
        assert state()['accepted'] == 2 and state()['pending'] == 1 and not state()['review_complete']
        assert state()['analysis'] and state()['export']
        assert client.get('/export'+query, follow_redirects=False).status_code == 200
        # The pending mask overlaps an accepted one; neither export includes it.
        for result in (client.get(export), client.post(export, json={'exported_by':'Ada'})):
            assert result.status_code == 200
            assert {feature['id'] for feature in result.json()['features']} == {'p', 'r'}
        assert client.post(stats).json()['summary']['pending'] == 1
        review.remove('m','q',reason='model_omitted',expected_version=1)
        assert state()['review_complete']
        review.remove('m','p',reason='duplicate',expected_version=2)
        assert not state()['analysis'] and not state()['export']
        for prepare, status in [(True, 'ok'), (False, 'failed'), (False, 'partial')]:
            data['run']['prepare_only'] = prepare; data['models']['solarseg']['status'] = status
            (out/'run.yaml').write_text(yaml.safe_dump(data)); assert not state()['review']
