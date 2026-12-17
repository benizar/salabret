"""Portable references and pixel receipts for a small, genuinely executed preparation."""

import json
import os
from pathlib import Path
import shutil
from zipfile import ZipFile

import numpy as np
import pytest
import rasterio
from rasterio.shutil import copy as raster_copy
from rasterio.transform import from_origin

from salabret_pipeline.calades import new_calada
from salabret_pipeline.imagery.receipts import verify_inputs
from salabret_pipeline.project import ProjectContext, REPOSITORY_ROOT, RunSpec
from salabret_pipeline.project_test import run_project
from salabret_pipeline.transfer import MANIFEST, export_project, import_project, plan_project_archive
from salabret_web.projects import create_project


def test_reference_round_trip_and_same_stat_changes(tmp_path: Path) -> None:
    """Restore from a relocated disk; reject changed vector bytes or changed window pixels."""
    disk = tmp_path/'disk'; shutil.copytree(REPOSITORY_ROOT/'res/samples/preparacio', disk)
    tile = disk/'ortho.tif'
    with rasterio.open(tile, 'w', driver='GTiff', width=256, height=256, count=3, dtype='uint8',
                       crs='EPSG:25831', transform=from_origin(349872,4550128,1,1)) as ds:
        ds.write(np.full((3,256,256),77,dtype='uint8'))
    raster_copy(tile, disk/'reference.vrt', driver='VRT')
    project = create_project(tmp_path/'p', dict(slug='ref', name='Ref', raster_retention='crops',source_path=str(disk/'punts.geojson'),
        source_layer='punts',source_crs='EPSG:25831',imagery_type='geotiff_collection',imagery_folders=[str(disk/'reference.vrt')],
        imagery_provider='Test',imagery_product='Test',imagery_year=2024,imagery_crs='EPSG:25831',resolution_m=1,
        imagery_attribution='Test',imagery_license='CC0',context_source_type='local',context_path=str(disk/'unitats.geojson'),
        context_layer='unitats',context_name='Unitats',context_enabled=True),data_only=True,input_roots=(disk,))
    from salabret_web.projects import inference_draft
    draft = inference_draft(project, {'proposal_models':['solarseg'],'prepare_only':True,'visual_limit':0})
    plan = new_calada(project,'primera','Primera',draft=draft)
    run_project(plan,RunSpec.from_config(plan.config))
    report = verify_inputs(plan,(disk,plan.root))
    assert (report['vectors'],report['windows'],report['unrecorded']) == (2,2,0)
    sizes = plan_project_archive(project,mode='reference',named_roots={'disk':disk}).summary()
    assert sizes['linked_vectors'] == 2 and sizes['omitted_raster_bytes'] > 0
    assert sizes['linked_vector_bytes'] == sum((disk / f).stat().st_size for f in ('punts.geojson', 'unitats.geojson'))
    archive = export_project(project,tmp_path/'ref.salabret',mode='reference',named_roots={'disk':disk})
    with ZipFile(archive) as z:
        assert not any(n.endswith(('.tif','.vrt','punts.geojson','unitats.geojson')) for n in z.namelist())
        assert all(len(ref['sha256']) == 64 for ref in json.loads(z.read(MANIFEST))['vector_references'].values())
    new = tmp_path/'moved'; disk.rename(new)
    restored = import_project(archive,tmp_path/'restored',named_roots={'disk':new})
    assert restored.config['pipeline']['source']['path'] == str(new/'punts.geojson')
    restored_plan = ProjectContext.load('ref',projects_root=tmp_path/'restored',calada_id='primera')
    assert verify_inputs(restored_plan,(new,restored.root)) == report
    v = new/'punts.geojson'; original = v.read_bytes(); v.write_bytes(original.replace(b'"A"',b'"C"'))
    with pytest.raises(ValueError,match='SHA-256'): verify_inputs(restored_plan,(new,restored.root))
    with pytest.raises(ValueError,match='SHA-256'): import_project(archive,tmp_path/'bad',named_roots={'disk':new})
    v.write_bytes(original)
    tile = new/tile.name; stamp = tile.stat()
    with rasterio.open(tile,'r+') as ds: ds.write(np.full((3,256,256),79,dtype='uint8'))
    os.utime(tile, ns=(stamp.st_atime_ns,stamp.st_mtime_ns))
    with pytest.raises(ValueError,match='píxels'): import_project(archive,tmp_path/'bad',named_roots={'disk':new})
    repeated = new_calada(restored_plan,'repetida','Mateixes finestres')
    with pytest.raises(ValueError,match='Píxels diferents'): run_project(repeated,RunSpec.from_config(repeated.config))
    assert not (tmp_path/'bad/ref').exists()
