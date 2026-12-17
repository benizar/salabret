"""Opening suggestions use a single complete local dataset and are read-only."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import json
import shutil

import rasterio
import pytest
from fastapi.testclient import TestClient

from salabret_pipeline.project import REPOSITORY_ROOT
from salabret_web.app import create_web_app
from salabret_web.config import InputRoot, WebConfig, load_web_config
from salabret_web.spatial import SpatialBrowser
from salabret_web.startup import initial_draft
from salabret_pipeline.config import load_task_defaults, load_model_config


def test_pv_template_contains_detector_baselines_without_changing_legacy_fallback() -> None:
    """New FV plans add basic names and retain the established contrasts."""
    defaults = load_task_defaults()
    legacy, pv = defaults['legacy_vocabulary'], defaults['vocabularies']['photovoltaic']
    assert 'solar panel' not in legacy['positive_labels']
    assert set(legacy['positive_labels']) <= set(pv['positive_labels'])
    assert pv['negative_labels'] == legacy['negative_labels']
    for model in ('owlv2','yoloworld','groundingdino'):
        profiles = load_model_config(model)['prompt_profiles']
        for profile in ('baseline','appearance','aerial'):
            assert set(profiles[profile]) <= set(pv['positive_labels'])
    assert not set(pv['positive_labels']).intersection(pv['negative_labels'])


def test_offline_fixture_is_preparable_only_when_configured(sample_config: WebConfig) -> None:
    """With no production disk, only an explicitly configured test preset supplies inputs."""
    config = sample_config
    production = load_web_config(REPOSITORY_ROOT / 'salabret-web.yaml')
    assert initial_draft(SpatialBrowser(config.input_roots), production.startup_drafts) is None
    legacy = SpatialBrowser(tuple(r for r in production.input_roots if r.root_id == 'bundled-sample'))
    assert legacy.roots() == []
    assert legacy.inspect(root_id='bundled-sample', relative_path='punts.geojson')['dataset']['name'] == 'punts.geojson'
    with TestClient(create_web_app(config)) as client:
        preset = client.get('/api/control/startup-draft').json()
        assert not preset['fallback'] and preset['prepare_only'] and preset['count'] is None
        assert preset['vocabulary']['positive_labels'] and 'skylight' in preset['vocabulary']['negative_labels']
        assert preset['context']['layer'] == 'unitats' and preset['seeds']['layer'] == 'punts'
        image = preset['imagery']
        assert image['dataset']['root_id'] == 'sample' and image['raster']['dependencies'] == 2
        assert not image['pantena'] and preset['edition']['provider'] == 'Salabret'
        with rasterio.open(config.input_roots[0].path / image['dataset']['path']) as dataset:
            rgb = dataset.read()
            assert rgb.shape == (3, 256, 256) and rgb.min() != rgb.max()
        assert client.get('/api/control/projects').json() == []
        assert client.get('/api/control/jobs').json() == []


def test_partial_disk_is_not_mixed_with_the_sample(tmp_path: Path, sample_config: WebConfig) -> None:
    """An incomplete preferred input set falls back as a whole; no valid set gives a blank draft."""
    config = sample_config
    sample = config.startup_drafts[-1]
    root = next(r for r in config.input_roots if r.root_id == sample.root_id)
    disk = InputRoot('disk', 'Disc', tmp_path / 'disk')
    shutil.copytree(root.path, disk.path)
    preferred = replace(sample, root_id=disk.root_id, name='Pilot del disc')
    browser = SpatialBrowser((disk, root))
    assert initial_draft(browser, (preferred, sample))['fallback'] is False
    (disk.path / 'graella.asc').unlink()
    draft = initial_draft(browser, (preferred, sample))
    assert draft['fallback'] and all(draft[k]['dataset']['root_id'] == root.root_id for k in ('seeds','imagery','context'))
    assert initial_draft(browser, (preferred,)) is None


def test_context_product_size_is_independent_of_download_size(tmp_path: Path) -> None:
    """The selected file's stat and layer count come from disk, including with a package manifest."""
    root = InputRoot('disk', 'Disc', tmp_path)
    path = tmp_path / 'context.geojson'
    shutil.copyfile(REPOSITORY_ROOT / 'res/samples/preparacio/unitats.geojson', path)
    (tmp_path / 'PANTENA.json').write_text(json.dumps({
        'format':'pantena-package', 'id':'example-parcels', 'selection':{'provinces':['43']},
        'products':[{'path':path.name,'file_bytes':3}], 'statistics':{'payload_bytes':17,'assets':2},
    }))
    result = SpatialBrowser((root,)).inspect(root_id=root.root_id, relative_path=path.name)
    assert result['dataset']['file_bytes'] == path.stat().st_size
    assert result['layers'][0]['feature_count'] == 2
    assert result['pantena']['province_codes'] == '43' and result['pantena']['payload_bytes'] == 17


def test_mounted_production_draft_uses_complete_provincial_sources() -> None:
    """The disk preset selects the assembled province, not the small pilot extract."""
    config = load_web_config(REPOSITORY_ROOT / 'salabret-web.yaml')
    preset = config.startup_drafts[0]
    disk = next((r for r in config.input_roots if r.root_id == preset.root_id), None)
    if not disk or not (disk.path / preset.context).is_file():
        pytest.skip('External Pantena parcel package not mounted')
    draft = initial_draft(SpatialBrowser((disk,)), (preset,))
    assert draft['count'] is None and not draft['prepare_only']
    points = next(l for l in draft['seeds']['layers'] if l['name'] == draft['seeds']['layer'])
    assert points['name'] == 'pv_installations_2024' and points['feature_count'] == 19290
    ctx = draft['context']
    assert ctx['pantena']['id'] == 'cadastral-parcels-tarragona-2026' and ctx['pantena']['province_codes'] == '43'
    assert ctx['dataset']['file_bytes'] == (disk.path / preset.context).stat().st_size
    layer = next(layer for layer in ctx['layers'] if layer['name'] == ctx['layer'])
    assert layer['feature_count'] == ctx['pantena']['feature_count'] and layer['crs'] == 'EPSG:25831'
