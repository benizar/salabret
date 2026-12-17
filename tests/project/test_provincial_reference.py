"""Opt-in round trip on the full Tarragona inputs, without creating a calada."""

import json
from pathlib import Path
from zipfile import ZipFile

import pytest
from click.testing import CliRunner

from salabret_pipeline.activity import ProjectActivity
from salabret_pipeline.project import REPOSITORY_ROOT, ProjectContext
from salabret_pipeline.transfer import MANIFEST
from salabret_web.config import load_web_config
from salabret_web.projects import create_project
from salabret_web.spatial import SpatialBrowser
from salabret_web.startup import initial_draft
from scripts.cli import cli


@pytest.mark.integration
def test_tarragona_reference_budget_and_restore(tmp_path: Path) -> None:
    """Measure the saved project's bytes, reference budget and actual ZIP independently."""
    config_path = REPOSITORY_ROOT / 'salabret-web.yaml'
    config = load_web_config(config_path)
    preset = next(p for p in config.startup_drafts if p.slug == 'tarragona-autoconsum-2024')
    roots = tuple(r for r in config.input_roots if r.root_id == preset.root_id)
    if not roots or not (roots[0].path / preset.seeds).is_file():
        pytest.skip('Mount the full Tarragona inputs to run the provincial check')
    draft = initial_draft(SpatialBrowser(roots), [preset])
    assert draft and draft['count'] is None
    seeds, context, imagery = (draft[k] for k in ('seeds', 'context', 'imagery'))
    edition, raster = draft['edition'], imagery['raster']
    layers = [next(layer for layer in v['layers'] if layer['name'] == v['layer']) for v in (seeds, context)]
    metadata = {k: {**(v['pantena'] or {}), 'file_bytes': v['dataset']['file_bytes'], **layer}
                for k, v, layer in zip(('seed_sources', 'context_sources', 'imagery_sources'),
                                       (seeds, context, imagery), [*layers, raster])}
    project = create_project(tmp_path / 'projects', {
        'name': preset.name, 'slug': preset.slug, 'description': preset.description,
        'source_path': seeds['dataset']['value'], 'source_layer': seeds['layer'], 'source_crs': layers[0]['crs'],
        'imagery_type': 'geotiff_collection', 'imagery_folders': [imagery['dataset']['value']],
        'imagery_product': imagery['dataset']['name'], 'imagery_name': imagery['dataset']['name'],
        'imagery_crs': raster['crs'], 'resolution_m': raster['resolution_m'],
        **{f'imagery_{key}': value for key, value in edition.items()},
        'context_enabled': True, 'context_source_type': 'local', 'context_layer': context['layer'],
        'context_name': context['layer'], 'context_path': context['dataset']['value'], 'input_metadata': metadata,
    }, data_only=True, input_roots=(roots[0].path,), starter=preset)
    ProjectActivity(project.root).start('create')

    def command(*args: str | Path) -> str:
        result = CliRunner().invoke(cli, ['project', *map(str, args)])
        assert result.exit_code == 0, (result.output, result.exception)
        return result.output

    archive = tmp_path / 'reference.salabret'
    options = ('--projects-root', project.layout.projects_root, '--web-config', config_path,
               '--mode', 'reference', '--output', archive)
    budget = json.loads(command('export', preset.slug, *options, '--estimate'))
    assert not archive.exists() and budget['linked_vrts'] == 1 and budget['linked_vectors'] == 2
    command('export', preset.slug, *options)
    with ZipFile(archive) as package:
        unpacked = sum(i.file_size for i in package.infolist())
        descriptor = json.loads(package.read(MANIFEST))
        assert not any(n.lower().endswith(('.tif', '.vrt', '.gpkg')) for n in descriptor['files'])
    command('import', archive, '--projects-root', tmp_path / 'restored', '--web-config', config_path)
    report = json.loads(command('verify-inputs', preset.slug, '--projects-root', tmp_path / 'restored'))
    assert (report['vectors'], report['inventories'], report['windows']) == (2, 1, 0)
    restored = ProjectContext.load(preset.slug, projects_root=tmp_path / 'restored')
    assert restored.data_only and ProjectActivity(restored.root).history() == ProjectActivity(project.root).history()
    print(json.dumps({
        'seed_layer_records': layers[0]['feature_count'], 'context_layer_records': layers[1]['feature_count'],
        'project_file_bytes': sum(p.stat().st_size for p in project.root.rglob('*') if p.is_file()),
        'reference_estimated_bytes': budget['estimated_bytes'], 'zip_uncompressed_with_manifest': unpacked,
        'zip_bytes': archive.stat().st_size, 'external_mosaic_bytes': budget['linked_bytes'],
        'external_vector_bytes': sum(v['bytes'] for v in descriptor['vector_references'].values()),
    }, indent=2))
