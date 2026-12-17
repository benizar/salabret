"""Practical storage contracts for experiments sharing a local imagery edition."""

import json
from pathlib import Path
from typing import Any, IO
import shutil
import subprocess
import xml.etree.ElementTree as ET
from zipfile import ZipFile

import pytest
import yaml
import numpy as np
import rasterio
from rasterio.transform import from_origin

from salabret_pipeline.calades import new_calada
from salabret_pipeline.project import ProjectContext, REPOSITORY_ROOT, RunSpec, initialize_project
from salabret_pipeline.imagery.area import plan_windows, subset_vrt
from salabret_pipeline.shared_imagery import require_same_imagery, verify_plan_imagery, vrt_fingerprint
from salabret_pipeline.transfer import MANIFEST, export_project, import_project, plan_project_archive


def test_linked_project_restores_only_with_the_right_mosaic(tmp_path: Path) -> None:
    """Two plans reuse one verified source on a relocated disk and retain separate results."""
    disk = tmp_path / 'old-disk'
    shutil.copytree(REPOSITORY_ROOT / 'res/samples/preparacio', disk)
    initial = initialize_project('pilot', projects_root=tmp_path / 'projects')
    initial.config['pipeline']['source']['path'] = str(disk / 'punts.geojson')
    imagery = initial.config['pipeline']['imagery']['sources'][0]
    imagery['folders'] = [str(disk / 'mosaic.vrt')]
    initial.layout.config_path.write_text(yaml.safe_dump(initial.config))
    other = new_calada(initial, 'segona', 'Segona')
    for plan in [initial, other]:
        out = plan.configured_path('output_dir'); out.mkdir(parents=True, exist_ok=True)
        (out / 'run.yaml').write_text(yaml.safe_dump({'run':{'project_config_sha256':plan.config_sha256}}))
    (initial.layout.cache_dir / 'context.tif').write_bytes(b'generated')
    roots = {'disc':disk}
    report = plan_project_archive(initial, mode='linked', named_roots=roots).summary()
    assert report['linked_vrts'] == 1 and report['categories']['run_cache'] >= len(b'generated')
    assert report['linked_bytes'] == sum((disk / f).stat().st_size for f in ('mosaic.vrt','graella.asc'))
    archive = export_project(initial, tmp_path / 'pilot.salabret', mode='linked', named_roots=roots, exported_by='Núria')
    with ZipFile(archive) as z:
        assert not any(n.endswith(('.vrt','.asc')) for n in z.namelist())
        assert z.read('project/sandbox/cache/context.tif') == b'generated'
        assert json.loads(z.read(MANIFEST))['salabret_export']['exported_by'] == 'Núria'
        assert any(n.endswith('punts.geojson') for n in z.namelist())
    disk.rename(tmp_path / 'new-disk'); disk = tmp_path / 'new-disk'
    dest = tmp_path / 'restored'
    with pytest.raises(ValueError, match='arrel'):
        import_project(archive, dest)
    assert not list(dest.iterdir())
    restored = import_project(archive, dest, named_roots={'disc':disk})
    second = ProjectContext.load('pilot', projects_root=dest, calada_id='segona')
    for plan in (restored, second):
        verify_plan_imagery(plan)
        assert plan.config['pipeline']['imagery']['sources'][0]['folders'] == [str(disk / 'mosaic.vrt')]
        assert yaml.safe_load((plan.configured_path('output_dir') / 'run.yaml').read_text())['run']['project_config_sha256'] == plan.config_sha256
    assert restored.config['paths']['model_cache_dir'] == 'repository://sandbox/models'
    (disk / 'graella.asc').touch()
    with pytest.raises(ValueError, match='canviat'):
        verify_plan_imagery(restored)
    with pytest.raises(ValueError, match='canviat'):
        import_project(archive, tmp_path/'failed', named_roots={'disc':disk})
    assert not (tmp_path/'failed/pilot').exists()


def test_budget_blocks_large_full_export_before_tile_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Metadata suffices to decline an oversized complete backup, even with multiple runs."""
    disk = tmp_path / 'disk'; shutil.copytree(REPOSITORY_ROOT / 'res/samples/preparacio', disk)
    tile = disk / 'graella.asc'
    with tile.open('ab') as stream:
        stream.truncate(1024**3)
    first = initialize_project('sample', projects_root=tmp_path/'p')
    first.config['paths']['model_cache_dir'] = 'sandbox/models'
    first.config['pipeline']['imagery']['sources'][0]['folders'] = [str(disk/'mosaic.vrt')]
    first.layout.config_path.write_text(yaml.safe_dump(first.config))
    second = new_calada(first, 'segona', 'Segona')
    second.config['pipeline']['imagery']['sources'][0]['folders'] = [str(disk/'altre.vrt')]
    with pytest.raises(ValueError, match='ortofoto'):
        require_same_imagery(first, second)
    original = Path.open
    def checked(path: Path, *args: Any, **kwargs: Any) -> IO:
        assert path != tile, 'Planning must not stream raster payloads'
        return original(path,*args,**kwargs)
    monkeypatch.setattr(Path,'open',checked)
    report = plan_project_archive(first, allowed_input_roots=(disk,)).summary()
    assert 1024**3 < report['estimated_bytes'] < 2*1024**3
    with pytest.raises(ValueError, match='límit'):
        export_project(first, tmp_path/'big.zip', max_bytes=1024**2, allowed_input_roots=(disk,))
    assert not (tmp_path/'big.zip').exists()


def test_full_snapshot_of_pinned_mosaic_is_independent(tmp_path: Path) -> None:
    """The full option still reproduces verified inputs after disconnecting the external disk."""
    disk = tmp_path / 'disk'; shutil.copytree(REPOSITORY_ROOT/'res/samples/preparacio', disk)
    plan = initialize_project('offline', projects_root=tmp_path/'p')
    src = plan.config['pipeline']['imagery']['sources'][0]
    src['folders'] = [str(disk/'mosaic.vrt')]
    src['vrt_fingerprints'] = [vrt_fingerprint(disk/'mosaic.vrt',(disk,))]
    plan.config['paths']['model_cache_dir'] = 'sandbox/models'
    package = export_project(plan,tmp_path/'full.salabret',mode='full',named_roots={'disk':disk})
    shutil.rmtree(disk)
    restored = import_project(package,tmp_path/'restored')
    verify_plan_imagery(restored, (restored.root,))
    assert restored.resolve_input_path(restored.pipeline_config['imagery']['sources'][0]['folders'][0]).is_relative_to(restored.root)


def test_offline_area_preserves_pixels_for_union_of_plans(tmp_path: Path) -> None:
    """Two different selected seeds travel offline; the unused third tile does not."""
    disk = tmp_path / 'disk'; disk.mkdir()
    tiles = []
    for i in range(3):
        tile = disk / f'part-{i}.tif'; tiles.append(tile)
        with rasterio.open(tile, 'w', driver='GTiff', count=3, width=128, height=128, crs='EPSG:25831',
                           transform=from_origin(350000+i*128,4550128,1,1), dtype='uint8') as ds:
            ds.write(np.full((3,128,128), i+70, dtype='uint8'))
    vrt = disk/'area.vrt'
    subprocess.run(['gdalbuildvrt','-addalpha',str(vrt),*map(str,tiles)],check=True,capture_output=True)
    seeds = disk/'seeds.geojson'
    seeds.write_text(json.dumps({'type':'FeatureCollection', 'name':'seeds', 'crs':{'type':'name','properties':{'name':'EPSG:25831'}},
        'features':[{'type':'Feature','properties':{},'geometry':{'type':'Point','coordinates':[350064+i*128,4550064]}} for i in range(3)]}))
    plan = initialize_project('local',projects_root=tmp_path/'p')
    cfg = plan.config; cfg['pipeline']['source'].update(path=str(seeds),layer='seeds')
    img = cfg['pipeline']['imagery']; img.update(resolution_m=1, context_size_m=48)
    img['sources'][0]['folders'] = [str(vrt)]; cfg['selection']['count'] = 1
    cfg['paths']['model_cache_dir'] = 'sandbox/models'; plan.layout.config_path.write_text(yaml.safe_dump(cfg))
    second = new_calada(plan, 'segona','Segona')
    region = {'crs':'EPSG:25831', 'bbox':[350190,4550060,350200,4550070]}
    second.config['selection'].update(count=None, region=region)
    assert len(plan_windows(second, RunSpec.from_config(second.config), (disk,))[3]) == 1
    second.layout.config_path.write_text(yaml.safe_dump(second.config))
    roots = {'disc':disk}
    report = plan_project_archive(plan,mode='area',named_roots=roots).summary()
    assert report['area_sources'][0]['tiles'] == 2 and report['area_sources'][0]['source_tiles'] == 3
    archive = export_project(plan,tmp_path/'subset.zip',mode='area',named_roots=roots)
    with ZipFile(archive) as z:
        assert sum(name.endswith('.tif') for name in z.namelist()) == 2
    with rasterio.open(vrt) as src:
        expected = src.read(window=((0,128),(0,256)))
    shutil.rmtree(disk)
    restored = import_project(archive, tmp_path/'restored')
    for c in [restored,ProjectContext.load('local',projects_root=tmp_path/'restored',calada_id='segona')]:
        if c.layout.calada_id == 'segona':
            assert c.config['selection']['region'] == region
        verify_plan_imagery(c)
        value = c.pipeline_config['imagery']['sources'][0]['folders'][0]
        with rasterio.open(c.resolve_path(value)) as ds:
            assert np.array_equal(ds.read(window=((0,128),(0,256))), expected)
            assert not ds.read(4,window=((0,128),(256,384))).any()


def test_mounted_area_preserves_selected_windows(tmp_path: Path) -> None:
    """Compare a disposable area VRT to the read-only pilot; never run a saved project."""
    from salabret_web.config import load_web_config

    web = load_web_config(REPOSITORY_ROOT / 'salabret-web.yaml')
    pilot = web.startup_drafts[0]
    disk = next((r.path for r in web.input_roots if r.root_id == pilot.root_id), None)
    if not disk or not (disk / pilot.seeds).is_file():
        pytest.skip('External Pantena pilot not mounted')
    context = initialize_project('area-check', projects_root=tmp_path)
    pipeline = context.config['pipeline']
    pipeline['source'].update(path=str(disk / pilot.seeds), layer=pilot.seed_layer)
    pipeline['imagery']['sources'][0]['folders'] = [str(disk / pilot.vrt)]
    spec = RunSpec.from_config(context.config, source_fids=[10825, 19903, 11266, 15766, 16161])
    paths, crs, res, bounds = plan_windows(context, spec, (disk,))
    tree, kept, provenance = subset_vrt(paths[0], ((crs, res, b) for b in bounds), (disk,))
    assert len(bounds) == 5 and 0 < provenance['tiles'] < provenance['source_tiles'] == 6678
    for node, source_file in kept:
        node.text = str(source_file)
        node.set('relativeToVRT', '0')
    with rasterio.io.MemoryFile(ET.tostring(tree.getroot())) as file, file.open(driver='VRT') as clipped, rasterio.open(paths[0]) as original:
        for b in bounds:
            window = original.window(*b)
            assert np.array_equal(original.read(window=window), clipped.read(window=window))
