"""Small offline inputs are explicit test fixtures, not production opening suggestions."""

from dataclasses import replace
from pathlib import Path

import pytest

from salabret_pipeline.project import REPOSITORY_ROOT
from salabret_web.config import DraftPreset, InputRoot, WebConfig, load_web_config


@pytest.fixture
def sample_config(tmp_path: Path) -> WebConfig:
    """Use a disposable project store and the versioned pair of synthetic points."""
    config = load_web_config(REPOSITORY_ROOT / 'salabret-web.yaml')
    root = InputRoot('sample', 'Proves', REPOSITORY_ROOT / 'res/samples/preparacio')
    sample = DraftPreset.from_mapping({
        'name':'Mostra de prova', 'slug':'mostra', 'origin':'Proves', 'root_id':root.root_id,
        'seeds':'punts.geojson', 'seed_layer':'punts', 'vrt':'mosaic.vrt',
        'context':'unitats.geojson', 'context_layer':'unitats', 'prepare_only':True,
        'proposal_model':'solarseg', 'vocabulary_preset':'photovoltaic',
        'edition':{'provider':'Salabret', 'year':'mostra-v1', 'attribution':'Mostra', 'license':'CC0'},
    })
    projects = tmp_path / 'projects'
    return replace(config, input_roots=(root,), startup_drafts=(sample,), projects_root=projects,
                   review_roots=(projects,), jobs_database=tmp_path/'jobs.sqlite', logs_dir=tmp_path/'logs')
